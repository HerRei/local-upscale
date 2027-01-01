# Video support and local acceptance

Standard video processes each frame and exports SDR. The beta also offers
HLG/PQ preservation with HAT as a Labs option. SeedVR2, FlashVSR, frame interpolation and
de-flicker are Labs too; [Known limitations](../KNOWN_LIMITATIONS.md#labs-features) gives the
reason for each. Platform coverage is in [Platforms](platforms.md) and the verified formats are
listed in [Testing](testing.md). [Edge cases](#edge-cases) collects the finer limits.

## Media contract

- LocalSR includes only royalty-free or patent-expired media formats; see [media formats and licensing](licensing-media.md). Decode SDR and BT.2020 non-constant-luminance HLG/PQ through PyAV. The desktop defaults to Automatic (probed system HEVC for SDR MP4 on macOS and supported Windows PCs, AV1 otherwise); the Python API defaults to AV1 in MP4. Export AV1 (MP4 or MKV), VP9 (MP4 or MKV) or lossless FFV1 (MKV) as 8-bit YUV420P (the default), or 10-bit YUV420P10LE for preserved HDR and for the 10-bit SDR setting. On macOS and Windows, H.264, HEVC and AAC can go through the probed system codecs (`localsr-media`, AVFoundation or Media Foundation). Windows requires the Media Foundation components and an available HEVC transform for HEVC. Other formats LocalSR does not include (WMV, DivX, FLV, H.263), or formats for which the system codecs are unavailable, use an FFmpeg the user installed and selected under **Settings → Storage** (with a shortcut in Advanced settings) or confirmed with **Use system FFmpeg** in the notice on Linux; otherwise they fail with an actionable message. A queued video uses the FFmpeg selected there when it starts. 10-bit SDR export is described under [10-bit SDR and editing intermediates](#10-bit-sdr-and-editing-intermediates).
- Preserve each frame's presentation timestamp and interval by default, including variable frame rate. Trims are inclusive frame indices; audio starts at the actual selected timestamp. Unknown/non-increasing timestamps fail explicitly.
- Normalize 90°, 180°, 270° rotation and orthogonal mirrors before inference, previews, and export. Camera MOV track translations are rebased to the rotated image bounds. Perspective, scaling and non-right-angle transforms still fail explicitly.
- Decodable audio the output container accepts is copied unchanged (MP4: MP3, Opus, FLAC, ALAC, AC-3; MKV: any decodable track). Other decodable audio is converted to 48 kHz Opus, preserving timing and channel layout. Copied audio has packet-level trim precision; converted audio has sample-level trimming plus Opus encoder padding. Text subtitles (SubRip, ASS/SSA, WebVTT, MP4 timed text) keep their language and title on every route: MKV holds them, and bitmap subtitles (PGS, DVB), as they are; MP4 and MOV get MP4 timed text (`mov_text`), and styling is dropped. Bitmap subtitles in an MP4 or MOV export, other unsupported subtitles, and audio that can neither be copied nor decoded produce a note and are omitted, unless a user-installed FFmpeg converts them.
- An explicit API/CLI FPS override changes speed by assigning evenly spaced timestamps and omits audio/subtitles. Desktop jobs send no override. They preserve source timing.
- The HDR control chooses **Preserve HLG/PQ · 10-bit · Labs** or **Convert to SDR · 8-bit** before Start. Preserved HDR exports 10-bit AV1, VP9 or FFV1, or HEVC Main 10 through a capable system encoder or a user-installed FFmpeg. The video format setting defaults to Automatic and also offers explicit AV1, VP9, FFV1, H.264 or HEVC; H.264 and HEVC use the system codecs or a user-installed FFmpeg. Existing preferences default to conversion. Direct worker/API jobs keep `hdr_mode="reject"` by default; opt into `"tone_map"` or `"preserve"`. The source is unchanged.
- Selecting SeedVR2 or another incompatible catalog model switches to SDR and disables the HDR preservation option. Custom image checkpoints retain that option; the worker checks that the loaded architecture is compatible with the HAT preservation adapter.
- Output creation never replaces a file: if one appeared at the name while the job ran, the job fails for that item and the existing file is untouched. The finished result lies next to its final name and is never copied into it. A hard link or, where the file system has none (exFAT/FAT sticks, some network shares), an atomic no-replace rename gives it the name at once. Where neither exists, an empty placeholder holds the name until the result is renamed over it; if the process dies in between, that empty file stays under the final name. When stopped during frame processing, AV1, VP9, direct FFV1 and streamed system encoder exports keep the finished frames as a playable file with a `_partial` duration suffix. Audio is cut to the kept length. H.264 and HEVC exports that use an FFV1 master still discard unfinished output when stopped. A stop during audio preparation or final saving can also leave no output. Once published, a job counts as completed.

Packet durations are restored from the source presentation intervals after encoding, so variable frame rate and the last held frame survive AV1, VP9 and FFV1 export. H.264/HEVC exports written by a user-installed FFmpeg use its passthrough timing mode.

Automatic MP4 export tries the probed system HEVC encoder first when available. Rendered frames and their exact
timestamps are cached in private temporary storage up to 256 MiB of frame data.
If the system encoder refuses while the complete prefix is cached, bundled AV1
replays it without rerunning the model and the completed job notes identify AV1.
Once the limit would be exceeded, the cache is removed and export continues;
a later encoder failure asks you to run the job again with AV1. Cancellation and
a full disk stop the job. Explicit H.264/HEVC choices still fail with guidance
to choose Automatic or AV1. MOV has no AV1 fallback because that container accepts
only HEVC or ProRes.

The Labs settings offer opt-in hardware AV1 encoding on Windows/Linux and hardware
decoding where the media runtime supports it. LocalSR probes the device and the
actual output size or source before using the accelerated path, and falls back
to the CPU codec when that probe fails. The settings take effect after restarting
LocalSR. AV1 and VP9 output quality and decode parity vary with the GPU and driver.

## MOV, HEVC and Apple ProRes

On macOS the container menu offers **MOV** for every export. Windows and Linux offer it, with ProRes 422 HQ, once an FFmpeg you installed is selected under **Settings → Storage** (LocalSR never uses an FFmpeg it only finds on the computer); until then the Container tip says so. That FFmpeg writes the 10-bit HEVC and ProRes 422 HQ routes below. The video format menu then lists only the codecs the chosen container holds: MOV takes HEVC or Apple ProRes 422, while MP4 and MKV keep their usual choices (ProRes needs MOV, FFV1 needs MKV). Choosing MOV switches an incompatible format to HEVC, and choosing ProRes switches the container to MOV. Both are written by the Mac's own AVFoundation encoders through `localsr-media`; Elsewhere the worker announces them in its media capabilities (`system_codecs.encode` lists `prores`) and rejects a request for the 8-bit forms when the system codecs are absent. ProRes 422 is an editing format: files are several times larger than HEVC, the quality setting does not apply, and HDR preservation is not available for it (choose HEVC). In a whole clip, audio that MOV or MP4 holds natively (such as AAC, ALAC, MP3 or AC-3) is copied; other audio (such as PCM, Opus, and FLAC, the soundtrack LocalSR keeps of a source only the system codecs decode) is encoded to AAC by the system helper once the picture finishes (falling back to 16-bit PCM in MOV or copied FLAC in MP4 on older helpers without `mux`). Trimmed and HDR exports stream their picture to the encoder and the Mac adds their soundtrack once the last frame is in: AAC and AC-3 surround is copied, other sound is encoded to AAC with its language, as stereo or 5.1 (7.1 becomes 5.1, with a note), and the subtitles are added as above; odd-size exports go through the lossless master. Windows does the same for its H.264 and HEVC MP4 exports through Media Foundation: the helper adds the AAC soundtrack to the finished picture without touching the picture's samples or HDR10 metadata. A user-installed FFmpeg writes only the 10-bit HEVC and ProRes 422 HQ MOV files described below. The command line takes `--video-container mov` with `--video-codec hevc|prores`.

## 10-bit SDR and editing intermediates

The API's `video_bit_depth=10` and CLI's `--video-bit-depth 10` select 10-bit SDR.
The worker announces it as the engine feature `video_high_depth_sdr`; the sequences below
are `video_sequence_output` and `video_sequence_input`. Whether a codec can be written on
this computer is still decided per job.
AV1 (SVT), VP9 and HEVC Main 10 use 4:2:0. FFV1 uses lossless 4:4:4 in MKV.
These SDR exports are tagged BT.709 with limited range. The frame-by-frame
pipeline keeps floating-point RGB through restoration and resizing, using FP32
for inference. High-depth export requires de-flicker, interpolation and Colour
to be off.

HEVC Main 10 uses VideoToolbox on macOS for MP4 and MOV, Media Foundation on Windows for MP4 when its probe passes, or the HEVC encoder in an installed FFmpeg. For editing, `--video-container mov --video-codec prores_hq`
writes 10-bit ProRes 422 HQ through AVFoundation or `prores_ks` in an installed
FFmpeg. ProRes 422 HQ needs no quality setting. Both routes stream frames straight
into the encoder (falling back to a lossless intermediate only for odd frame sizes,
FFmpeg builds without the NUT muxer, or two-pass PQ light measurement). The system codec writes AAC audio (5.1 surround stays 5.1; Windows and Macs
write 7.1 as 5.1 and say so; AAC and AC-3 surround that MP4 holds is copied instead) and
the FFmpeg ProRes route prefers PCM. The original ProRes 422 choice (`prores`)
continues to use macOS AVFoundation.

## Numbered image sequences

Choose `--video-container sequence --video-codec png16` or `tiff16` to write an
SDR sequence of full-range 16-bit RGB frames. A `.frames` folder contains
`frame_000001` onward, `sequence.json` with the rational frame rate and colour
tags, and separate PCM WAV soundtracks when audio is present. For variable-rate
video the sidecar contains individual frame intervals. The folder becomes
visible at its final name after the export completes.

Use `process --image-sequence` with a folder or its first numbered frame to open
one video from consecutive PNG or TIFF images. The input rate defaults to 24
fps or comes from `sequence.json`. `--sequence-fps` overrides that rate with
uniform timing. The importer reports missing or duplicate numbers and verifies
that every decoded frame matches the first frame's dimensions. The image
decoder accepts 8- and 16-bit integer PNG/TIFF. OpenEXR sequence import is
unavailable in the bundled media runtime. WAV files from a sequence export are
available as separate tracks for an editor.

## A part of a video (section)

The desktop host can run one video over a range of frames: `start_jobs` with `video_range`
`{start_frame, end_frame}`, the end exclusive, for a single video. The host checks that the range
lies inside the video (and below frame 4294967295) and ends after it starts, and sends the engine `start_frame` and
`end_frame - 1` (the engine counts the last frame as part of the range). The clip is written to
`<cache>/LocalSR/sections/`, never to the output folder, and its result row has `section: true`.
A section is a preview of the settings, not a result of the video: it is left out of the media's
`completed_count`, `available_count` and `default_result_id`. It lives with the cache: Clear
cache removes it, and the start-up cleanup (when on) removes clips older than 30 days, and the oldest clips
beyond a cap of 2 GB of their own. They do not count against the cache's 5 GB, so a large clip
never removes a compiled model. The clip's name carries the job's id. A failed section can be
retried on CPU like any other job.

## Legacy recordings

LocalSR accepts AVI/DivX, MPEG/VOB, camcorder transport streams,
WMV/ASF, FLV/F4V, 3GP/3G2 and OGV, alongside MP4/MOV/M4V and MKV/WebM. Recordings whose video or audio codec LocalSR does not include (for example DivX, WMV, H.263 or AAC-only tracks that cannot be copied) require a user-installed FFmpeg.
It normalizes flagged interlacing and non-square pixels before enhancement,
converts legacy audio to Opus for MP4, and prepares labelled SDR VP9 playback copies
when the comparison player needs them. Originals and saved exports are preserved.
Comparison copies are limited to 1280 pixels on the longest edge, 30 minutes and 2 GiB of
temporary files, with a 6 GiB session cache that is cleared on exit. DVD menus, disc images and
encrypted media are out of scope.

## Linux playback

Linux builds stream completed video comparisons to WebKitGTK through a private
loopback HTTP listener. WebKitGTK could reject valid H.264
files opened through the custom asset URI scheme, even when the same files
decoded correctly outside the app. Ordinary HTTP byte ranges fix playback and
seeking, including returning to a completed video while another job runs.
Only the original and completed output authorized by the native queue receive
random, session-lifetime URLs. The listener binds to `127.0.0.1`, serves no
directory, streams with bounded buffers, and closes with the app. Processing and
playback remain local. Legacy playback conversion creates compatible copies before this transport.
AppImages ship only royalty-free GStreamer plugins, so H.264 sources and AV1 outputs that the
system cannot play fall back to VP9 playback copies. Windows and macOS keep their asset
transport.

## HDR conversion and import feedback

The existing enhancement models were trained on SDR RGB. In conversion mode, HDR import uses floating-point YUV-to-RGB decoding, the BT.2100 HLG or ST 2084 PQ inverse transfer, BT.2020-to-BT.709 gamut conversion and a fixed highlight-compression curve before final 8-bit quantization. HLG uses a 1000-nit reference display. The curve does not depend on frame histograms, so an exposure change is not introduced by a changing crop or neighbouring frame.

This is an SDR viewing/export conversion, not an HDR-preserving model or mastering workflow. Dolby Vision files with a supported HLG/PQ base layer use that layer; dynamic Dolby Vision metadata is not applied or carried into the SDR output. Other HDR colour primaries require an external SDR conversion. Aesthetic highlight/gamut choices are fixed, not a promise to match every player's tone mapping. This describes conversion mode; the optional preservation path below does not apply that curve to model/export pixels.

Opening media reports actual worker phases (opening, image/first-frame decode, HDR conversion and thumbnail preparation). The canvas animates and shows elapsed time while waiting, including large images and cloud-backed files. It does not invent completion percentages. Failed previews report the cause and offer Try Again; pending or failed sources cannot be started. Video metadata and its thumbnail share one first-frame decode.

## HLG/PQ preservation (HAT · Labs)

Preservation decodes limited-range BT.2020 YUV into float32 RGB using the explicit
BT.2020 matrix. The original HLG/PQ signal enters HAT in FP32. Tile inference,
face blending and optional output resizing stay floating-point; no 8-bit image
or SDR tone map is used in that processing path.

An experimental source constraint adapts SDR-trained HAT detail: for each
expanded input pixel, subtract the model block's mean in linear BT.2020, then add
its remaining detail to the source's linear RGB. Reduce detail uniformly across
channels when needed to remain in gamut. Each block retains the source's mean
scene light (HLG) or display light (PQ). This conservative constraint can introduce
block-boundary texture and is **not perceptual HDR validation or HDR training**.
The two face forks keep their existing SDR training/selection claims and rights.

Export quantizes once to 10-bit AV1, VP9 or FFV1 (or HEVC Main 10 through a capable system encoder or a user-installed
FFmpeg with `hvc1` in MP4), tags BT.2020 primaries / non-constant-luminance matrix / limited
range and the original HLG or PQ transfer. The worker checks for a 10-bit encoder before loading
the model. No fabricated
mastering-display, MaxCLL, or Dolby Vision metadata is added. Dolby Vision dynamic
metadata is omitted; only a supported HLG/PQ base layer is processed. Other colour
primaries/matrices are rejected. SeedVR2 and de-flicker do not support preservation.

All desktop thumbnails and live tiles are **SDR display previews**;
they do not prove HDR display playback. Full HDR mastering, perceptual model quality,
temporal stability and long-clip/platform acceptance remain unverified. FP32 HDR
requires substantially more memory than the SDR byte-buffer path.

Tests check >700 distinct encoded luma levels on a 1024-step ramp, reference
transfer values, source linear-light block means, float tile/face output, metadata,
VFR, trims and AAC. Local acceptance also uses the original rotated 4K HLG MOV and
bounded real MPS inference with both exact HAT face checkpoints, for HLG and PQ.

## Live video progress

Each actual model tile emits progress within the current frame. ETA starts after
the first completed tile; before that the UI says it is measuring. Estimates use
measured fractional frames and update as work proceeds, including hours/days.
Encoding, variable scene complexity and model warm-up can change the estimate.
The active square follows actual model tile boundaries and completed squares show
sampled real output, with a bounded off-thread JPEG encoder. Frame ownership keeps
late previews from painting into a newer frame. An activity indicator also covers
model preparation; it does not invent completed tiles.
The pending checkerboard and active outline use the same rounded canvas pixels as
the worker's output tile, including partial edge tiles. The decorative background
grid is hidden while rendering so it cannot be mistaken for model tile boundaries.
The current decoded source frame remains visible underneath a translucent grid;
completed HAT regions replace it with real model output. Source-frame JPEGs have
their own bounded encoder and frame ownership, so a late source image cannot erase
completed tiles or put an earlier frame beneath a newer frame's output.

## Optional processing

### Video Restore (no upscaling)

To keep the original video size, choose **Restore** instead of **Upscale**. **What to fix** runs 1× fixes (noise, blur or JPEG artifacts) before encoding. With nothing picked under **What to fix**, no restoration model runs: only frame-by-frame video options (de-flicker, frame interpolation) and **Clean up audio** run. If nothing is turned on there either, **Start** stays disabled. **Upscale** starts at 2× for both photos and videos.

### Frame interpolation · Labs

Frame interpolation is off by default. Under **Advanced > Video > Frame rate**,
choose 2×, 4×, 60 fps or 120 fps for the frame-by-frame engine. The first job
downloads and verifies RIFE 4.26 (about 25 MB); its code and weights are MIT
licensed. **Interpolate** chooses whether RIFE runs after upscaling (the default,
which upscales fewer frames) or before it (smaller interpolation frames, but more
upscales). High resolutions can require substantial time and memory.

The 2× and 4× choices divide each source interval, retaining variable timing and
source frame timestamps. The fixed-rate choices sample a regular grid from the
first frame; a target at or below roughly the source rate is skipped with a warning.
The clip's start and end stay the same, and compatible audio is retained under the
usual media contract. The last frame is held instead of extrapolated. Detected
scene cuts hold the preceding image, while short runs of repeated frames can be
bridged for animation. These are heuristics; inspect motion, cuts and fine detail
for artifacts.

**Slow motion.** Under Result, the Frames select has a third group, **Slow motion (no
sound)**, with **2× slower** and **4× slower** and the length the clip then has. It adds the
same frames as 2× and 4× after upscaling, but plays them at the clip's own rate (twice it
after Scan at Double rate, which the Result head then shows beside the length), so the
video becomes two or four times as long: each frame's time and length are multiplied, and a
variable-rate clip keeps its rhythm. The file has no sound track and no subtitles (stretched
speech is poor at half speed and unusable at a quarter), the Output line says `no sound`, and
Clean up audio is off and keeps its setting for when you leave slow motion. The file name ends
in `_slow`. A slow-motion result is longer than its original, so the viewer opens it in
Enhanced and switches Original and Split off. It needs the engine to list
`video_slow_motion`; it is refused with a rate override, with HDR kept and with a target other
than 2× or 4×.

Interpolation is unavailable with SeedVR2, HDR preservation or an explicit
API/CLI FPS override. It uses CPU when the selected upscaler backend cannot run
the PyTorch model. Real-weight worker runs on Linux CPU have exercised both
orders with audio; Mac MPS performance and memory, system HEVC timing and the
desktop controls still need acceptance on macOS.

### Stabilise

Stabilise is off by default. A ticked **Stabilise** row, first under **Fix**, evens out the
camera's path (`src/localsr/core/stabilise.py`). The choice is the smoothing: **Light**
averages the path over 0.5 s (0.25 s before and after each frame), **Medium** over 1 s and
**Strong** over 2 s, and each cuts 3, 5 or 8 % off every edge. Movement is measured between
neighbouring frames as a shift and a turn from tracked points on a grey copy of at most
640 px, and a pair with too few points counts as no movement. Each frame is corrected and
enlarged in one cubic warp, limited to what the cut-off band covers, so no pixel from outside
the source is shown; width, height, frame count and frame times are the input's. A scene cut
starts a new path. The step runs after Scan and before the fixes, the added frames and the
upscale, holds back only the frames it needs to look ahead (at most 400 MB) and is refused
with HDR preservation. It needs the engine to list `video_stabilise`. On a 1080p test clip
with a random shake of up to 24 px, Medium brought the frame-to-frame jitter from 29.8 px to
0.6 px.

### Temporal denoise

Temporal denoise is off by default. A ticked **Temporal denoise** row takes noise out of a
video over time (`src/localsr/core/temporal_denoise.py`, engine feature
`video_temporal_denoise`). Each frame is averaged with the frames around it of the same
shot: up to 1, 2, 3 or 4 on each side (strength 1 to 25, 26 to 50, 51 to 75, 76 to 100;
the nearer ones count in full first, so a strength between two steps brings the next
frames in part). Motion is measured with OpenCV's DIS optical flow on a grey copy of at most
960 px, a neighbour counts at a pixel by how well it matches the frame there (a 5 px window,
against what two frames of the same surface differ by through noise alone), and a pixel that
motion could not follow keeps its own value. The noise level comes from the frames
themselves: the lower part of the spread of the differences between aligned frames,
smoothed over each shot (a cut starts a new level), taken from the nearest neighbour that is not
the same picture as the frame: a repeated frame (24 to 30 fps conversion, a screen capture)
shows no noise to measure and adds nothing to the average, so it is left out. A cut is a
fall of the correlation of two 32 x 24 grey copies below 0.5 (a flat frame: a mean difference
above 40). Where the frames have times, a neighbour's distance is its time apart in usual frame
intervals, so a pause or dropped frames count as the time they take. Frames with a side under
16 px are handed back unchanged. The step runs on the decoded frames after Scan and Stabilise and
before added frames, Colour, the fixes and the main model, so the fixes see the cleaned
frame; a cut or a new frame size starts a new shot. It works on 8-bit frames and is refused
with HDR preservation. The preview patch leaves it out: it needs neighbouring frames.

The choice of method came from a bake-off on three Wikimedia Commons CC0 clips (see
`Notes/070-work/vtemp`): the clip scaled to 960 px wide as the clean reference, Gaussian noise
of 5, 10 and 20 levels added, 32 frames. Mean over the clips at 10 levels: the noisy frames
28.1 dB, this filter at strength 75 35.4 dB (SSIM 0.952, from 0.790), FFmpeg's `fftdnoiz` with
the noise level given 34.3 dB (0.924), `atadenoise` 32.0 dB, `hqdn3d` (GPL, not shippable)
29.7 dB. At 5 levels `fftdnoiz` is ahead by about a decibel; at 20 levels this filter is ahead by
about four and a half decibels.

### Film grain on video

**Film grain** adds grain after the main model, De-flicker and added frames, to the frames
that are written (`src/localsr/core/grain.py`, engine feature `film_grain`). The parameters are
the strength (0 to 100; 100 is a standard deviation of 10 % of the range), the size
(1 to 8 px; 1 is one noise value per pixel, larger values are softer and coarser), mono or
colour grain and the seed. The pattern of frame `n` is drawn from the seed and `n`, so
no two frames share a pattern and every frame has the same strength. Measured on 120 frames of
a flat 1080p grey: the per-frame standard deviation varies by 0.05 to 0.13 % between frames,
the correlation between neighbouring frames is 0.000 to 0.0004 and the grain averaged over all
frames falls as one over the square root of the frame count, as independent noise does (a
pattern that stays put would stay at full strength). The grain is compressed with the video: at
CRF 18 in SVT-AV1 a strength of 15 made the file twice and 30 four times the size of the
same clip without grain, and most of it survives (measured standard deviation left: 100 to
120 % of what was added, the clean encode's own coding error included). A size of 3 costs less
(2.6 times the size instead of 4 at strength 30). When **AV1 film-grain synthesis** is ticked
for an AV1 export, SVT-AV1 models and denoises the grain (`film-grain` and
`film-grain-denoise=1`) and stores synthesis parameters in the sequence header for the player
to render. On four test clips (720×480 and 1080p) at CRF 18 and strength 25, synthesis still
wrote 1.26–1.86 times the grain-free size, while saving 31–71 % compared with baked grain
(36–86 % at strength 40); at strength 10 or CRF 24, savings shrank or reversed (up to 14 %
larger on a dark clip at CRF 24, strength 10). Without the denoiser on ungrained frames,
the parameter overhead alone was about 1 % (`Notes/070-work/vtemp`).

### De-flicker

De-flicker is off by default and remains Labs: on test clips it removed about 40 % of the still-area shimmer (below). Since 0.6.0 it decides everything from the original video, not from the upscaled frames, and works with every frame-by-frame model (`src/localsr/core/deflicker.py`):

- **Source flicker.** Each frame is compared with its three neighbours on each side, aligned by optical flow on a small copy (longer side at most 320 px). Per block of a 16 × 12 grid the median brightness ratio gives a smooth gain map, which is applied to the output. A median keeps real light changes as steps; a small dead zone leaves clean clips untouched; gains stay within 0.8 to 1.25.
- **Shimmer.** Where the original does not change (judged on a copy of at most 640 px, against its noise level), the output is blended with the previous output frame; a global brightness change is carried over instead of blended away. Since 0.8.0 the previous frame first follows the original's optical flow on that copy, so slow pans and camera shake are steadied too instead of being blended with where the picture was a frame earlier (which softened pans). Flow under 0.15 px of the copy counts as still, so still shots are not resampled. Fast motion, objects that appear or disappear and new picture at the edges get no blending.
- Scene cuts reset both parts. The output-size work runs on the GPU when the job uses one.
- Cost, measured on an M1 Pro: about 37 ms per frame at 1080p output and 45 ms at 4K (the earlier median filter: 250 ms and 880 ms). The motion-following blend of 0.8.0 adds about 15 ms per frame: 64 ms against 46-49 ms at 2880 × 1920 output in the same run, on a Mac shared with other jobs.

On test clips it removed about 40 % of the still-area shimmer (the earlier median filter: about 30 %), most of an injected exposure flicker (PSNR against the clean clip 31.2 → 35.3 dB), and left a 35 % light step and hard cuts unchanged.

With LocalSR Quick on clips made from 30 still photos (12 frames, x4; FT1 plus a pan and a moving object), the motion-following blend calms the shimmer by 36 % on a slow pan (before it: 20 %), by 31 % under camera shake with grain (13 %) and by 21 % under clean shake (1 %), with PSNR-Y 0.2 to 0.3 dB higher than before there. Still shots stay as before (37 to 54 % less shimmer, the same PSNR-Y), and a moving object shows no ghosting. On clean shake the calmer texture costs some LPIPS (0.273 → 0.300; before it 0.291).

SeedVR2 uses the same timed decoding and encoding contract. The worker applies trim bounds, preserves compatible audio on trims, and enforces output frame counts across context overlap. Unsupported image-engine tile, halo, precision, safe-memory, and de-flicker controls are hidden for this engine in the desktop UI.

### Live ×2 on the Neural Engine and Kandinsky VSR 2.0 (Labs)

On Apple silicon Macs, turning on **Live ×2** in **Settings → Labs** adds `localsr_live_x2_v1` (78,060 parameters, PolyForm Shield 1.0.0) to the video models. It doubles videos up to 1280×720 in one streamed pass with decoding, the Neural Engine and VideoToolbox H.264/HEVC encoding running side by side (about 20 fps on an M1 Pro), preserving source audio and cancellation.

**Kandinsky VSR 2.0** (Labs) runs temporal diffusion video upscaling on Apple silicon, NVIDIA CUDA (Windows and Linux) and AMD ROCm (Linux and the Windows ROCm Labs edition), using automatic low-memory plans, streamed execution, out-of-memory step-down and a staged weight cache.

### FlashVSR v1.1 (Labs)

FlashVSR v1.1 Tiny processes 37-frame windows (with 8 frames of run-up from the previous window) in one diffusion step and decodes with its own TCDecoder. It runs on Apple silicon Macs with 8 GB or more unified memory through MLX (compact 4-bit mode on 8 GB Macs). On an M5 or newer with macOS 26.2 it uses the GPU's matrix units (`LOCALSR_FLASHVSR_NAX=0` turns them off). It also runs on AMD ROCm (Linux and the Windows ROCm Labs edition) and NVIDIA CUDA (Linux and Windows) with 12 GB or more VRAM through PyTorch using LocalSR's block-sparse attention dispatcher (FlexAttention, Triton, or pure-PyTorch gather attention; the packaged builds leave Triton out, so Triton attention needs a source install). Large frames are split automatically into 128-aligned tiles sized to available GPU memory, and outputs follow the chosen resolution up to 4× directly (larger sizes resize the 4× output). DirectML, Intel XPU, OpenVINO, and CPU are not supported for FlashVSR, and HDR preservation remains disabled.

### FlashVSR+ Turbo and Base (Labs)

FlashVSR+ ([OpenImagingLab/FlashVSR_Plus](https://github.com/OpenImagingLab/FlashVSR_Plus)) uses the FlashVSR v1.1 network with new weights. It runs in the same PyTorch engine (engine kind `flashvsr`, chosen by `model_id`), with the same tiling, memory budget, gather attention and color fix. The port changes only what FlashVSR+ changes:

- The stream runs 4-latent chunks after a one-frame warm-up, so it takes 16n + 1 frames. The catalog window is 45 frames (49 padded), with 8 frames of overlap.
- Sparse attention ranks the blocks of both temporal windows in a chunk together (top-k ratio 2.5), and the KV cache keeps the last 3 temporal windows.
- Turbo uses sliding local attention (3×3 blocks, one cached temporal window) in every layer except 0, 6, 12, 18 and 24. Base uses global sparse attention in all 30 layers.

It runs on NVIDIA CUDA and AMD ROCm only. The MLX engine has v1.1 only, so the library marks FlashVSR+ as unavailable on a Mac (`unsupported_backends: ["mps"]`). FlashVSR+'s BSA kernels, temporal compression and segment decoding are not ported; sparse attention uses LocalSR's `rocm_attention.py` dispatcher (including FlexAttention/Triton where enabled).

Checked on an RTX 4060 Ti (16 GB, Windows 11, PyTorch 2.13 cu130, gather attention):

- On Vid4 calendar (640×512, 41 frames, seed 1, no color fix), the port's output differs from FlashVSR+'s own output by 43.6 dB PSNR-Y for Base and 41.1 dB for Turbo. FlashVSR+'s two kernels (Triton and SDPA) differ from each other by 44 dB and 46 dB. A layer-by-layer comparison shows only gradual bfloat16 drift.
- FlashVSR v1.1 output stays bit-identical after the change.
- 480×256 → 1920×1024, 33 frames, 3 tiles: Turbo 42 s (8.0 GB peak), Base 63 s (9.7 GB peak), against 79 s for v1.1.

The 3B FP16 and FP8 variants support NVIDIA CUDA and AMD ROCm through the
[vendored upstream implementation](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler).
ROCm uses PyTorch's `cuda:0` device identifier internally; that identifier does not
require an NVIDIA GPU. FP8 reduces weight storage and download size, while working
memory still depends on the clip and output resolution. HDR preservation remains
disabled for both variants.

Packaged workers include Diffusers' dependency metadata as well as its modules; without the
`requests` distribution record, SeedVR2 failed to load in an early Linux package despite a
healthy worker handshake.

Local acceptance on an RX 9060 XT (16 GB, ROCm 7.2 / Torch 2.13) with
SeedVR2-3B FP8 and memory saving completed five frames from the original rotated
4K HLG MOV at **2160×3840 SDR** in 277.6 seconds. Peak PyTorch allocation was
9.93 GiB, minimum sampled free VRAM 1.33 GiB, and peak sampled worker RSS
10.44 GiB. The output decoded successfully and was visually inspected. The
installed frozen worker also completed eight source frames across two clips at
720×1280 SDR in 64.7 seconds. These are short functional checks, not a completed
four-minute export or a restoration-quality certification. Small VAE tiles can
leave visible grid seams; substantial speed and image-quality tradeoffs remain.

Visual acceptance also found corrupt colour conversion on ROCm 7.2/gfx1200:
tall `[N,3] @ [3,3]` GEMM results diverged after pixel row 524,288, creating
repeated image blocks. The decoded model output was intact before colour
correction. LocalSR uses equivalent per-channel matrix arithmetic on ROCm;
large-image tests compare it against CPU, and a LAB identity check on the AMD
machine reduced mean absolute error from 0.51 to below 0.000001. CUDA/MPS retain
their existing matrix path. This does not change model weights or manufacture
additional image detail.

Its **Output resolution** control either follows the chosen scale or sets the
shorter edge to 256, 512, 720, 1080, 1440 or 2160 pixels. The inspector explicitly
warns when this reduces the source dimensions and loses fine detail. A smaller requested output
downsamples a large input on CPU before buffering or GPU upload; the line beside
the start button shows the actual output dimensions. Existing settings keep their selected scale. The
stream holds one model window including context instead of 33 fresh frames, and
reuses models on CPU between clips so the VAE and diffusion weights do not both
remain resident on the GPU. MPS checkpoint dtype conversion also happens on CPU
to avoid retaining two full weight copies on the GPU during loading.
**Reduce GPU memory** is enabled by default, including for existing settings and recipes.
It uses five-frame windows and 128-pixel VAE tiles with 16-pixel overlap. On CUDA and
ROCm, all 32 diffusion blocks, I/O components and intermediate tensors offload to CPU,
using the vendored upstream BlockSwap and tensor-offloading controls. This trades
system RAM and transfer time for lower GPU residency. MPS retains five-frame windows
and 128-pixel tiles without block swapping because its GPU shares system memory.
Disabling the option on CUDA/ROCm restores nine-frame windows and 512-pixel tiles.
Smaller tiles and shorter windows can affect seams and temporal consistency; they
are not a guarantee that large outputs fit. Output resolution never changes silently.

The SeedVR2 inspector measures GPU allocated, reserved, peak allocated and free/total
memory, worker RSS and available system RAM every second during processing. The
current VAE/diffusion stage, output dimensions and clip limit accompany each sample.
Reserved memory includes allocated tensors and PyTorch's cache. Free VRAM also reflects
other applications and allocations outside the PyTorch allocator. These are separate
measurements, not additive estimates. MPS shows allocation without inventing a separate
VRAM pool; unavailable telemetry is labelled. OOM captures are retained before model
cleanup and included in Copy diagnostics. Cached GPU allocations are released
after video jobs, including failures, once exception frames and models are gone. A new job clears the previous sample.
Selecting FP8 loads that exact checkpoint even when the FP16 bundle is also installed.

These controls follow the [upstream memory guidance](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler#-limitations).
LocalSR does not disable GPU safety limits or treat a model's weight size or nominal
16 GB baseline as a workload fit guarantee.

SeedVR2 reports real model verification, loading, frame reading, clip encoding,
enhancement, decoding and finishing stages. Its source preview advances with each
model window. During VAE encoding and decoding, the outline follows the actual
overlapping regions, clipped to the unpadded frame. During diffusion, the whole
frame pulses because the model processes the clip together. It shows enhanced
pixels after the clip finishes, without presenting intermediate latents as an
enhanced picture. ETA starts after the first completed clip.
Memory failures suggest reducing the output resolution or using tiled HAT-S;
the app does not disable MPS memory limits or silently reduce output resolution.
Large outputs and long-clip quality still require hardware acceptance.
Local functional acceptance on a 16 GB Apple-silicon Mac completed ten frames from
a rotated 4K HLG source at 256×454 SDR, through three streamed clips, with source
timing and stereo AAC retained. It took about 4½ minutes. This is a small-output
test, not evidence that a full 4K/8K job is practical or that the restoration is
perceptually faithful. Use the frame-by-frame engine when SeedVR2 exceeds the
available memory or time budget.

Faces on video tracks each face (found every sixth frame and followed in between) and stays Labs for its quality; see [Models](models/README.md#faces-and-other-steps).

## Visual local benchmark

After installing and verifying the Quick model in LocalSR, use a **new** output directory:

```sh
.venv/bin/python scripts/benchmark_video.py --device auto --output /tmp/localsr-video-review
open /tmp/localsr-video-review/index.html
```

The script does not download models or make network requests. FFmpeg constructs small synthetic fixtures; the real Quick model and production PyAV pipeline enhance them. The self-contained report works from disk and includes:

- Five source/output clip pairs: constant rate with audio, variable rate, portrait rotation, a variable-rate trim, and de-flicker.
- Synchronized playback, seeking, optional output audio, downloads, measured frame timing, and exact result JSON.
- A seven-frame moving-square strip from the actual de-flicker function.
- An explicitly identified temporal routing check using an identity substitute, not actual SeedVR2 inference.

This suite is a regression and visual-inspection aid, not a perceptual quality score or a hardware ranking. Passing generated fixtures does not finish installed-platform acceptance. Long clips, resource pressure, queue behaviour, real audio and subtitle combinations and webview playback are covered by the manual cases in [Testing](testing.md).

## Cancellation and memory controls

Processing settings lock from Start until processing or cancellation finishes. Media selection and diagnostics remain available. SeedVR2 checks cancellation between model modules even when live previews are disabled. If a video worker does not respond to stop within eight seconds, the host resets it. When the worker starts saving a partial video, it has up to ten minutes to finish before the host resets it. The host removes its temporary output directory and starts a fresh worker. Existing finished exports are preserved.

Reduce GPU memory is available for NVIDIA CUDA and AMD ROCm. Apple Metal and CPU use the smaller clip/tile plan automatically; Metal does not use the CUDA block-offload option. Intel backends do not expose an unimplemented offload switch. HAT’s Safe memory control remains a separate image-pipeline option.

### RIFE checkpoint comparison

On 2026-11-09 we compared the MIT-licensed Practical-RIFE 4.25, 4.26 and
4.25 lite checkpoints on a CPU (PyTorch 2.13 CPU, four threads). Each
640×360 synthetic 60 fps clip supplied six even-frame pairs; the intervening
frames were held out. Scores are mean per-frame RGB PSNR (dB) and Gaussian
11×11 RGB SSIM. The scene-cut guard was enabled. The 1080p times are median
synthesis times for three frames after warm-up; they exclude decoding. Lite
uses its upstream network dimensions and scales. No external footage was named
in the research, and LPIPS was unavailable. The environment had CPU-only
PyTorch, so no GPU result was collected.

| Synthetic clip | 4.25 PSNR / SSIM | 4.26 PSNR / SSIM | 4.25 lite PSNR / SSIM |
| --- | ---: | ---: | ---: |
| testsrc2 | 26.68 / 0.9640 | 26.78 / 0.9645 | 26.31 / 0.9621 |
| mandelbrot | 24.72 / 0.9707 | 24.60 / 0.9701 | 25.42 / 0.9739 |
| moving text and line art | 25.50 / 0.9868 | 26.65 / 0.9887 | 23.60 / 0.9829 |
| fast pan | 9.68 / 0.8044 | 9.68 / 0.8044 | 9.68 / 0.8044 |
| scene cut | 22.24 / 0.8576 | 22.28 / 0.8578 | 22.24 / 0.8576 |
| 1080p seconds/frame | 1.30 | 1.41 | 1.22 |

The guard identified the intentional cut, but also treated all six fast-pan
pairs as cuts, so those scores measure the guard's hold behavior rather than
model quality. These short synthetic clips cannot establish general perceptual
quality. We chose 4.26 for its stronger text and line-art result and small
advantage on testsrc2, accepting a small mandelbrot regression and the measured
CPU cost. The upstream author recommends 4.25 for most scenes. Checkpoint
provenance and verified hashes are in [model licenses](model-licenses.md).

## Edge cases

These came from [Known limitations](../KNOWN_LIMITATIONS.md), which keeps only the limits most
people meet.

- **Network sources.** The built-in video decoder opens local files only; it does not fetch
  network playlist segments.
- **Linux comparison at mixed frame rates.** On Linux, comparing videos with different frame
  rates can show one side a frame early after a frame step or seek (GStreamer in WebKitGTK);
  playback and same-rate comparisons stay in step.
- **Interlacing.** Interlacing is deinterlaced when the file is tagged, when a field order is set
  by hand in the Scan row, or when the scan check finds it. The scan check reads only the first
  120 frames (about four seconds): a video that opens on a still title says "unclear" and is kept
  as it is, and one that mixes film and video later on is treated as what its start is. Film
  (inverse telecine) undoes a regular 3:2 pulldown to 23.976 fps, and runs only on frames at 29.97
  or 30 fps (by the file's rate and its timestamps); a broken cadence (edits made after the
  pulldown) leaves a few frames deinterlaced instead of matched. At other rates the check pairs
  fields that match but drops no frame, and 2:2 or other pulldowns are not undone. A pulldown that
  was field-matched already but kept its repeated frame (one in five) is found as film from that
  repeat. A video LocalSR cannot decode is checked on its first 120 frames, which the system codecs
  or your FFmpeg convert first; a check stops after 60 s. A clip the system decoder opens
  carries no field flags, so Double rate there assumes top field first: set the order by hand if
  motion jumps back and forth.
- **`.mov` files.** The extension says little about compatibility: the codec, colour metadata,
  transforms and audio tracks all matter. Spatial audio and unsupported tracks are dropped with a
  warning.
- **Formats not offered.** ProRes 4444 and DNxHD/DNxHR are not offered. Image sequences accept and
  export 8- and 16-bit integer PNG and TIFF only (no EXR, no alpha-preserving sequence export),
  unprofiled stills are treated as SDR RGB, and separate 48 kHz PCM WAV soundtracks are written on
  export and not re-attached on import. Sequence output is checked with ffprobe and decoders.
- **Slow motion in other programs.** A player that ignores frame times and trusts the header plays
  slow motion right; an editor that assumes a constant rate on a variable-rate source may not.
- **Temporal denoise.** It holds back up to four frames on each side while it looks ahead and never
  averages across a cut. Fast motion, motion blur, objects that turn or are uncovered, and flicker
  that changes whole frames are kept as they are rather than averaged, so noise stays on them and a
  moving object is only denoised where it moved little. A clip with almost no noise is left almost
  unchanged, and noise that is the same in neighbouring frames (compression blocks, a fixed-pattern
  sensor) is not noise to it. On 4K video, motion estimation took about 1.36 s per frame at
  strength 75 and 1.65 s at 100 on an M1 Pro, with about 1.4 to 1.5 GB of RAM.
- **Film grain.** The live preview while a video exports shows the frames before the grain.
- **SDR to HDR** is a fixed, standard curve (Report ITU-R BT.2446-1 Method C), not a model: it
  brightens highlights by their level alone, so it cannot tell a lamp from a white wall, and large
  clipped areas (an overexposed sky) become large bright areas at high strength. Colours stay
  within BT.709; nothing is made more saturated than the source. The source is taken to be BT.709
  (also for BT.601 standard-definition video, whose primaries differ slightly). It runs with the
  frame-by-frame engine only and needs a 10-bit export (HEVC, AV1, VP9 or FFV1; not H.264 or
  ProRes). HDR10 metadata: HEVC gets the mastering display and the measured MaxCLL/MaxFALL; AV1
  gets the mastering display only (its encoder starts before the light levels are known); VP9 and
  FFV1 carry the BT.2020/PQ colour tags only. HEVC through your FFmpeg gets the metadata from x265
  only, not from a hardware encoder: an FFmpeg whose only HEVC encoder is a hardware one (checked
  with `hevc_videotoolbox` in FFmpeg 9.1) writes neither the mastering display nor MaxCLL/MaxFALL,
  and such an export keeps the lossless master. The system encoders (macOS, and Windows with a
  HEVC Main 10 encoder) stream such an export when a tiny test export shows that they keep
  MaxCLL/MaxFALL only in the movie's `clli` box, which LocalSR fills in after the last frame;
  otherwise the export keeps the lossless master. HLG export on macOS is tagged Dolby Vision 8.4 by the system
  encoder. A video that is already HDR skips the step: it stays HDR when HDR is kept, and is saved
  as SDR when the HDR setting converts to SDR.
- **Dehalo and Natural sharpen** run at the final output size after Text and Faces, for SDR only
  (refused when HDR is preserved, including mixed SDR/PQ clips). On video, Natural sharpen resets
  its noise average at scene cuts using a 32×32 luma thumbnail difference rather than container cut
  metadata. On 16-bit photos, luminance weights follow linear matrix ICC profiles; non-linear or LUT
  profiles fall back to Rec.709 weights.
- **Time estimates** are measured from completed tiles and frames, so they appear only after the
  first results and change with the scene.
