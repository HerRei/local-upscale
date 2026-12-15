# RAW-domain denoise

LocalSR 0.8.0 offers RAW noise as a Labs step in the photo Fix list. It runs TreeNet on
ONNX Runtime's CPU provider before developing the photo. The Model Library credits both
checkpoints. The LocalSR RAW Bayer and RAW X-Trans models have their own catalog entries.

| Part | Implementation |
| --- | --- |
| Registry | `raw_denoise`, cleanup order 1, model task `rawdenoise`, engine feature `image_raw_denoise`, optional `iso` |
| Catalog | TreeNet and TreeNet X-Trans, pinned size and SHA-256, MIT, Labs |
| Worker | Sensor detection, Bayer and X-Trans inference, ordinary LibRaw develop with a note when RAW noise cannot run |
| Host | First in the plan, downloads both sensor models on Start, applies the step to camera RAW inputs |
| Preview | The patch explains that RAW denoise appears in the finished result |

## What it is

Today a RAW file is developed first and denoised afterwards. `_develop_raw` (`src/localsr/core/image_io.py`)
calls `rawpy.postprocess` (LibRaw: black level, white balance, demosaic, camera to sRGB, curve), and the
Noise fix (NAFNet SIDD or SCUNet) cleans the 8 or 16 bit sRGB picture, whose noise has been demosaiced,
colour-matrixed and tone-curved into something no longer independent per pixel.
A RAW-domain denoiser takes the sensor's own samples, where the noise is nearly independent per
photosite and its variance follows the signal, and removes it before any of that. DxO DeepPRIME, Capture
One Enhanced Denoise and Lightroom Denoise work this way.

## Where it sits

The step replaces `rawpy.postprocess` for that job; it is not an image-to-image stage. Everything after it
is unchanged, because it hands the pipeline what `_develop_raw(path, output_bps=16)` hands it today: a
`uint16` sRGB picture of the same size and orientation, which `_try_load_16bit` turns into the usual
`(3, H, W)` float tensor with the sRGB profile attached.

```
file --read_raw--> mosaic + metadata
       |  (model-specific prepare: packed Bayer, or LibRaw demosaic to linear camera RGB)
       v
   apply_in_windows(model)        seam-free windows, progress and cancel
       |  (model-specific finish: gain match, back to linear camera RGB)
       v
   develop_linear(white=...)      camera white balance, camera to sRGB, brightness, BT.709 curve
       v
   uint16 sRGB  --> the existing pipeline (Low light, JPEG, Noise, Blur, Colour, upscale, Faces ...)
```

The host leaves RAW noise out for non-RAW photos. It runs ahead of Low light, Noise and the
other fixes. The registry places it first in `cleanup`. `ImageJobRunner.run` starts the progress
row and passes a `RawDenoiseRequest` with the model, optional ISO, and progress and stop callbacks
to `ImageManager.load`. The engine handles its ONNX graph during decode, outside the checkpoint
cache. If the layout or colour matrix is unsupported, the photo exceeds the pixel cap, or the
network cannot run, LibRaw develops the photo and the result includes a note.

With either Quick or Best, the row selects TreeNet (`rawdenoise_treenet`). Its download plan
also includes TreeNet X-Trans (`rawdenoise_treenet_xtrans`) so the worker has both when it reads
the sensor layout. The worker uses the latter for X-Trans photos. ISO comes from the optional
stage parameter, the file's EXIF, or a default of 3200.

## Reading the file (done)

`read_raw(path) -> RawData` (LibRaw through rawpy, imported inside the function like `_develop_raw`):

| Field | Source | Notes |
| --- | --- | --- |
| `mosaic` | `raw_image_visible`, copied, `uint16` | the visible area; margins are already cut |
| `colours` | `raw_colors_visible` | LibRaw colour index (0 R, 1 G, 2 B, 3 second G) of every photosite, for any CFA |
| `meta.black` | `black_level_per_channel`, indexed by colour | per colour, not per position; X-Trans files report one value for all |
| `meta.white` | `white_level` | LibRaw's, not the per-channel `camera_white_level_per_channel` (see "Highlights") |
| `meta.camera_wb` | `camera_whitebalance`, green normalised to 1 | falls back to `daylight_whitebalance` if a multiplier is 0 |
| `meta.xyz_to_camera` | `rgb_xyz_matrix[:3]` | Adobe-style, D65. **Zero for a DNG of a camera LibRaw has no table for**, then `None` |
| `meta.camera_to_srgb` | built from `xyz_to_camera` the way LibRaw does, or taken from `color_matrix` when `xyz_to_camera` is `None` | always present; a file with neither raises `ValueError` and takes today's path |
| `meta.flip` | `sizes.flip` | rotation is applied last, in `develop_linear` |
| `meta.pattern`, `meta.cfa`, `meta.bayer_offset` | `raw_pattern` | `bayer` (2x2), `xtrans` (6x6) or `other`; the offset says how many rows and columns to drop so a Bayer mosaic starts `R G / G B` (all four layouts are tested) |

`require_pixel_budget` runs before anything is allocated, as in `_develop_raw`.

`normalise_mosaic` gives `(raw - black[colour]) / (white - black[colour])` as `float32`, **not clipped**: noise below
black stays negative so a dark patch keeps its mean, which a denoiser trained on unclipped data needs
(RawForge's loader clips after its matrix instead; the models decide). `packed_bayer` gives the four planes
R, G1, G2, B at half size; `unpack_bayer` is its inverse.

## Colour: black level, white balance, matrix, X-Trans

* **Black and white level**: per photosite as above. Wrong levels are the commonest silent failure of a
  RAW pipeline (a lifted or crushed shadow), so the tests build a DNG with a known black level and check
  that black lands on 0 and white on 1.
* **White balance**: not applied before the network. Both candidate models were trained on unbalanced
  camera data (RawNIND's Bayer UtNet2 takes packed camera RGB with `wb_norm: none`; RawForge's TreeNet takes
  camera data mapped to Rec.2020 without balance), so the network sees the sensor's own noise statistics,
  where each channel has its own gain. White balance is applied in `develop_linear`, after the network, with
  the multiplier set so that the smallest is 1 (LibRaw's clip mode): a channel the sensor clipped stays clipped.
* **Camera matrix**: the Bayer UtNet2 works in camera RGB and needs no matrix, which is why it copes with
  cameras that have none. TreeNet needs `xyz_to_camera` to reach linear Rec.2020 and back; with `None` it
  is not used for that file. `develop_linear` needs only `camera_to_srgb`.
* **X-Trans (6×6)** uses LibRaw's camera RGB demosaic, then runs TreeNet X-Trans in fixed
  256 px windows. Its ONNX interface has a `cond` input, which receives zero for every window. The worker verifies the X-Trans graph next to the
  Bayer graph in the model folder. LibRaw reports the CFA from the sensor data, including in
  containers that can hold more than one CFA layout.

### The develop path reproduces rawpy

`develop_linear` is an independent implementation of the part of `postprocess` that follows demosaicing
(white balance with clipping, camera to sRGB, the 1 % brightness rule, the toe-and-power curve). Measured against
`rawpy.postprocess(use_camera_wb=True, output_color=sRGB)` on the same demosaic, on nine real files from nine
cameras (CR2, CR3, DNG, NEF, ARW, RW2, two X-Trans RAF): **maximum difference 1 of 255 levels, mean
difference 0.00, in every file**. A synthetic DNG in the test suite (28 tests, none needs a camera file) holds
the same bound at 8 bits and 257 of 65535 at 16 bits. `linear_camera_rgb` runs LibRaw's own demosaic on
the balanced mosaic (as `postprocess` does) and divides the balance out again, so a no-op model gives the
same picture as today's path, and the demosaic is the same one the baseline uses in every comparison.

## Brightness: one white for all versions

LibRaw sets the white point so that 1 % of the pixels clip in the brightest channel, from the histogram of
the picture it has just developed. A denoised picture could have a different histogram from its noisy
original and be developed differently. Measured on the synthetic set the difference is small: the white point of
the clean file is 62088 (16-bit scale) and of the same file with noise 61904, 61584 and 61864, at most 0.8 %.
`auto_white_point` returns the level and `develop_linear(white=...)` takes it, so the preview, the compare
view and the evaluation use one white for noisy and denoised versions and differ only in the noise. The shipped
job develops with its own automatic white, as today.

## Memory and windows

`apply_in_windows(image, apply_window, window, halo, progress, should_stop)` runs a fixed-size model
over a picture: windows of `window` px whose outer `halo` px are context and are dropped, so the centres
tile the picture and nothing is blended (no accumulator, no weight map). It reflects at the borders, asks
`should_stop` before every window (the existing cancel path) and reports `(done, total)`. Tests prove it equals one
pass over the whole picture for a filter whose reach is within the halo, shows seams when the halo is too
small, and hands the model only the window size it accepts.

Three interleaved rounds on the same 16 GiB Apple M1 Pro Mac using the
local CPU and ONNX Runtime 1.32.0. RC1 uses LibRaw in commit `fcc16274476905fe60fee9f9f7f267f6a8200792`.
The same `ImageManager.load(bit_depth=16)` entry point times all variants from decode through
tensor creation in fresh processes. Peak RSS is the whole process. Window speed is measured
between the first and last completed windows. The Nikon is the original 24.2 MP sample. The
Fujifilm X-T10 is timed separately for X-Trans since it has a different sensor layout.

| Photo | Path | Seconds, runs 1–3 | Median seconds | Peak RSS MiB, runs 1–3 | Median peak RSS MiB | Median seconds per window |
| --- | --- | --- | --- | --- | --- | --- |
| Nikon D5600 | RC1 LibRaw | 1.81 / 1.81 / 1.88 | 1.81 | 889 / 890 / 890 | 890 | — |
| Nikon D5600 | Light | 41.38 / 34.43 / 43.17 | 41.38 | 1225 / 1234 / 1134 | 1225 | 0.055 |
| Nikon D5600 | TreeNet Bayer | 101.55 / 83.57 / 109.41 | 101.55 | 1212 / 1243 / 1240 | 1240 | 0.145 |
| Nikon D5600 | Heavy | 546.24 / 237.32 / 189.92 | 237.32 | 1300 / 1298 / 1310 | 1300 | 0.346 |
| Fujifilm X-T10 | TreeNet X-Trans | 66.55 / 90.76 / 80.76 | 80.76 | 1067 / 904 / 901 | 904 | 0.150 |

The measured CPU defaults are 0.145 s/window for Bayer and 0.150 s/window for X-Trans.
Other jobs shared the Mac during some runs. The medians are inputs to the live progress estimate.

What is held at once (bytes per photosite): the mosaic `uint16` (2) and its normalised `float32` copy (4) while the input is built; then the
input (6, float16) and the output (6, float16); the camera-RGB conversion is done in place, in bands of 512 rows; the developed `uint16` picture (6,
or 3 for 8 bits) is made band by band. Float16 holds the values in [0, 1] to about 0.05 %, which is below one level of an 8-bit picture and
below the network's own float16 output; a 16-bit result has no more precision than that.

Windows are 256 px with a 32 px halo discarded, so 192 px centres tile the picture; the first estimate for the time left before windows are timed is
`raw_denoise.SECONDS_PER_WINDOW`. Equivalence with the evaluation's blended 25 % overlap tiles is in "Parity" below.

RAW noise runs on the ONNX Runtime CPU provider. Photos above 60 MP take the LibRaw
path and include a size note. The original 61 MP Sony A7R IV sample exercised that fallback.

### Parity with the evaluation harness

The numbers in "Measurements" came from a harness with OpenCV's Malvar filters and RawForge-style blended 25 % overlap tiles. The shipped
path (numpy filters, 256 px windows with a 32 px discarded halo) was compared with it on one 512 px window of the D5600 file with the Light model
(ddp CPU, `tools/parity.py` in the lane notes): the networks' input differs by at most 2.4e-4 in the interior (float16 rounding; mean 1.5e-5), and the
border by up to 0.41, where OpenCV's default mirror puts a photosite of the wrong colour next to the edge and numpy's reflection keeps every
colour right. The denoised output differs by a mean of 8.7e-4 (maximum 0.10 at isolated pixels) in the interior: **54.3 dB** against the blended
tiles. So the evaluation's pictures and the step's pictures are the same to well below a visible difference.

## Preview

**Decision: the preview patch shows RAW denoise only after Start**, and says so (`RAW_DENOISE_NOTE` in
`worker/patch_preview.py`: "RAW denoise happens as the photo is opened, so it shows only after Start."). The
patch machinery runs each step on the already decoded picture; this step is the decode.

A crop path is cheap enough to build later, and what it would take is known: the preview decode uses LibRaw's
half-size development, which cannot show denoising, so the patch would read the mosaic once per photo
(`read_raw`, cached), cut the crop at even offsets plus one window of context, run the network on that (a 512 px
patch is nine 256 px windows: under a second for Light on the Linux box's CPU, a few seconds on a Mac's), and develop it
with `white` from a whole-picture estimate (`auto_white_point` of the half-size linear picture, one cheap LibRaw
call, cached with the mosaic) so the patch has the tone the job will have. The costs are the cached mosaic (2 bytes per
photosite) and a second decode path in the patch worker; the benefit is that the Compare and patch views could
show the step. It is left out for now because the window work (rows, preview, compare) is being redone elsewhere.

## Model contracts

Both are written from the published descriptions of the models' inputs, not from their source.

| | RawNIND UtNet2, Bayer | RawNIND UtNet2, linear | RawForge TreeNet |
| --- | --- | --- | --- |
| Input | 4 planes R, G1, G2, B, camera RGB, no balance | 3 channel linear Rec.2020 | 3 channel linear Rec.2020, no balance, Malvar-He-Cutler demosaic of the matrix-mapped mosaic, clipped to [0, 1] |
| Output | 3 channel camera RGB at twice the resolution (PixelShuffle), at an arbitrary gain: scale so its mean equals the input's | same size, arbitrary gain | same size, same space |
| Window | multiple of 16; the ONNX export is static 512 | same | 256 with 25 % overlap in RawForge; the ONNX graphs accept any size except the X-Trans one (static 256) |
| Conditioning | none | none | `ISO / 6400` (capped at 65535), float16 |
| Precision | its activations overflow in FP16 on the Apple GPU and Neural Engine, so CPU FP32 | fine in FP16 | float16 inputs and outputs |
| File size or cost | 55 GMAC/MP (paper, Table II) | 220 GMAC/MP | Bayer 10.1 MB, X-Trans 10.0 MB |
| Licence | CC-BY-4.0 + GPL-3.0, stated in a README line and a comment; asked about in the drafts | same | MIT, stated by the author in an issue comment |

Bayer's `ShadowWeightedL1.onnx` has the same graph contract as the comparison Light model.
Both take FP16 `input` with shape `[batch, 3, height, width]` and FP16 `cond` with shape
`[batch, 1]`. Both return FP16 `output` with shape `[batch, channels, height, width]`, where
the output has three channels at runtime. The Bayer input preparation and conditioning are
the same for both graphs.

The TreeNet runner is `core/raw_denoise.py`: `bayer_input` (matrix, demosaic, clip, float16), a `_Network` around the
ONNX session (float16 windows in and out, `cond` fed only to graphs that have it), `apply_in_windows` (256 px windows,
32 px halo discarded: 192 px centres), `camera_from_output` and `develop_linear`. UtNet2 would be a second
runner with the same shape (`prepare`, a window function, `finish`); it is not built, because its licence is not
confirmed and it should not be written against a guess.

**ISO** for TreeNet comes from the step's `iso` parameter, else from EXIF (`_exif_iso`, ISOSpeedRatings in the Exif block),
else 3200. The Pillow in this tree reads it from the DNG, NEF and CR2 test files and fails on the CR3, RAF, RW2 and ARW
ones (`UnidentifiedImageError`). Those photos get the middle value. Estimating ISO from
noise would require a separate noise fit.

## Highlights

A sensor site at the white level is clipped: its true value is unknown. The network sees a flat region at 1 and
leaves it near 1. After white balance a clipped red or blue (multiplier above 1) would pass 1 and turns
the highlight magenta or cyan, which is why `develop_linear` clips every camera channel at the balanced sensor
white before the matrix, as LibRaw does.

## Measurements

### Synthetic noise with a clean reference

The original Nikon D750 ISO 100 source provides the 2048 × 1536 clean crop.
The three synthetic variants use the same seed and Poisson-Gaussian noise parameters as the
previous evaluation. Metrics are RGB PSNR in dB and luma SSIM against the clean crop. The SCUNet
and NAFNet SIDD results use the archived outputs. The rerun clean develop and each noisy
develop differ from the archived sRGB pixels by at most 0.00002 levels on average per channel.

| Noise | Noisy | SCUNet | NAFNet SIDD | TreeNet Bayer | Light | Heavy |
| --- | --- | --- | --- | --- | --- | --- |
| n1 | 30.60 / 0.7883 | 39.91 / 0.9614 | 38.46 / 0.9748 | 40.74 / 0.9841 | 40.19 / 0.9829 | 40.81 / 0.9839 |
| n2 | 24.47 / 0.4902 | 37.76 / 0.9623 | refused | 38.17 / 0.9693 | 37.73 / 0.9663 | 38.26 / 0.9693 |
| n3 | 22.22 / 0.3713 | 36.64 / 0.9515 | refused | 37.04 / 0.9682 | 36.69 / 0.9638 | 37.11 / 0.9660 |

Darkest and brightest quarters, PSNR in dB.

| Noise | SCUNet | NAFNet SIDD | TreeNet Bayer | Light | Heavy |
| --- | --- | --- | --- | --- | --- |
| n1 | 41.03 / 37.60 | 39.80 / 36.89 | 45.01 / 38.03 | 44.63 / 37.48 | 45.21 / 38.12 |
| n2 | 39.92 / 35.42 | refused | 41.15 / 35.97 | 40.28 / 35.48 | 41.16 / 36.04 |
| n3 | 38.96 / 34.33 | refused | 40.74 / 34.70 | 40.07 / 34.26 | 40.74 / 34.73 |

### Real high-ISO photos

Each cell reports 128 × 128 flat patch luma standard deviation, band-pass energy of
the detail crop, and mean luma in the darkest fifth of 8 × 8 blocks. The first four rows use
the exact crop coordinates from the branch's evaluation. For the remaining five real sources,
detail and flat patches are selected from the noisy LibRaw image using band-pass energy and
mid-tone block-mean variance. SCUNet and NAFNet SIDD use the archived comparisons where available.
The real scenes have no matching clean exposure. PSNR and SSIM below use the noisy develop as
the reference and quantify the change to that image.

| Photo | ISO | Noisy | SCUNet | NAFNet SIDD | TreeNet Bayer | Light | Heavy | TreeNet X-Trans |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Canon EOS R50 | 32000 | 17.00 / 47.9 / 21.3 | 2.86 / 24.4 / 12.6 | — | 2.80 / 33.3 / 16.9 | 2.96 / 32.5 / 15.8 | 2.79 / 33.8 / 17.8 | — |
| Nikon D5600 | 12800 | 15.35 / 71.2 / 19.3 | 3.11 / 49.6 / 4.7 | — | 3.10 / 58.6 / 14.4 | 3.07 / 57.7 / 14.0 | 3.17 / 57.3 / 15.3 | — |
| Sony FX3 | 20000 | 12.13 / 14.9 / 27.9 | 1.62 / 2.6 / 26.1 | — | 1.77 / 2.9 / 24.8 | 1.60 / 2.4 / 24.4 | 1.74 / 2.7 / 24.2 | — |
| Fujifilm X-T10 | 4000 | 3.94 / 52.2 / 13.5 | 0.43 / 47.5 / 12.3 | 0.53 / 43.2 / 15.6 | — | — | — | 0.55 / 51.4 / 13.9 |
| Sony RX1R | 6400 | 15.68 / 29.5 / 102.8 | — | — | 0.87 / 17.6 / 105.0 | 0.93 / 16.5 / 105.0 | 0.79 / 17.0 / 104.9 | — |
| Panasonic S5 | 6400 | 4.94 / 6.4 / 39.2 | — | — | 0.61 / 4.3 / 37.2 | 0.62 / 4.1 / 37.2 | 0.60 / 4.2 / 37.1 | — |
| Canon EOS Kiss X9 | 6400 | 8.33 / 10.1 / 38.4 | — | — | 1.27 / 1.3 / 33.9 | 1.28 / 1.3 / 33.8 | 1.29 / 1.3 / 33.8 | — |
| Canon EOS 7D II | 4000 | 11.34 / 18.5 / 109.1 | — | — | 0.78 / 9.1 / 110.9 | 0.85 / 9.0 / 110.6 | 0.84 / 9.3 / 110.2 | — |
| Fujifilm X70 | 6400 | 13.07 / 22.9 / 59.5 | — | — | — | — | — | 1.45 / 12.6 / 63.7 |

RGB PSNR in dB and luma SSIM against the noisy detail crop.

| Photo | TreeNet Bayer | Light | Heavy | TreeNet X-Trans |
| --- | --- | --- | --- | --- |
| Canon EOS R50 | 19.60 / 0.5256 | 19.62 / 0.5298 | 19.78 / 0.5398 | — |
| Nikon D5600 | 19.84 / 0.5295 | 19.71 / 0.5152 | 19.87 / 0.5304 | — |
| Sony FX3 | 21.03 / 0.3423 | 20.99 / 0.3319 | 21.01 / 0.3397 | — |
| Fujifilm X-T10 | — | — | — | 30.61 / 0.8842 |
| Sony RX1R | 22.28 / 0.6138 | 22.26 / 0.6066 | 22.30 / 0.6149 | — |
| Panasonic S5 | 27.67 / 0.7749 | 27.71 / 0.7726 | 27.54 / 0.7749 | — |
| Canon EOS Kiss X9 | 21.80 / 0.4230 | 21.69 / 0.4268 | 21.76 / 0.4240 | — |
| Canon EOS 7D II | 22.48 / 0.5125 | 22.51 / 0.5247 | 22.48 / 0.5197 | — |
| Fujifilm X70 | — | — | — | 20.57 / 0.4752 |

## Licences

| Sensor | RawForge release asset | Bytes | SHA-256 |
| --- | --- | ---: | --- |
| Bayer | `ShadowWeightedL1.onnx` | 10,073,980 | `76a07047a33dba3fa27330cec483b43bb57ecb1c1f10db8d979355ce110e34c9` |
| X-Trans | `xtrans_fixed_exposure_no_conditioning_400.onnx` | 9,996,092 | `51c47cfcda0170ebb8d83ee76b92748016cb81a85ab811ab92af1cd0e1a20f55` |

Ryan Mueller (rymuelle, the repository owner) confirmed on 2026-11-08 that the MIT licence covers exactly
these two files, answering the RedLnx developer's question in
[RawForge issue #15](https://github.com/rymuelle/RawForge/issues/15#issuecomment-6728062172)
([archived copy](https://web.archive.org/web/20261213165254/https://api.github.com/repos/rymuelle/RawForge/issues/comments/6728062172)):
“Yes, they are covered by the MIT license. Please make use of them!”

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

## Train our own (fallback)

A possible future model with its own training and dataset evaluation.

**Network.** A UtNet-class U-Net written by us (four poolings, LeakyReLU 0.2, channel width halved as in the
paper's RGB variant, a PixelShuffle head for Bayer), at 14 to 55 GMAC/MP depending on width (the paper's Table II:
55 for its Bayer U-Net). Our own code, so the GPL source is not read while writing it; the paper
(arXiv 2501.08924) describes the structure. Output is camera RGB at twice the packed resolution, as RawNIND's
Bayer model, so no colour matrix is needed inside the network.

**Data, two routes.**
1. *RawNIND* (Dataverse DOI 10.14428/DVN/DEQCIM): CC BY-SA 4.0, 2,845 files, about 120 GB (ARW, CR2, NEF,
   TIFF; Bayer and X-Trans), 310 scenes, 562 clean and 2,279 noisy images, Sony-heavy (825 ARW). The Bayer
   subset needs pairs aligned and gain-matched: the author's alignment and mask tooling is GPL, so we write our own
   (phase correlation for the shift, least-squares gain per channel, a mask for clipped or moving areas).
   Prepared as non-overlapping 512 x 512 Bayer patches stored as `uint16` with zstd, using about a third of
   each image: roughly 25 to 40 GB, which fits a Kaggle private dataset (about 100 GB total, community-reported,
   to confirm in the account). The **share-alike question** is not ours to settle: whether weights trained on
   CC BY-SA images must be CC BY-SA. Creative Commons lists BY-SA 4.0 as one-way compatible with GPLv3
   ([FAQ](https://creativecommons.org/faq/#artificial-intelligence-and-cc-licenses); the compatibility is with GPLv3, not
   AGPLv3 directly), which would suit a GPL-licensed model; it needs a decision together with LocalSR's own licence decision.
2. *CC0 route*: raw.pixls.us has 1,874 per-sample CC0 files of which this evaluation used 11. Clean (ISO 200
   or lower) files plus a noise model fitted per camera and ISO from real noisy CC0 samples (the evaluation's
   `noisefit` gives var = a x + b per file; fits for three cameras are in the report). No data licence question at all; the risk is
   quality, because synthetic noise is what RawNIND's author calls "useless in real life" when it is too
   simple. Worth one pilot: 2 to 4 GPU-hours on a small net, judged on the real high-ISO CC0 files used here.

**Budget.** Cost per iteration of a 16 x 128 x 128 packed-Bayer batch, forward plus backward, is about 0.2
TMAC for the 55 GMAC/MP width. On a Kaggle T4 (the free tier is community-reported at about 30 GPU hours a week
across P100 or two T4s, 12 hour sessions) that is a few iterations per second in practice once data loading is
counted, so **400,000 iterations are about 15 to 30 hours**, a half-width net about 8 to 15 hours. Total with a
hyper-parameter pass and a fine-tune on real pairs: **20 to 50 GPU-hours, one to two Kaggle weeks**, with Colab
for the overflow. The 9060 on ddp is faster per hour than a T4 but has had MES hangs under heavy load, so it is
for short experiments and checks, not for the long run. Data preparation is CPU work on the Mac or ddp: 120 GB
download, a day of wall time, 40 GB of disk during it.

**Checks.** The same protocol as this document: real high-ISO files from raw.pixls.us, 100 % crops, flat-patch
noise, detail, colour, and the synthetic benchmark. A model that does not beat "LibRaw then NAFNet or SCUNet" on
those numbers is not shipped.

## Desktop

RAW noise is a Labs row in Clean up for camera RAW photos. It has the same tick control as
other steps. The speed row reports windows while processing, and the ordinary model
download summary includes both weights. The finished result shows the denoised photo.
Dedicated controls are covered by the separate RAW denoise UI spec.
