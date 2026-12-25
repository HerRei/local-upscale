# LocalSR on Intel Macs

The Intel Mac edition (`LocalSR-v…-macOS-x86_64-Labs.dmg`) is a B-tier Labs build for Macs
with an Intel processor. It runs every model on the processor (CPU) with PyTorch 2.2.2, the
last PyTorch release with Intel Mac wheels, and ONNX Runtime 1.23.2, the last with Intel Mac
wheels. The Apple silicon edition is much faster and has every feature; on an Apple silicon
Mac, use that one.

The packaged app has not yet run on an Intel Mac. Its engine and features ran from source on
GitHub's Intel Mac runner, and the packaged app only under Rosetta on Apple silicon.

## What works

All of these run on the CPU, so they are slower than on a GPU.

- **Photo upscaling** with every model in the catalog. On the CPU, Quick picks LocalSR
  Photo S and Best picks LocalSR Photo M (Best keeps to fast and medium models on a CPU).
  Heavy models such as HAT-L, DAT2 and SwinIR work but take minutes per photo.
- **Photos:** batches, 16-bit, TIFF, PNG, JPEG, HEIC, target size, FITS astro photos.
- **Camera RAW:** development, RAW denoise and Linear DNG output. The edition's rawpy 0.25.1,
  the newest with an Intel Mac wheel, bundles LibRaw 0.21.4; the other editions have LibRaw 0.22,
  so a camera that only LibRaw 0.22 reads does not open here.
- **Fixes and finishes:** faces, background removal, colourise, dust and scratches,
  remove objects, text recovery, low light, dehalo, sharpen, film grain, SDR to HDR, and the
  photo check behind Suggestions.
- **Video:** frame-by-frame upscaling and fixes, deinterlace, temporal denoise, stabilise,
  slow motion, audio cleanup. H.264, HEVC and ProRes are written through macOS
  (VideoToolbox), which uses the Mac's video hardware where it has it and software where it
  does not; LocalSR asks macOS what it can encode before it offers a format. AV1, VP9 and
  FFV1 are encoded in software.
- **Benchmark** (a CPU score) and **in-app updates** (feed key `darwin-x86_64-cpu-native`).

## Not in the Intel Mac edition

The app leaves these out or says "Not in the Intel Mac edition"; none of them is offered and
then fails.

| Feature | Why |
| --- | --- |
| The GPU (AMD Radeon, Intel graphics) | PyTorch 2.2's Metal backend is untested with LocalSR on AMD GPUs, has no bfloat16 there and was often slower than the CPU; Intel graphics have no Metal backend in PyTorch at all. |
| Neural Engine, Core ML, Live ×2 | Intel Macs have no Neural Engine; the edition ships no Core ML converter. |
| FlashVSR | Its Mac port runs on MLX, which needs Apple silicon. |
| SeedVR2, Kandinsky VSR, Kandinsky ImageSR, VOSR, Recover | They need PyTorch 2.5 or later. |
| Edit, Expand, Reflections, generative remove | The edition ships no editing runtime. |
| Unverified `.pth`, `.pt` and `.ckpt` checkpoints | PyTorch 2.2 predates the fix for CVE-2025-32434. Catalog models and your own `.safetensors` files work. |
| Hardware AV1 encoding | Intel Macs have no AV1 hardware encoder. |

## Limits

- **macOS 14 Sonoma or later.** That covers Intel Macs from 2018 on (iMac from 2019, iMac
  Pro 2017). Apple says macOS 26 Tahoe is the last macOS for Intel Macs, so the edition stays
  on that line.
- **The PyTorch line is frozen at 2.2.2**, so new features that need a newer PyTorch will not
  reach this edition.
- **Under Rosetta** on an Apple silicon Mac the Intel edition runs, but slower and with fewer
  features than the Apple silicon edition; the app says so and links the right download.
- **Tests:** `.github/workflows/intel-mac-smoke.yml` runs on GitHub's Intel Mac runner
  (`macos-15-intel`, a virtual machine without a usable GPU) by hand and on every release
  branch and tag. Its source job runs the engine, media and image tests, Quick and Best, every
  catalog architecture on the CPU, and the feature tests. Its `intel-mac-app` job builds the
  x86_64 app and DMG the way the release does and runs the app from the DMG
  (`scripts/smoke_intel_mac_app.py`). No AMD GPU test runs anywhere.
