# RAW-domain denoise

Design and state for LocalSR 0.7.0 or later, on `w/070-rawdenoise`. The groundwork (`core/raw_develop.py`) is
committed as `012be044`; phase 2 wires it as a real step with TreeNet on ONNX Runtime
(`core/raw_denoise.py`). **The step is `dev_only`: it runs only with `LOCALSR_DEV_STEPS=1`, and nothing in a
release build shows or offers it until the owner decides to ship it**, which waits for the licence answers
(see "Licences" and the release check in `docs/releasing.md`). Paths are relative to the repository root.
The measurements were made on 2026-11-30 and 2026-12-01: first on an M1 Pro with 16 GB (full pictures), then
reproduced on window crops and the synthetic set on the Linux box ddp (CPU only) after the Mac ran out of memory and
its scratch files were lost; the size and memory runs are ddp CPU. No absolute times are written here (shared, throttled
machines); picture quality and sizes are not affected by that.

## State of the implementation

| Part | Where | State |
| --- | --- | --- |
| Registry step `raw_denoise` (phase `cleanup`, order 1, model task `rawdenoise`, feature `image_raw_denoise`, parameter `iso`, `dev_only`) | `core/steps.py`, `steps.json` | done |
| Catalog: TreeNet Light, Heavy, X-Trans (pinned size and SHA-256, MIT, Labs, never a preset pick) | `core/model_catalog.py`, `model-catalog.json`, `docs/model-licenses.md` | done |
| Engine: the TreeNet runner, the Malvar demosaic, X-Trans routing, every fallback | `core/raw_denoise.py` | done, 38 tests |
| Decode hook: the step replaces the LibRaw develop of its photo; notes for what it could not do | `ImageManager.load(raw_denoise=...)`, `ImageJobRunner.run` | done |
| Host: the generic model-step plumbing (plan row, download on Start, stage model path); the model is refused as an upscaler, fix or Restore model | `job_plan.rs`, `plan.ts`, `commands.rs` | no new code beyond the purpose name |
| Preview patch: shows "RAW denoise happens as the photo is opened, so it shows only after Start" | `worker/patch_preview.py` | done (see "Preview") |
| Window: no Svelte code; the plan row and library entry come from the registry and catalog | | UI needs list in the report |
| X-Trans model download with a Fuji photo | host | **not done**: see "X-Trans" |
| Mirror of the three ONNX files under HerRei/localsr-models | | proposed, owner's call |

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

Registry (built). A `StepDefinition` `raw_denoise` with `needs_model=True`, `model_task="rawdenoise"`,
`media=("image",)`, `required_feature="image_raw_denoise"`, `dev_only=True`, phase `cleanup` and order 1, so it sorts
before every other step stage (no new phase was needed). It is an ordinary model step stage to the host: the
plan row, the download on Start, `model_id` and the installed `model_path` on the stage all come from the
existing machinery, and `step_stages` carries it like Low light. It differs in the worker: the stage carries no
pixels, so `ImageJobRunner.run` takes it out of the stage loop, starts its progress row, and hands
a `RawDenoiseRequest` (model, optional ISO, progress and stop callbacks) to `ImageManager.load`, which develops
a RAW photo through `core/raw_denoise.py` instead of LibRaw. `_engine_model` leaves it out of the engine's
model cache (its model is an ONNX file, not a checkpoint), as it does for Reflections and Dust & scratches.
The host plans it for every photo of a batch; the worker notes "RAW denoise applies to camera RAW files only"
on a photo that is not RAW. Its one parameter, `iso`, is optional: the file's EXIF
when Pillow can read it (DNG, NEF, CR2 here), else 3200. It is a `StepParameter`, validated by the three
validators from `steps.json`. One bug was found on the way: `InterruptedError` is an `OSError` without an
errno, so `ImageManager.load` turned a stop during any decode into "damaged or not a picture format"; it now
passes through (`_is_decode_failure`), with a test.

Quick and Best: the step takes whichever TreeNet size the stage names. The preset layer
should preselect `rawdenoise_treenet_light` for Quick and `rawdenoise_treenet_heavy` for Best (`raw_denoise.BAYER_MODELS`
lists both; the catalog marks the sizes `variant` Light and Heavy); with no choice the host's model-step rule
applies. That preselection belongs to the Enhance-panel and preset work and is not made here.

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
* **X-Trans (6x6)**: built as option (1): LibRaw demosaics (`linear_camera_rgb`), the camera RGB goes to the X-Trans
  TreeNet model (static 256 px windows, batch 1, no conditioning), and `develop_linear` develops the result. The
  engine finds the X-Trans model **in the folder of the model the stage names** (the catalog stores all three
  TreeNet files in one folder) and checks it against the catalog's size and SHA-256; with it missing, the photo
  is developed the ordinary way and the note says "TreeNet X-Trans is not installed, and this camera's RAW files
  need it. Download it in the Model Library." A user who names the X-Trans model itself for an X-Trans photo gets
  the same route, and naming it for a Bayer photo is refused with a note. **Not built: the host downloading the X-Trans
  model on its own** when a Fuji file is queued. The host cannot tell X-Trans from Bayer by extension (`.raf` is X-Trans on
  the X series and Bayer on the GFX), so the clean place is the engine: it would report the file's layout in the
  scan the host already does (Scan row) or the plan would add the 10 MB model for any `.raf`. Until then the three
  models are installed together from the Model Library. Alternatives (re-mosaic to RGGB and use the Bayer model;
  an X-Trans file takes the ordinary develop) stay as noted above and were not built.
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

Measured on the Linux box (ddp CPU, ONNX Runtime 1.32, 24 threads shared with other jobs, whole process from `read_raw` to the 16-bit
sRGB picture, peak resident memory of the process):

| Photo | Model | Time | Peak memory |
| --- | --- | --- | --- |
| Nikon D5600, 24.2 MP | Light | 16 s | 592 MB |
| Nikon D5600, 24.2 MP | Heavy | 84 s | 716 MB |
| Nikon D850, 45.7 MP | Light | 119 s | 1029 MB |
| Nikon D850, 45.7 MP | Heavy | 594 s | 1104 MB |
| Sony A7R IV, 61.0 MP | any | refused at once with the 60 MP note | 413 MB (the mosaic read) |

The 24 MP and 45 MP Light runs were not made under equal conditions: the box's load average was 58 during the second, so its seven-fold
time for 1.9 times the pixels is mostly the load; Heavy took 5 times Light in both pairs, the one comparison that is not affected.
Read the times as rough (ddp CPU, shared), never as a promise; no absolute time is written into the catalog or the plan.
Memory is the reliable number: **about 25 to 30 MB per megapixel plus 0.1 GB**, which puts the 60 MP cap at about 1.9 GB.
That is much less than the first estimate (30 bytes per photosite beyond the model, 0.7 GB at 24 MP) because the shipped path keeps
the demosaiced input and the network's output in float16 (6 bytes per photosite each) and frees the mosaic once the input is built.

What is held at once (bytes per photosite): the mosaic `uint16` (2) and its normalised `float32` copy (4) while the input is built; then the
input (6, float16) and the output (6, float16); the camera-RGB conversion is done in place, in bands of 512 rows; the developed `uint16` picture (6,
or 3 for 8 bits) is made band by band. Float16 holds the values in [0, 1] to about 0.05 %, which is below one level of an 8-bit picture and
below the network's own float16 output; a 16-bit result has no more precision than that.

Windows are 256 px with a 32 px halo discarded, so 192 px centres tile the picture; the first estimate for the time left before windows are timed is
`raw_denoise.SECONDS_PER_WINDOW`. Equivalence with the evaluation's blended 25 % overlap tiles is in "Parity" below.

Proposal kept: the step runs up to 60 MP; above that it takes today's path with a note (`MAX_INPUT_PIXELS` is 178 MP; a 100 MP file would need
about 2.6 GB and 100 MP of windows at Heavy's speed, which is not a Labs-sized wait). Checked on a real 61 MP file.


Not measured yet: the same runs on a Mac, whose CPU is the engine's only route for this step (ONNX Runtime's CPU provider, as for MI-GAN and the audio
models; the Core ML provider takes 21 of 560 nodes of the Light graph and was no faster on a 512 px window when tried, and the DirectML and OpenVINO providers
LocalSR uses are for the Spandrel models it converts to ONNX itself, a path TreeNet's float16 graphs do not take). A script for a quiet window is
in the lane's notes (`tools/mac-quiet-window.sh`): it interleaves Light, Heavy, Light, Heavy on a 24 MP and a 45 MP file under the Mac heavy-job lock and
checks the Core ML provider once.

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
| Cost | 55 GMAC/MP (paper, Table II) | 220 GMAC/MP | Light 1.5 MB, Heavy 21.9 MB |
| Licence | CC-BY-4.0 + GPL-3.0, stated in a README line and a comment; asked about in the drafts | same | MIT, stated by the author in an issue comment |

The TreeNet runner is `core/raw_denoise.py`: `bayer_input` (matrix, demosaic, clip, float16), a `_Network` around the
ONNX session (float16 windows in and out, `cond` fed only to graphs that have it), `apply_in_windows` (256 px windows,
32 px halo discarded: 192 px centres), `camera_from_output` and `develop_linear`. UtNet2 would be a second
runner with the same shape (`prepare`, a window function, `finish`); it is not built, because its licence is not
confirmed and it should not be written against a guess.

**ISO** for TreeNet comes from the step's `iso` parameter, else from EXIF (`_exif_iso`, ISOSpeedRatings in the Exif block),
else 3200. The Pillow in this tree reads it from the DNG, NEF and CR2 test files and fails on the CR3, RAF, RW2 and ARW
ones (`UnidentifiedImageError`); those photos get the middle value, which is safe because moving the ISO fed to the network
160-fold changed the result by only 4 to 12 % (measured, next section). Reading the ISO from the other containers, or estimating it from the
noise (a noise against signal fit, as `noisefit` does in the evaluation), would make the default better and is not built.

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
* **RawForge TreeNet weights**: the code is MIT; the author answered "Yes, they are covered by the MIT license. Please make use of them!" in
  `rymuelle/RawForge#15` (2026-11-08) for ShadowWeightedL1 and the X-Trans model; nothing in the repository says so, the Light and Heavy
  files are not named there, and the training data (RawNIND, CC BY-SA 4.0, thanked in the README) is not discussed. The catalog entries cite the
  statement (`docs/model-licenses.md`, with the link and the quote), pin each file by size and SHA-256 (the digests GitHub shows for the release assets
  agree) and download straight from the release `onnx_v1.0.0`, whose asset URLs are stable; a mirror under HerRei/localsr-models (MIT allows it with the notice)
  would remove the dependence on the author not replacing an asset and is proposed in `docs/releasing.md`. A draft issue is in the lane's notes folder.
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

Nothing is hand-built. The plan row (label "RAW noise", stage label "Cleaning RAW noise"), the model's download on Start and its
Library entry (Labs tag, MIT) already come from the registry and catalog once the engine lists `image_raw_denoise`
(development builds only for now). What the designer still has to specify:

* **A row** in the Fix list of a photo, **shown only when the photo is a camera RAW file** (`is_raw_input`), named for what it does ("RAW noise"),
  with the Labs tag. Ticking it adds the step stage `{step: "raw_denoise", model_id}` to `step_stages`; the stage runs first.
* **The model choice follows the Quality preset:** Quick preselects TreeNet Light (`rawdenoise_treenet_light`), Best preselects
  TreeNet Heavy (`rawdenoise_treenet_heavy`), the row's Change offers the two. TreeNet X-Trans is never chosen by hand
  (it is used automatically for Fuji X-Trans photos) but must be installed with the others.
* **ISO** is not asked for. An optional "ISO" field in the row's popover (`params.iso`, 1 to 1,000,000, empty means automatic)
  is possible; its only effect is a mild strength, so it can wait.
* **Noise row:** when RAW noise is ticked for a RAW photo, the Noise fix is off and says "done in RAW"; for a non-RAW photo the RAW row is absent
  (the worker notes "RAW denoise applies to camera RAW files only" if a batch mixes both).
* **States** (the engine's notes, shown with the result): "RAW denoise was not applied: <reason>" for an X-Trans photo without the X-Trans model,
  a camera whose colour matrix LocalSR does not know, a sensor layout it does not support, a photo over 60 MP, a model that failed its
  check or could not run; the photo is then developed the ordinary way. A running step reports "Cleaning RAW noise: N of M"
  (windows of 192 px). The plan sheet needs no estimate text beyond the generic one until speeds are measured.
* **Preview and Compare:** the patch preview shows "RAW denoise happens as the photo is opened, so it shows only after Start." (decision above);
  the Compare view of the finished result shows it.
* **Suggested copy** for the row's help: "Cleans the sensor data of a camera RAW file before the photo is developed. Works on RAW files only
  and replaces the Noise fix for them."
