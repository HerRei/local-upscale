<h1>
  <a href="https://localsr.com/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/assets/localsr-wordmark-dark.svg">
      <img src="docs/assets/localsr-wordmark-light.svg" alt="LocalSR" height="40">
    </picture>
  </a>
</h1>

<p>
<a href="docs/assets/README.md">
  <img src="docs/assets/cliffs-split.webp" width="100%" alt="A detail of sea cliffs with a lighthouse. Left of a thin line are the original pixels, only enlarged. Right of the line is the same detail after a 4× upscale in LocalSR">
</a>
</p>

*One 330 × 165 pixel detail of my own photo. Left of the line it is only enlarged. Right of the line is a
real result from LocalSR Photo S, the Quick model for photos, with no added sharpening.
[Image credits and processing details](docs/assets/README.md).*

LocalSR is a free desktop app for upscaling photos, cleaning up noise and blur,
and enhancing video. Choose an image, pick Quick or Best, and compare the result
with your original. The models run on your computer, and your photos stay there too.

There is also a small [phone app](#phone-app) for Android and iPhone that upscales
photos on the phone itself.

Get it from the [download page](https://localsr.com/download/), or
[try it in your browser](https://localsr.com/demo/) first. The
[user guide](https://localsr.com/guide/) explains the app, and the
[changelog](CHANGELOG.md) lists what changed in each version.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/localsr-window-dark.webp">
  <img src="docs/assets/localsr-window-light.webp" width="100%" alt="The LocalSR window on a Mac: my photo of sea cliffs ready for a 4× upscale with Best, with the input list on the left and the Enhance panel with preset, method, size, model and clean-up steps on the right">
</picture>

## Why I built it

LocalSR started out of necessity. For a long time I upscaled pictures with the
HAT-L models, but only through the terminal. At some point I wanted a proper app
for it, and most of what I found was subscription-based, really complicated or
outdated. So the decision was clear. With the help of Claude and a clear idea of
what I wanted, I built a super-resolution app that puts research-level models in
one place and runs them on your own computer. The results are impressive, but
they are not my work. My work is making these niche but incredible models a lot
more accessible. They are meant to be used anyway: almost every model the app
downloads is published under an open licence (Apache-2.0, BSD-3-Clause, MIT or
CC BY 4.0 at the moment), and the app shows you each licence before it downloads
anything.

## What it does

- Enlarge photos and artwork by 2×, 3× or 4×, or to an exact size in pixels or for
  print. Quick is a good start, and Best spends more time on photo detail.
- Clean up noise, blur and JPEG artifacts first, or add colour to black-and-white
  photos and videos, then enlarge.
- Paint over dust, scratches or an object you want gone, and LocalSR fills the place
  from the picture around it. It can also look for dust and scratches by itself.
- Compare the original and the result with a slider, or hold M to see the original.
- Enhance video frame by frame, with the source timing, rotation and audio kept.
- Process a whole folder or a queue, and save a setup as a recipe.
- Edit with a prompt, with FLUX.2 klein, Mage-Flow-Edit-Turbo or Qwen Image Edit, the whole
  photo or only a painted area. [About editing](docs/image-editing.md).

It opens JPEG, PNG, WebP, TIFF, AVIF, GIF, JPEG 2000 and camera RAW files, and on
the Mac also HEIC and JPEG XL. It saves PNG, JPEG, TIFF or WebP, on the Mac also
HEIC, and a camera RAW photo also as a DNG for your RAW editor. Videos can be MP4,
MOV, MKV, WebM and other common formats, and are saved as AV1, VP9 or FFV1, or on
the Mac also as HEVC or ProRes.
[Video support](docs/video-support.md).

Quick uses LocalSR Photo S, my own model, or Photo M on graphics cards with 6 GB
or more. Best uses RealPLKSR NomosWebPhoto by Philip Hofmann, or Photo M when
LocalSR runs on the processor alone. The library also has SPAN NomosUni, HAT,
Real-ESRGAN, SwinIR, NAFNet, SCUNet, FBCNN and DDColor, and each model shows its
size, licence and source before you download it. The
[model guide](docs/models/README.md) describes them.

## Runs on

- **Mac:** Apple Silicon (M1 or newer) with macOS 14 or later. Models run on the Neural
  Engine and the GPU. From v0.8.0-beta, Intel Macs with macOS 14 or later get the Intel
  Mac edition, a Labs build that runs on the processor only and leaves out some features.
- **NVIDIA:** RTX 20 series cards and newer with CUDA, on Windows and Linux, with driver
  580 or newer. Older NVIDIA cards run with DirectML on Windows.
- **AMD:** ROCm on Linux and DirectML on Windows.
- **Intel graphics:** DirectML on Windows and OpenVINO on Windows and Linux.
- **Any computer:** every download also runs on the processor alone.

On Windows and Linux, LocalSR checks your graphics card when it first starts and offers the
engine for it. [Platforms and hardware](docs/platforms.md) has the details.

## Download

The [download page](https://localsr.com/download/) and
[GitHub Releases](https://github.com/HerRei/local-upscale/releases) have the same files.

- **macOS v0.8.2-beta:** Apple Silicon (M1 or newer) and macOS 14 or later. Signed
  and notarized, and it updates itself.
- **Windows v0.8.2-beta:** Windows 10 or 11 on x86-64. The installer is unsigned,
  so SmartScreen warns first: choose **More info**, then **Run anyway**.
- **Linux v0.8.2-beta:** an x86-64 AppImage, or a .deb for Ubuntu 22.04+ and
  Debian 12+.

On a Mac you can also install it with [Homebrew](https://brew.sh/):

```bash
brew install --cask herrei/tap/localsr
```

Offline installers, portable versions, checksums and uninstalling are in
[Downloading and installing](docs/download.md).

## Phone app

LocalSR also exists as a small app for phones, with its own version numbers. It
upscales photos 4× on the phone itself, with two built-in models and no network
access. Videos, Restore and the larger models stay in the desktop app.

- **Android 10 or later:**
  [download the APK](https://github.com/HerRei/local-upscale/releases/download/mobile-v1.0.0/LocalSR-mobile-1.0.0-android.apk)
  (28 MB, [release notes and checksum](https://github.com/HerRei/local-upscale/releases/tag/mobile-v1.0.0)),
  also on [itch.io](https://herrei.itch.io/localsr). Open the file on the phone and
  allow the install once.
- **iPhone, iOS 27 or later:** [on the App Store](https://apps.apple.com/app/id6837801876).

More on the [phone app page](https://localsr.com/phone/). The source is in
[mobile/](mobile/README.md).

## Supporting LocalSR

LocalSR is free and stays free, whether anyone donates or not. Nothing in the app is
locked behind a donation. These are the costs I carry for it:

<a href="https://github.com/sponsors/HerRei">
  <picture>
    <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/support-costs-phone-dark.webp">
    <source media="(max-width: 600px)" srcset="docs/assets/support-costs-phone-light.webp">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/support-costs-dark.webp">
    <img src="docs/assets/support-costs-light.webp" width="100%" alt="My photo of sea cliffs, split into three parts by cost. Two parts are sharp: the Apple Developer membership to sign the Mac app, $99 a year, and the localsr.com domain, about $16 a year. The third part is still pixelated: the certificate to sign all the Windows builds, €49, not bought yet">
  </picture>
</a>

The sharp part is paid. The pixelated part is the certificate I still need, so that
Windows stops showing LocalSR as an unknown publisher. If you like the app and want to
help, you can [sponsor me on GitHub](https://github.com/sponsors/HerRei).

## Limits

- Upscaling reconstructs detail. Faces, text and fine patterns can look sharp and
  still differ from the real scene, especially at 4×. Results are saved as new
  files, so your originals stay untouched.
- Video is upscaled one frame at a time, so fine detail can flicker.
- Large images and long videos can take hours. Try a small one first.
- On Windows and Linux, phone videos (H.264, HEVC, AAC) need an FFmpeg you install
  yourself. On the Mac they open through the system.
- The Windows installer is not code-signed, so SmartScreen warns before it runs.

[Known limitations](KNOWN_LIMITATIONS.md) lists the rest on one page, Labs features included.

## What leaves your computer

There is no account, and your images and videos are never uploaded.

A fresh install starts with a short setup, and nothing goes over the network before
you finish it. Its first page presents three enabled-by-default switches: automatic
update checks, an anonymous update count and crash reports. You can switch each one
off there before finishing setup, or later in Settings.

- **Update check:** at launch, LocalSR reads its update feed (for the beta,
  `localsr.com/updates/beta.json`). Updates come from GitHub Releases, and the app
  checks their signature before it replaces anything.
- **Anonymous count:** after a check, the app sends at most one successful count per UTC day with its version,
  platform and channel to my Mac mini at `macmini-ci.tail34a4e0.ts.net`, without an
  install ID or cookies (failed attempts may retry on a later check that day).
- **Crash reports:** stored only on your computer and never sent by themselves. A
  report holds the app and system versions, the device kind, the running task and
  model, and redacted error details. You can read it and choose to open a GitHub
  issue with it.
- **Benchmark leaderboard:** only in builds that have one. Nothing is sent until you load
  the public board or choose *Share result* in the Benchmark panel; after you have loaded
  it once, it loads again when you open the panel. Sharing sends that run's benchmark
  result (scores, times, device, preset and model speeds) without your IP address. The
  server writes no persistent IP address, cookie or request log, holding IPv4 addresses or
  IPv6 network prefixes only in memory (1-hour window) to rate-limit abuse.

The Microsoft Store edition neither checks for updates nor sends the count. Models
download from their authors on GitHub or Hugging Face when you choose them, and the
face-detection model downloads the first time a face-aware job runs. Once your
models are downloaded, LocalSR works offline. [Privacy details](https://localsr.com/privacy/).

## FAQ

**Why is it free?** It's my own project, made alongside uni. There is no paid
version, no account and no advertising, and the desktop app is free software
under the GNU AGPL v3.

**Can I use my own models?** Yes. Compatible `.safetensors` files work as a custom
checkpoint for upscaling and restoration. `.pth`, `.pt` and `.ckpt` files can run
code when they load, so the app only uses one after you tick *Allow this
pickle-based checkpoint*. Do that only for files from a publisher you trust. For
editing, **Use your own edit model…** in the model library takes local GGUF or
safetensors files. [Models](docs/models/README.md).

**How do I uninstall it?** [Uninstalling](docs/download.md#uninstalling) lists the
folders to delete on each system.

## Feedback and contributing

Please report bugs on [GitHub Issues](https://github.com/HerRei/local-upscale/issues)
with your app version, model, device and the steps that led to the problem.
*Copy diagnostics* in the app adds the hardware details. Security reports go to
[SECURITY.md](SECURITY.md), and anything else to
[me@hermesreisner.com](mailto:me@hermesreisner.com).

To build LocalSR from source or send a change, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

Copyright © 2026 Hermes Reisner and LocalSR contributors.

From 0.7.0 on, the LocalSR desktop app is free software under the GNU Affero
General Public License, version 3 only ([LICENSE](LICENSE)), with the additional
terms in [LICENSE-EXCEPTIONS](LICENSE-EXCEPTIONS): permission to ship the NVIDIA,
Intel, Microsoft and AMD GPU runtimes under their own terms, and no rights to the
LocalSR name or logo. Versions up to 0.6.4 stay under the MIT licence, and so do
the phone app in [mobile/](mobile/LICENSE) and the Lightroom Classic and Photoshop
plugins in [integrations/](integrations/LICENSE).

Models are not part of LocalSR and keep their authors' licences, which the app
shows before each download. Most are under Apache-2.0, MIT, BSD-3-Clause or
CC BY 4.0. LocalSR Faces, Photo Check and Live ×2 are under the PolyForm Shield
License 1.0.0: you can use what they make from your photos and videos freely, but
not the models themselves in a competing app or to train another model. Live ×2 was
trained on frames from REDS (Nah et al., CC BY 4.0) and public-domain NTIA and NASA video. FLUX.3 Image Klein is under the FLUX Kommunity License,
which the app asks you to accept before it downloads it.
[Model licences](docs/model-licenses.md) lists each one.

Bundled libraries are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Each download has a source bundle beside it with LocalSR's source at that build's
commit and the sources of its LGPL components. The images in this README are
described in [docs/assets](docs/assets/README.md).

Contributions are accepted under the [contributor licence agreement](docs/legal/CLA.md).
