# Downloading and installing LocalSR

The [download page](https://localsr.com/download/) has the installer for each computer. This page
lists every file of a release, for offline installs, portable copies and checking a download by hand.

## Which file do I need?

Download one file for your computer; it is all you need. The Mac version includes everything. On Windows and Linux, LocalSR checks your graphics card when it first starts and offers the faster engine for it (NVIDIA CUDA, DirectML for AMD and Intel graphics on Windows, AMD ROCm on Linux), then downloads and installs that engine itself.

| Computer | Download |
|---|---|
| Mac (M1 or newer) | `LocalSR-v0.8.3-beta-macOS-arm64.dmg` |
| Windows | `LocalSR-v0.8.3-beta-Windows-CPU-x86_64.exe` |
| Linux | `LocalSR-v0.8.3-beta-Linux-CPU-x86_64.AppImage`, or `LocalSR-v0.8.3-beta-Linux-CPU-amd64.deb` on Ubuntu and Debian |

## Offline and advanced downloads

Only for a computer without internet access, or to install the GPU edition in one go. Everyone else can skip this.

| Computer | Download |
|---|---|
| Windows, AMD or Intel graphics, or NVIDIA older than GTX 16 / RTX 20 | `LocalSR-v0.8.3-beta-Windows-DirectML-x86_64.exe` |
| Windows, NVIDIA | `LocalSR-v0.8.3-beta-Windows-CUDA-x86_64.exe` and all `LocalSR-v0.8.3-beta-Windows-CUDA-x86_64.engine.tar.gz.part-*` files in the same folder |
| Windows, AMD Radeon RX 6800 / 6900, RX 7000 or RX 9000 with ROCm (Labs) | `LocalSR-v0.8.3-beta-Windows-ROCm-x86_64.exe` and all `LocalSR-v0.8.3-beta-Windows-ROCm-x86_64.engine.tar.gz.part-*` files in the same folder |
| Windows, Intel Arc or Core Ultra (Labs) | `LocalSR-v0.8.3-beta-Windows-XPU-x86_64.exe` and all `LocalSR-v0.8.3-beta-Windows-XPU-x86_64.engine.tar.gz.part-*` files in the same folder |
| Linux, AMD | all `LocalSR-v0.8.3-beta-Linux-ROCm-x86_64.AppImage.part-*` files, joined |
| Linux, NVIDIA | all `LocalSR-v0.8.3-beta-Linux-CUDA-x86_64.AppImage.part-*` files, joined |
| Linux, NVIDIA GTX 10 series, Tesla P100, V100 or Titan V (Pascal and Volta, Labs) | `LocalSR-v0.8.3-beta-Linux-CUDA12-Legacy-x86_64.AppImage` (or all `.part-*` files, joined) |
| Linux, Intel Arc or Core Ultra (Labs) | `LocalSR-v0.8.3-beta-Linux-XPU-x86_64.AppImage` (or all `.part-*` files, joined) |
| Mac, Intel (legacy, Labs) | `LocalSR-v0.8.3-beta-macOS-x86_64-Labs.dmg` (not yet run on an Intel Mac) |

To import an engine offline, put the matching `*.engine-payload.json` manifest, its `*.engine-files.json` file list, all `.engine.tar.gz.part-*` files and their `.sig` signature files in one folder. Open **Settings › Performance**, choose **Change…** beside **Engine**, then choose **Import engine from file…** and select `*.engine-payload.json`.

## Portable version

A zip that runs from its own folder, also from a USB stick (exFAT or NTFS). LocalSR keeps its settings, queue, models and engines in the folder `LocalSR-Data` beside the app. It does not update itself: unpack the new zip and move `LocalSR-Data` into it.

| Computer | Download | Engine |
|---|---|---|
| Windows | `LocalSR-v0.8.3-beta-Windows-CPU-x86_64-portable.zip` | downloads the engine for your graphics card |
| Windows, AMD or Intel graphics, or NVIDIA older than GTX 16 / RTX 20 | `LocalSR-v0.8.3-beta-Windows-DirectML-x86_64-portable.zip` | the engine is inside |
| Windows, NVIDIA | `LocalSR-v0.8.3-beta-Windows-CUDA-x86_64-portable.zip` | downloads the CUDA engine, or imports a complete offline engine package |
| Windows, AMD Radeon RX 6800 / 6900, RX 7000 or RX 9000 with ROCm (Labs) | `LocalSR-v0.8.3-beta-Windows-ROCm-x86_64-portable.zip` | downloads the ROCm engine, or imports a complete offline engine package |
| Windows, Intel Arc or Core Ultra (Labs) | `LocalSR-v0.8.3-beta-Windows-XPU-x86_64-portable.zip` | downloads the Intel XPU engine, or imports a complete offline engine package |
| Linux | `LocalSR-v0.8.3-beta-Linux-CPU-x86_64-portable.zip` | downloads the CUDA or ROCm engine |
| Mac (M1 or newer) | `LocalSR-v0.8.3-beta-macOS-arm64-portable.zip` | the engine is inside |

### What are all the other files?

- `*.engine-payload.json`, `*.engine-update.json`, `*.engine-files.json` and `*.engine.tar.gz.part-*`: the GPU engines that the app downloads by itself.
- `*.app.tar.gz` and `*.sig`: update files and their signatures, which the app checks before it installs an update.
- `*.sha256` and `SHA256SUMS`: checksums to check a download by hand.
- `*source-and-notices.tar.gz`: the source code and licence notices for each package.

What a portable copy keeps, and where it differs from an installed one: [Portable copies](updates.md#portable-copies).

## Mac

LocalSR needs a Mac with Apple Silicon (M1 or newer) and macOS 14 or later. The app is signed and
notarized, and it updates itself. It takes about 1.2 GB, because it brings its own Python and PyTorch.

From v0.8.1-beta, Intel Macs with macOS 14 or later can use the Intel Mac edition
(`LocalSR-v<version>-macOS-x86_64-Labs.dmg`), a Labs build. It runs on the processor only, with no
Neural Engine, Apple GPU or editing models, and it does not open unverified `.pth`, `.pt` and
`.ckpt` checkpoints (catalog models and `.safetensors` files work). It is signed and notarized and
updates itself too. Its packaged app has not yet run on an Intel Mac, only under Rosetta on an
Apple Silicon Mac. On an Apple Silicon Mac, use the Apple Silicon edition: it is much faster and has
every feature.

You can also install it with [Homebrew](https://brew.sh/):

```bash
brew install --cask herrei/tap/localsr
```

## Windows

LocalSR needs Windows 10 or 11 on x86-64. The standard installer offers the GPU engine after setup,
and the DirectML and CUDA installers are for offline use. The installers are unsigned, so SmartScreen
warns first: choose **More info**, then **Run anyway**.

Setup installs LocalSR for your account (Just me, no administrator rights) or for everyone on the
computer. You can choose a folder, add a desktop shortcut and start LocalSR when setup is done.
Uninstalling keeps downloaded models and settings by default.

The CUDA edition needs an NVIDIA RTX 20 series card or newer and driver 580 or newer. Older NVIDIA
cards can use DirectML.

## Linux

LocalSR comes as an AppImage for x86-64. The CPU AppImage offers the CUDA or ROCm engine after setup,
and the CUDA and ROCm AppImages are for offline use. The CPU AppImage also runs Intel graphics through
OpenVINO once Intel's compute driver (`intel-opencl-icd`) is installed. After the first setup it offers
once to add LocalSR to your applications menu, and you can remove that entry again from the Help menu.

On Ubuntu 22.04+ and Debian 12+ you can install the CPU edition as a .deb instead:

```bash
sudo apt install ./LocalSR-v<version>-Linux-CPU-amd64.deb
```

The .deb adds its own menu entry and downloads the CUDA or ROCm engine inside the app. It tells you
about new versions, and you install the new .deb with apt the same way.

The CUDA edition needs an NVIDIA RTX 20 series card or newer and driver 580 or newer.

## Models and disk space

Models download when you choose them. Quick is 4.5 MB, most others are under 500 MB, and the editing
models are 5 to 26 GB. To keep models on another drive, change the model folder under Advanced
settings.

## Checking a download

LocalSR is only published on [GitHub Releases](https://github.com/HerRei/local-upscale/releases), on
[localsr.com](https://localsr.com/) and through the Homebrew cask, and all three use the same files.
Each file has a SHA-256 next to it, and `SHA256SUMS` lists them all. Windows and Linux release assets
built by GitHub Actions also carry Sigstore build provenance attestations. With the GitHub CLI
installed, run `gh attestation verify <file> --repo HerRei/local-upscale` to check that a file came
from this repository's release workflow. The Mac app is signed as
`Developer ID Application: Hermes Reisner (Z2TU844D84)`, and `spctl -a -vv /Applications/LocalSR.app`
shows it.

## Uninstalling

- **Mac:** move LocalSR to the Trash, then delete `~/Library/Application Support/LocalSR` and
  `~/Library/Caches/LocalSR`.
- **Windows:** uninstall LocalSR under Apps, then delete `%LOCALAPPDATA%\LocalSR`.
- **Linux:** delete the AppImage or run `sudo apt remove localsr`, then delete
  `${XDG_DATA_HOME:-~/.local/share}/LocalSR`.
- **Portable copy:** delete its folder. Its settings, models and engines are in `LocalSR-Data` inside it.
