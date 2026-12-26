# Known limitations

These are the limits you are most likely to meet, grouped by what you are doing.
Each group links to the details.

## Before you start

- AI upscaling reconstructs detail. Faces, text and fine patterns can look sharp and still differ
  from the real scene, especially at 4×. Check the result and keep your originals: LocalSR saves
  every result as a new file and never overwrites a source.
- A photo, RAW file or video frame can have at most about 179 megapixels. A 4× result has 16
  times as many pixels, so a much smaller source can already be too large for the memory.

## Your computer

LocalSR runs on:

- Macs with Apple Silicon (M1 or newer) and macOS 14 or later, on the Neural Engine and the GPU.
- Intel Macs with macOS 14 or later, from v0.8.0-beta, in the Intel Mac edition (Labs): on the
  processor only, without editing, and without unverified `.pth`, `.pt` and `.ckpt` checkpoints.
- NVIDIA GTX 16 / RTX 20 series cards and newer with CUDA on Windows and Linux, with driver 580
  or newer. Older NVIDIA cards use DirectML on Windows, and GTX 10, Tesla P100, V100 and Titan V
  cards on Linux can use the CUDA 12 (Legacy) AppImage (Labs, driver 525 or newer).
- AMD graphics cards with ROCm on Linux, DirectML on Windows, or the Windows 11 AMD ROCm edition
  (Labs, Radeon RX 6800 / 6900, RX 7000 and RX 9000); Intel graphics with DirectML or OpenVINO,
  or an Intel XPU Labs edition for supported Intel Arc and Core Ultra GPUs on Windows 11 and Linux;
  and Intel Core Ultra NPUs through OpenVINO (in editions other than Intel XPU).
- The processor on every system.

What to expect:

- On a Mac, the first job with a model and tile size prepares it for the Neural Engine (on an M1
  Pro 1 to 40 seconds and up to about 4 GB of memory). Later jobs reuse it.
- The first time a model runs on a DirectML or OpenVINO card, LocalSR compares the result with the
  processor's. If they differ, the job stops and says so, and you can run that model on the
  processor.
- With ROCm, the first SeedVR2 or Kandinsky ImageSR run at a new size compiles GPU kernels for
  several minutes. Do not cancel a job that looks stuck at its start.

Details: [Platforms and hardware](docs/platforms.md).

## Installing and updating

- The Windows installers are not code-signed, so SmartScreen warns first: choose **More info**,
  then **Run anyway**.
- The offline CUDA, ROCm and XPU editions come in parts that go into one folder. The standard
  download fetches the right engine by itself.
- An AppImage updates itself only from a folder you can write to; one under `/opt` owned by root
  is updated by hand.
- The Windows installer cannot roll back an update that fails halfway, for example on a full
  disk. Run the full installer again; settings, recipes, the queue and models are kept.
- A portable copy never updates itself: unpack the new zip and move `LocalSR-Data` into it.

Details: [Downloading and installing](docs/download.md), [Updates and portable copies](docs/updates.md#portable-copies).

## Opening and saving files

- On Linux, H.264, HEVC and AAC (most phone videos) need an FFmpeg you install yourself;
  LocalSR shows the command. On macOS they go through the system codecs (`localsr-media`,
  AVFoundation) and on Windows 10/11 through `localsr-media.exe` (Media Foundation; HEVC
  requires an installed Windows HEVC transform, or a user-installed FFmpeg).
- HEIC, HEIF and JPEG XL photos open on a Mac only. Animated GIFs use their first image.
- A DNG result holds the developed picture, not the sensor data: clipped highlights stay clipped,
  and noise reduction and sharpening are baked in.

Details: [Media formats](docs/licensing-media.md), [DNG output](docs/metadata.md#dng-output).

## Video

- Video is not real time. A five-minute 480p clip upscaled 2× with SPAN took about 100 minutes on
  a Radeon RX 9060 XT. Try a short clip first.
- Video is upscaled one frame at a time, so fine detail can flicker.
- The default format, Automatic, writes HEVC on macOS and supported Windows PCs for SDR MP4
  and AV1 otherwise. Some older players cannot open AV1; choose VP9, or H.264 through the
  system codecs (macOS and Windows) or your FFmpeg.
- Slow motion is saved without sound.
- Stabilise crops 3, 5 or 8 % off each edge. It does not remove rolling-shutter wobble.
- Film grain makes a video file several times larger.

Details: [Video support](docs/video-support.md).

## Photo fixes

- Dust & scratches and Remove objects work on photos, where you paint. A mark across a face or
  lettering can come out wrong, and a large object can be filled with a copy of something else.
  Find marks finds dust specks well but misses long thin scratches, so paint those by hand.
- Remove background finds one main subject and does not follow single hairs exactly. A JPEG or
  HEIC choice is saved as PNG, to keep the transparency.
- Colour guesses plausible colours for black-and-white photos rather than restoring original
  colours; skies can come out pink. Do not use it on faded colour photos, where it replaces any
  remaining colour.
- Text keeps GAN and generative upscalers from inventing letter shapes, at the cost of softer
  letters; leave it off with faithful upscalers like HAT. Lettering under about 10 pixels high
  stays hard to read.
- Blur (NAFNet GoPro and REDS) is for blurred photos only: on sharp photos it can soften detail,
  leave a tile seam, or refuse the image. NAFNet on some scans and noisy photos, and SPAN on some
  repeating patterns, can give an unstable result. LocalSR retries that part and refuses to save
  rather than write a broken file.

Details: [Models](docs/models/README.md), [Dust and scratches](docs/dust-detection.md).

## Edit with a prompt

- An edit comes out at 512, 768 or 1024 px on the long side, as a new PNG. With **Paint mask…**
  only the painted area changes, and the photo keeps its size.
- Download sizes vary by model and quantisation. The Model library shows the files you still need.
  On a 16 GB Mac, Qwen Image Edit 2511 needs most of the memory; its larger sizes need 24 GB or
  more.
- Windows and Linux PCs without a supported editing GPU can run FLUX.2 klein 4B at 512 px on the
  processor when enough system memory is free (about 16 GB+ PCs for Q4_0), which takes longer
  than a GPU edit. Mage-Flow-Edit-Turbo is a Labs model (with Microsoft's research-only notice)
  that also runs on the processor and is never chosen automatically.

Details: [Image editing](docs/image-editing.md).

## Labs features

Labs features work, but each has a known gap:

- **SeedVR2** and **Kandinsky VSR 2.0** (video) need a lot of memory and time: SeedVR2's 7B sizes
  ran out of memory at 1080p on a 16 GB Mac. SDR only.
- **FlashVSR v1.1** and **FlashVSR+** (video): a report of macOS restarting the graphics card on
  a large Mac with v1.1 is still open ([#216](https://github.com/HerRei/local-upscale/issues/216));
  FlashVSR+ runs on NVIDIA CUDA and AMD ROCm only.
- **Live ×2** (video, Apple silicon Neural Engine): doubles videos up to 1280×720 only.
- **Kandinsky ImageSR 2.0** (including **Flash** and AMD **INT8**), **VOSR 2.0** and **Recover**
  (photos): generative diffusion upscalers and one-step restoration redraw the photo, can invent
  fine texture and alter faces or lettering, and need substantial GPU or Mac unified memory
  (Kandinsky ImageSR 2.0 Q8 took about 13 minutes for a 1 MP photo at 4× on an M1 Pro).
- **TreeNet RAW denoise** and **Expand**: TreeNet works on supported camera RAW files before
  development; Expand enlarges single photos by up to half per side without masks or reference
  images and marks the file as an AI composite.
- **Frame interpolation** (RIFE) can take a fast pan for a scene cut and repeat a frame.
- **De-flicker** removes part of the shimmer of a frame-by-frame upscale (about 40 % on test
  clips).
- **HDR preservation**: the models were trained on SDR, so judge the HDR result by eye.
- **Reflections** (photos) requires an Apple silicon GPU or a supported discrete CUDA or ROCm GPU,
  with 8 to 16 GB of graphics memory.
- **Low light** (photos) needs 6 GB of graphics memory on discrete NVIDIA CUDA or AMD ROCm cards
  (about 7.8 GB on Intel XPU), about 8 GB on the CPU, or a Mac with 16 GB.
- **Faces** can change how a face looks on a poor source; turn the strength down if it does.
- **Suggestions** (Settings → Labs) rarely suggests a noise fix for real camera noise yet.
- **RealPLKSR ×4 HFA2k** (anime) can soften fine lines, darken paper and wash out colour
  ([#97](https://github.com/HerRei/local-upscale/issues/97),
  [#122](https://github.com/HerRei/local-upscale/issues/122)).

## Models

- No model is bundled. Each downloads from its author the first time you choose it, which needs a
  network connection.
- Pickle-based `.pth`, `.pt` and `.ckpt` files can run code when they load, so LocalSR refuses one
  until you tick *Allow this pickle-based checkpoint*. Do that only for files you trust.
  `.safetensors` files work directly.
