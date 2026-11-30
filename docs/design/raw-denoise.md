# RAW-domain denoise

Design for LocalSR 0.7.0 or later, on `w/070-rawdenoise` (from `rc/0.7.0` at `0f316f46`). Nothing in
this document is switched on: there is no step, no catalog entry and no window change until a model's
licence is confirmed in writing (see "Licences"). What exists now is the model-independent half in
`src/localsr/core/raw_develop.py`, with tests in `tests/test_raw_develop.py`. Paths are relative to the
repository root. The measurements were made on 2026-11-30: first on an M1 Pro with 16 GB (full pictures), then
reproduced on window crops and the synthetic set on the Linux box ddp (CPU only) after the Mac ran out of memory and
its scratch files were lost. No absolute times are written here (shared, throttled machines); picture quality and sizes are not affected by that.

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
   uint16 sRGB  --> the existing pipeline (Low light, Blur, JPEG, Noise, Colour, upscale, Faces ...)
```

Hook: `_develop_raw` gets one more branch, taken only when the job carries a RAW denoise setting and the
file is a camera RAW the step supports. Anything else (a JPEG, an X-Trans file with no cleared X-Trans
model, a file with no colour matrix, a picture over the size cap, a missing model) takes today's path,
with a note in `ImageManager.notes` that says why. The same branch serves the preview decode
(`preview_dimension`) with a crop instead of the whole mosaic (see "Preview").

Order against the other steps (registry phases in `docs/architecture/steps.md`): it comes first, because
it is the decode. It is meant to replace the Noise fix on a RAW file, not to be followed by it; the window
should leave Noise unticked by default when RAW denoise is on and say so. Low light (`cleanup`) must come
after it: brightening a noisy dark photo first amplifies the noise the denoiser would have removed at the
right level. Blur, JPEG artifacts, Colour and the upscale follow as they do for any photo.

Registry. When a model is cleared: a `StepDefinition` `raw_denoise` with `needs_model=True` and a new
`model_task` `rawdenoise`, `media=("image",)`, a `required_feature` the engine lists only when the model's
runtime is present, and a phase that sorts before `cleanup` (a new phase `decode` is the clean way; the
registry sorts by phase order). The stage carries no pixels: the worker reads the setting before it opens
the file, so `ImageJobRunner` takes it out of `stages[]` and passes it to `ImageManager.load`. The host
plans it only for RAW sources (`is_raw_input` in `desktop/src-tauri`, as `repair` and
`remove_background` plan only for their media). Model parameters (ISO for TreeNet, strength) are
`StepParameter`s, validated by the three validators from `steps.json` with no per-step code.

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
* **X-Trans (6x6)**: three options, to be decided when a model is cleared and with the model on the table.
  (1) `linear_camera_rgb`: LibRaw demosaics, a model for demosaiced RGB denoises it (RawNIND's linear
  Rec.2020 UtNet2, RawForge's X-Trans TreeNet). Implemented and used for the X-Trans evaluation. (2) Re-mosaic
  the LibRaw result to RGGB of the same size and use the Bayer model. Reported by third parties in a
  neighbouring project to score within 0.002 MS-SSIM of (1) on ten X-T1 scenes with a correct matrix; the RawNIND
  author expects it to be worse in principle because it correlates the noise. Not implemented. (3) Nothing:
  an X-Trans file takes today's path. (1) is the default plan.
* **Output colour space and depth**: linear camera RGB goes to sRGB (D65) with the BT.709 curve
  (`gamma (2.222, 4.5)`) and LibRaw's automatic brightness, at 16 bits, which is what `_develop_raw` produces
  now. `develop_linear` takes the matrix from the metadata, so the colour-management wave can ask for a wider
  gamut by passing another matrix without touching the rest.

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

Memory for a picture of N megapixels, float32 (24 MP):

| Buffer | Size | At 24 MP |
| --- | --- | --- |
| mosaic `uint16` | 2 N MB | 48 MB |
| normalised mosaic `float32` | 4 N MB | 96 MB |
| demosaiced input, 3 channels `float32` | 12 N MB | 288 MB |
| model output, 3 channels `float32` | 12 N MB | 288 MB |
| developed `uint16` | 6 N MB | 144 MB |

Peak about 30 N MB beyond the model: 0.7 GB at 24 MP, 1.8 GB at 60 MP. The normalised mosaic and the input can
be freed once the output exists, and `develop_linear` works in bands of 512 rows. Proposal: the step runs up to
60 MP; above that it takes today's path with a note (`MAX_INPUT_PIXELS` is 178 MP and a 100 MP medium-format
file would need 3 GB). A fixed 256 or 512 px window keeps the model's own activation memory
independent of the picture.

## Preview

The preview decode (`preview_dimension`) uses LibRaw's half-size development, which cannot show denoising. For
the patch preview and the compare view the step needs the same crop run on full resolution: cut the mosaic at
even offsets (`read_raw` once, slice the crop plus one halo), run the model on it, develop with `white` from a
whole-picture estimate (`auto_white_point` of the half-size linear picture, which is cheap), and for a model
that needs a gain match (UtNet2) use a gain estimated once per file on a handful of fixed windows. Until
that is built, a RAW file with RAW denoise on shows today's preview with the step marked "applies on Start".

## Model contracts

Both are written from the published descriptions of the models' inputs, not from their source.

| | RawNIND UtNet2, Bayer | RawNIND UtNet2, linear | RawForge TreeNet |
| --- | --- | --- | --- |
| Input | 4 planes R, G1, G2, B, camera RGB, no balance | 3 channel linear Rec.2020 | 3 channel linear Rec.2020, no balance, Malvar-He-Cutler demosaic of the matrix-mapped mosaic, clipped to [0, 1] |
| Output | 3 channel camera RGB at twice the resolution (PixelShuffle), at an arbitrary gain: scale so its mean equals the input's | same size, arbitrary gain | same size, same space |
| Window | multiple of 16; the ONNX export is static 512 | same | 256 with 25 % overlap in RawForge; the ONNX graphs accept any size except the X-Trans one (static 256) |
| Conditioning | none | none | `ISO / 6400` (capped at 65535), float16 |
| Precision | its activations overflow in FP16 on the Apple GPU and Neural Engine, so CPU FP32 | fine in FP16 | float16 inputs and outputs |
| Cost | 55 GMAC/MP (paper, Table II) | 220 GMAC/MP | Light 1.5 MB, Heavy 21.9 MB |
| Licence | CC-BY-4.0 + GPL-3.0, stated in a README line and a comment; asked about in the drafts | same | MIT, stated by the author in an issue comment |

A model's wrapper would implement `prepare(data) -> array`, `window`, `halo`, `run(window) -> window` and
`finish(output, data) -> linear camera RGB`; `read_raw`, `apply_in_windows` and `develop_linear` do the rest.
That interface is not coded: with no model cleared there is nothing to run it against, and a protocol
written without one is a guess.

**ISO** for TreeNet comes from EXIF. The Pillow in this tree reads it from the DNG, NEF and CR2 test files and
fails on the CR3, RAF, RW2 and ARW ones (`UnidentifiedImageError`), so the engine would have to read it another way
(exiftool is not shipped) or estimate it from the file's noise (a noise against signal fit of the mosaic,
as `noisefit` does in the evaluation) or use a fixed middle value. Measured sensitivity is in the next section.

## Highlights

A sensor site at the white level is clipped: its true value is unknown. The network sees a flat region at 1 and
leaves it near 1. After white balance a clipped red or blue (multiplier above 1) would pass 1 and turns
the highlight magenta or cyan, which is why `develop_linear` clips every camera channel at the balanced sensor
white before the matrix, as LibRaw does.

## Measurements

Test material, all CC0 per sample from raw.pixls.us (sources and SHA-256 in the lane notes, `Notes/070-work/rawdenoise/sources.md`): nine
noisy files from nine cameras (Canon EOS R50 ISO 32000, Sony FX3 ISO 20000, Nikon D5600 ISO 12800, Sony RX1R, Panasonic
S5, Canon Kiss X9 ISO 6400, Canon 7D II ISO 4000, and Fujifilm X-T10 and X70, X-Trans), and two ISO 100 files (Nikon D750,
Canon R50) as clean sources. "Current path" is LocalSR's own `localsr process --scale 1` on the RAW file (LibRaw
develop, then SCUNet or NAFNet SIDD). "TreeNet" is RawForge's ONNX Light and Heavy on CPU, with the input built from
the published description (own Malvar-He-Cutler demosaic, own Rec.2020 mapping, `ISO / 6400` conditioning, 256 px windows with
25 % overlap), developed by `develop_linear` with the same white point as the baseline.

**Synthetic noise with a known answer.** A 2048 x 1536 crop of the clean D750 file, 12-bit, gets Gaussian-approximated
Poisson-Gaussian noise (variance a x + b on the normalised mosaic). The levels are fitted from the real files
(`noisefit`: D5600 ISO 12800 a = 0.0038, b = 8e-5; R50 ISO 32000 a = 0.0083, b = 1.3e-4; FX3 ISO 20000 a = 0.0010).
PSNR (dB, RGB, 8-bit sRGB) / SSIM (luma) against the clean file developed with the same white:

| Noise | Noisy | SCUNet | NAFNet SIDD | TreeNet Light | TreeNet Heavy |
| --- | --- | --- | --- | --- | --- |
| n1 (a 0.0010) | 30.60 / 0.788 | 39.91 / 0.961 | 38.46 / 0.975 | 40.19 / 0.983 | **40.81 / 0.984** |
| n2 (a 0.0038) | 24.47 / 0.490 | 37.76 / 0.962 | refused | 37.73 / 0.966 | **38.26 / 0.969** |
| n3 (a 0.0083) | 22.22 / 0.371 | 36.64 / 0.952 | refused | 36.69 / 0.964 | **37.11 / 0.966** |

PSNR on the 25 % darkest and the 25 % brightest pixels of the clean picture (dark / bright):

| Noise | SCUNet | NAFNet | TreeNet Light | TreeNet Heavy |
| --- | --- | --- | --- | --- |
| n1 | 41.03 / 37.60 | 39.80 / 36.89 | 44.63 / 37.48 | **45.21 / 38.12** |
| n2 | 39.92 / 35.42 | refused | 40.28 / 35.48 | **41.16 / 36.04** |
| n3 | 38.96 / 34.33 | refused | **40.07** / 34.26 | **40.74 / 34.73** |

"Refused" is LocalSR's own check: NAFNet SIDD at width 64 returned "NAFNet produced unstable values in this image region
even with more context", and no output is written. It did the same on 1024 px crops of the real Nikon (ISO 12800) and R50
(ISO 32000) pictures, on the Sony FX3 (ISO 20000) windows, and on the same synthetic levels again on the Linux box (CPU, fp32); it ran at n1
and on the X-T10 (ISO 4000) only. SCUNet never refused.

**Real high-ISO files** (full pictures, flat patch 128 x 128 chosen by a rule that does not look at any denoiser;
standard deviation of luma in 8-bit levels; the base picture's noise is what it is):

| File | ISO | No denoise | SCUNet | TreeNet Light | X-Trans TreeNet |
| --- | --- | --- | --- | --- | --- |
| Canon EOS R50 | 32000 | 17.0 | 3.11 | 2.96 | |
| Sony FX3 | 20000 | 12.1 | 1.54 | 1.63 | |
| Nikon D5600 | 12800 | 15.4 | 3.11 | 3.03 | |
| Sony RX1R | 6400 | 13.4 | not run | 1.09 | |
| Canon Kiss X9 | 6400 | 8.1 | not run | 0.65 | |
| Canon 7D II | 4000 | 11.5 | not run | 1.00 | |
| Panasonic S5 | 6400 | 5.0 | not run | 0.49 | |
| Fujifilm X70 | 6400 | 11.3 | not run | | 3.25 |
| Fujifilm X-T10 | 4000 | 3.9 | not run | | 0.54 |

SCUNet was run on three full pictures only (the shared GPU was busy for hours and the disk filled up). Noise
level in the flat patch is the same for both denoisers (within 0.15 levels on all three files).

**Reproduction on 512 px windows (Linux box, CPU, after the Mac's files were lost).** The same files, a rule-chosen detail window and flat patch per
file, all variants from one white point: flat-patch noise (luma std, 8-bit levels), band-pass detail energy of the detail window (DoG, 1 to 2 px; the
noise floors are about equal because the flat noise is, so higher means more fine structure kept), and the mean luma of the darkest 20 % of 8x8 blocks.
The undenoised flat numbers (17.00, 15.35, 12.13, 3.94) and all synthetic numbers above came out identical to the first run.

| File (ISO) | Measure | No denoise | SCUNet | NAFNet | TreeNet Light | TreeNet Heavy | TreeNet X-Trans |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R50 (32000) | flat std | 17.00 | 2.86 | refused | 2.96 | 2.79 | |
| | detail DoG | 47.9 | 24.4 | | 32.5 | 33.8 | |
| | darkest 20 % | 21.3 | 12.6 | | 15.8 | 17.8 | |
| Nikon D5600 (12800) | flat std | 15.35 | 3.11 | refused | 3.07 | 3.17 | |
| | detail DoG | 71.2 | 49.6 | | 57.7 | 57.3 | |
| | darkest 20 % | 19.3 | 4.7 | | 14.0 | 15.3 | |
| Sony FX3 (20000) | flat std | 12.13 | 1.62 | refused | 1.60 | 1.74 | |
| | detail DoG | 14.9 | 2.6 | | 2.4 | 2.7 | |
| | darkest 20 % | 27.9 | 26.1 | | 24.4 | 24.2 | |
| Fujifilm X-T10 (4000) | flat std | 3.94 | 0.43 | 0.53 | | | 0.55 |
| | detail DoG | 52.2 | 47.5 | 43.2 | | | 51.4 |
| | darkest 20 % | 13.5 | 12.3 | 15.6 | | | 13.9 |

Detail, from 100 % crops I looked at (contact sheets in the lane's notes, listed in the report): at the same remaining noise TreeNet, **Light as well as Heavy,
keeps more fine structure than SCUNet** on the two sharp subjects (R50 grass and daisies: 32.5 and 33.8 against 24.4; Nikon night street: 57.7 and 57.3
against 49.6), which I can see in the pictures (finer grass blades, railings, the bike); the FX3 window is a soft, defocused subject and all three are equal.
On the X-Trans file the TreeNet X-Trans model keeps the most (51.4 against 47.5 and 43.2) and NAFNet SIDD the least; the pictures are close at that ISO.
SCUNet is smoother and looks "cleaner" at a glance; TreeNet Light shows a little low-frequency blotchiness in the darkest foliage. Neither invented structure that
I could see. At ISO 32000 all are usable.

Shadows: the biggest visible difference. In the Nikon night picture (full picture, first run) the mean luma of the darkest 20 % of 8x8 blocks is 17.3 with
no denoise, **0.9 with SCUNet** (dark foliage becomes flat black) and **10.3 with TreeNet Light** (shadow gradation survives); R50 24.4 / 16.6 / 20.1; FX3 30.3 / 29.0 / 27.9.
The undenoised number is biased upwards (negative noise is clipped at black, so noise lifts the mean), so lower is not wrong, but
a flat 0.9 is lost detail. The synthetic set agrees: TreeNet is 3.6 dB ahead of SCUNet in the darkest quarter at n1, and
0.4 to 1.1 dB at n2 and n3, and level in the brightest quarter.

Colour: the block-averaged colour difference between SCUNet and TreeNet Light is 3.2 to 4.2 (CIELAB, 8x8 blocks) on the three files;
the same measure against the undenoised picture is 7 to 12 for both, dominated by noise clipping at black, so it says nothing about fidelity.
I saw no hue shift in highlights or skin-like tones in the crops; the saturated neon and brake-light colours in the Nikon night shot
match between both. A proper colour check needs a chart and was not done.

ISO conditioning (TreeNet): changing the `ISO` fed to Light by 0.1x, 0.25x, 4x and 16x changes the band-pass energy of the 512 px detail crop by 4 % (Nikon) and 8 % (R50) and the
high-pass std by 4 % and 12 % across the whole 160-fold range (Nikon: 9.79 at 0.1x, 9.45 at 1x, 9.35 at 4x; R50: 6.95, 6.27, 6.11), more denoising at higher values. It acts as a mild strength knob,
not as a needed input: a missing ISO can be replaced by a middle value.

Speed and memory (rough, CPU, other jobs running; no absolute times are recorded here because the machines were shared and
throttled): TreeNet Heavy took about **5 times as long as Light** on the 3 MP synthetic crop on the Linux box's CPU (about 9 times on the loaded Mac CPU, 1 MP crop), and Light on a 24 MP
picture took a few minutes on a loaded CPU, roughly what SCUNet through LocalSR took on the loaded GPU. The X-Trans model has a static
256 px window and batch 1, so it is the slowest per megapixel of the three. A 1 MP TreeNet process peaked at about 0.4 GB; the buffer table above is
the estimate for full pictures (not measured at 24 MP). TreeNet files: Light 1.5 MB, Heavy 21.9 MB, X-Trans 10 MB, versus SCUNet 72 MB and NAFNet 464 MB.

**Does RAW-domain denoise visibly beat the current path?** Not by much, and not everywhere.
* In the bright and mid tones SCUNet and TreeNet Light look alike at 100 % and score alike on the synthetic set (37.76 and 37.73 dB at n2); the SCUNet picture is
  the smoother, the TreeNet picture keeps more fine structure of sharp subjects (grass, railings) at equal flat noise.
* TreeNet is better in the shadows (+3.6 dB at n1, up to 1.1 dB at heavier noise; Nikon night picture shows kept shadow gradation against a flat black),
  keeps more texture in Heavy (+0.5 dB overall, visibly crisper fine structure), and never refused while NAFNet SIDD refuses
  at moderate and high noise (all three Bayer files at ISO 12800 and above, and the synthetic levels n2 and n3). Its X-Trans model also worked on both Fujifilm files (the X-T10 glass texture survives).
* The price: Light costs about what SCUNet costs here (different devices, not a fair race); Heavy costs about five times Light on a fast CPU (nine on a loaded one); both need new plumbing, a model licence
  confirmed, and the RAW step; the gain over SCUNet on a typical picture is small, the gain over NAFNet SIDD at high ISO is large because NAFNet fails.
Honest summary: the gap to DxO-class tools that the competitor pages imply is not visible in this test. RAW-domain denoise is a modest improvement on
shadows and fine texture over a good sRGB-domain denoiser, and a clear improvement over the NAFNet SIDD path. It is worth building only if the licences clear and
if Heavy's cost can be paid (GPU or Core ML; not measured here). Limits of this test: 9 real files, one clean source for the synthetic set, synthetic noise that
is Gaussian, no colour chart, SCUNet on 3 full real pictures (and 4 windows), no speed measurement of the GPU or Core ML routes.

## Licences

Nothing ships. State on 2026-11-30:

* **RawNIND weights**: the README says "The weights are dual licensed GPL3 + CC-BY-4.0" and links Google
  Drive; the repository is GPL-3.0. The author wrote on 2026-10-14 in another project's issue
  (`storytold/lightcraft#1760`): "the RawNIND weights are dual-licensed GPL-3 and CC-BY-4.0, so you very much
  can ship them in any software with no licensing issue so long as you mention the author". A third project
  asked on 2026-11-10 (`trougnouf/rawnind_jddc#6`) for the licence to sit next to the weights and has had no
  answer for twenty days. The darktable model repository lists these weights as GPL-3.0. What is missing: a
  statement that CC-BY-4.0 alone is enough, that an independent implementation may load the weights, and
  whether the dataset's CC BY-SA 4.0 reaches the weights. A draft comment is in the lane's scratch folder.
* **RawForge TreeNet weights**: the code is MIT; the author answered "Yes, they are covered by the MIT license.
  Please make use of them!" in `rymuelle/RawForge#15` (2026-11-08) for ShadowWeightedL1 and the X-Trans
  model; nothing in the repository says so, and the training data (RawNIND, CC BY-SA 4.0, thanked in the
  README) is not discussed. A draft issue is in the scratch folder.
* **Training data**: RawNIND is CC BY-SA 4.0 (Dataverse). Whether a trained network is an adaptation of the images under
  share-alike is unsettled. The paper adds 561 clean Bayer images from raw.pixls.us (CC0 per sample) and
  11,815 clean Bayer images from the authors' collection for pre-training.

## Train our own (fallback)

Plan only; nothing is started. The decision follows the licence answers: if both authors confirm, the
trained models are used and this stays a fallback; if RawNIND's weights stay unclear, this is the route.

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
   CC BY-SA images must be CC BY-SA. Creative Commons lists BY-SA 4.0 as one-way compatible with GPL-3.0 (to verify against its
   page), which would suit a GPL-licensed model; it needs a decision together with LocalSR's own licence decision.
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

## What the window needs (for the designer)

Not built. When a model is cleared:

* One row in the Fix list of a **RAW photo only** (hidden for JPEG, PNG, TIFF, HEIC, video), named for what it
  does, for example `RAW noise`, with the Labs tag until it has been seen on more cameras.
* Values: off, and a strength. For TreeNet the author's CLI has `lumi` and `chroma` blends from 0 to 1; if the
  model is UtNet2 there is no strength, so the row is an on/off. The popover for a strength is the slider row
  Low light uses.
* **Noise** row: when RAW noise is on for a RAW photo, the Noise fix is off and says "done in RAW"; when the
  file is not RAW the RAW row is absent.
* States: "needs <model> (N MB)" with the download on Start like any model; "this camera is not supported yet"
  for an X-Trans file with no X-Trans model, a file with no colour matrix or a file over 60 MP, shown in
  the Plan sheet as the ordinary develop; a note on the result saying the denoise ran in RAW.
* The compare view and patch preview show the effect only after Start until the crop path in "Preview" exists.
* Suggested copy for the row's help: "Cleans the sensor data before the photo is developed. Works on camera RAW
  files only and replaces the Noise fix for them."
