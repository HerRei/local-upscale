# Sharpen modes and Dehalo

Engine and registry work for LocalSR 0.7.0 on `w/070-sharpen` (from `rc/0.7.0`, `0f316f46`),
measured on 2026-11-30. There is no window work here: the rows are for the designer, and
the list of what they need is at the end. Every figure below comes from measurement scripts and
pictures that are kept with the lane's scratch files, not in the repository; all times are rough,
because the Mac ran at a load of 150 to 200 with its fans capped, and have to be measured again
on a quiet Mac before they go into any user text.

## What was asked and what was built

The old Blur row had one fix, NAFNet GoPro, whose weights have unclear provenance. It is split
by what the blur is:

| Mode | Built | Where |
| --- | --- | --- |
| Motion blur | The existing `blur` fix. A second model, NAFNet REDS, is added to the catalog beside GoPro. | `blur` fix, `restore` phase, unchanged |
| Lens blur | Not built as a mode. A classical deconvolution was written and measured and does not clearly help; the plan for a trained model is below. | none |
| Natural sharpen | Built: `sharpen`, a noise-aware unsharp mask with a halo guard. | step stage, phase `grade`, order 5 |
| Dehalo | Built: `dehalo`, own implementation of the classical idea, for photos and video. | step stage, phase `grade`, order 3 |

`grade` is after the main model and Faces, so both steps work at the final size; Dehalo runs
before Natural sharpen, and Film grain (a developer step) after both. Both declare one parameter,
`strength` from 0 to 1, and use the 0.7.0 strength mechanism: a photo's runner blends the whole
effect with the stage's input (`apply_strength`), and a video frame filter blends itself.
Dehalo defaults to 1, Natural sharpen to 0.5. The engine lists the features `image_dehalo` and
`image_sharpen` (no developer flag). Photos: any task that takes step stages. Video: frame by
frame only (temporal video models get no step stages, as before); both steps are refused with
HDR preservation.

## Motion blur: GoPro or REDS

Qualcomm's NAFNet-DeBlur (MIT on Hugging Face, with a LICENSE file that points to the NAFNet
repository) is the REDS checkpoint, `NAFNet-REDS-width64.pth`. The file Qualcomm hosts is
byte-identical to the one in the mirror the GoPro file already came from (SHA-256
`175fe8b3...`, 271,756,689 bytes, checked), and REDS, its training data, is CC BY 4.0 by its own
page. That makes it the cleaner of the two sources. It is added to the catalog as
`nafnet_reds_deblur` (MIT, same size and speed class), downloaded from Qualcomm's server with
the pinned SHA-256. Licence record: `docs/model-licenses.md`.

Measured on four sharp CC0 crops (1024 x 768) blurred with a known motion kernel, plus sensor
noise (sigma 0.003) and JPEG 95, mean PSNR change against the sharp original (SSIM change in
brackets), both models whole-image on the Apple GPU, Natural sharpen for reference:

| Blur | Natural sharpen | GoPro | REDS |
| --- | --- | --- | --- |
| 9 px straight | -0.04 dB | +1.98 (+0.027) | +1.08 (+0.026) |
| 17 px, 30 degrees | 0.00 | +3.77 (+0.079) | +1.98 (+0.040) |
| 31 px, 75 degrees | -0.01 | +3.49 (+0.069) | +2.49 (+0.048) |
| 17 px curved (shake) | -0.11 | +0.33 (+0.017) | +0.63 (+0.038) |
| 45 px straight | -0.01 | -3.89 (-0.132) | +2.66 (+0.047) |
| mean | -0.03 | +1.14 | +1.77 |

On real photos (Wikimedia Commons CC0 originals, judged on side-by-side pictures) REDS gave the
cleaner picture on a strongly motion-blurred floor and left the sharp background of the moving
bus alone, where GoPro added smoke-like texture to the pavement; on a rail-side photo the two
were about equal. On a heavily out-of-focus photo GoPro changed nothing and REDS drew structure that is not in the picture (the dark lines on the
right of `cat-blur.png`): it needs the same care as every restoration model. No paired real
blur set (RealBlur is 13 GB, GoPro_Large 9.5 GB) fits on the Mac's disk, so the real photos were
judged by eye only.

Decision: both are offered under Blur. GoPro stays the default pick (it wins on a clean straight
streak of 9 to 31 px, and flipping the default touches about forty references in window tests
and fixtures that the Enhance-panel work is also changing); REDS is a catalog entry ranked just
behind it (its `speed_factor` is 0.64 against 0.65, otherwise the smaller file would win Quick).
Making REDS the default is a small change plus those tests, and the figures above favour it: it
never lost quality on the synthetic set, and was the cleaner one on three of the four
motion-blurred real pictures judged (equal on the fourth). The owner decides.

## Lens blur: a classical deconvolution does not clearly help

Written and measured, then removed from the repository (it is kept with the lane's scratch
files): Richardson-Lucy with total-variation regularisation (24 passes),
disc or Gaussian point spread function, noise coring and a ringing guard, on the luma plane.

On the same four crops blurred with a disc of radius r (then JPEG 92), mean PSNR change:

| True radius | Natural sharpen (best radius) | Deconvolution, true radius | Deconvolution, radius 30 % too small / too large | Deconvolution, radius estimated | Wrong shape (Gaussian for disc) |
| --- | --- | --- | --- | --- | --- |
| 1.5 | +1.35 | +1.93 | +1.09 / +0.63 | +0.90 | +0.38 |
| 3 | +0.75 | +2.03 | +0.72 / +0.93 | +0.81 | +0.35 |
| 5 | +0.47 | +1.74 | n/a | +1.22 | n/a |

With a Gaussian blur and a disc kernel assumed, the result is 1.2 to 3.6 dB worse than doing
nothing. The estimate came from the median 10-to-90 % width of the strongest edges; it is within
about 40 % for radius 3 and 5 and cannot tell radius 1.5 from no blur (the normalised-sparsity
search I tried first picked the end of the tried range in 24 of 36 cases and was dropped). So the
mode only beats Natural sharpen when the radius is exact or the blur is heavy, and the
real-photo test (the `kerameikos` picture, last tile) shows worm-like ringing at radius 3
on a soft photo. Real defocus changes with distance from the lens, which a single kernel cannot
model. Not shipped: Natural sharpen covers the mild case at the same gain.

Plan to train it (about 10 to 20 GPU hours, two to four runs, a day or two of the 9060 plus Kaggle):

1. Data: the CC0 photo set the LocalSR models were trained on, as sharp targets.
2. Degradation: disc and polygon (5 to 8 blade) kernels of radius 0.5 to 8 px, applied per depth
   layer (a random smooth depth map splits the picture in two to four layers with soft
   boundaries and a different radius each), then the usual noise, JPEG and resize chain; some
   uniform Gaussian blur for soft lenses.
3. Network: a 1x model of the Photo M family (PULSE, runs on the Neural Engine) or NAFNet
   width 32; L1 plus a small perceptual term; a strength input so that the 0.7.0 strength row
   works. Train at 256 px crops, tile at run time.
4. Evaluation, never training: DPDD and RealBlur for scoring only (their licences do not
   reach the weights), plus a panel of real CC0 soft photos and the Tuntorp out-of-focus photos
   from Commons; compare against doing nothing and against Natural sharpen, and keep it
   only if it beats the latter on real photos by eye and by the fidelity numbers.
5. Risk: depth-dependent real defocus against synthetic layers, and invented detail; the
   strength control is the guard.

## Natural sharpen

Unsharp masking on the luma (the colour is untouched) with two guards: the detail layer is
cored by the picture's own noise level (the median response of a Laplacian-difference mask, one
figure for the picture, smoothed over frames in video), and the result may not leave the range of
the original luma within a few pixels, widened by 5 % of that range, so an edge gets steeper and
does not get a rim. Radius: 1 px up to full HD, then the longest side divided by 3500; weight of
the detail layer 2.0 at strength 1, so the default strength 0.5 is a weight of 1.

Mean over four sharp crops blurred with a Gaussian of 0.8, 1.2 and 1.8 px, with and without
sensor noise (0.01), then JPEG 92 (the step at its own size, no upscale):

| | PSNR | SSIM | rim beside edges |
| --- | --- | --- | --- |
| strength 0.5, no noise | +0.87 | +0.010 | same as the input |
| strength 1, no noise | +1.20 | +0.017 | 3 x the input |
| strength 1, noise 0.01 | +0.80 | +0.006 | |
| plain unsharp mask, radius 1, weight 1.5, no noise | +1.35 | +0.021 | 14 x |
| plain unsharp mask, with noise | +0.46 | -0.017 | 9 x |

So it gives up about 0.15 dB on clean pictures to a well-tuned plain unsharp mask and wins as soon
as there is noise, with a quarter to a third of the rim. On a GAN upscaler's output it does not
raise the fidelity measures: after Real-ESRGAN or LocalSR Photo M, strength 1 costs 0.6 to 0.7 dB
and SSIM 0.005 to 0.008 (0.3 to 1.2 dB over the radii and weights tried), because the upscalers
already draw sharp edges and PSNR punishes sharpness the original did not have. Sharpening before
the upscaler was no better (+0.13 dB with Real-ESRGAN, -0.9 with Photo M). These measures cannot
judge how crisp a picture looks; the side-by-side pictures (the "natural sharpen" tile) are for
the eye. The design consequence: it belongs after the main model, its use is for pictures that are soft at their own
size (Same size, Restore, a soft lens), and its default is a middle strength.

## Dehalo

LocalSR's own implementation of the classical idea (smoothed copy, local plateaus, only the part
that sticks out next to a strong edge); no code of havsfunc or vs-dehalo was copied. The algorithm
is in the docstring of `src/localsr/core/dehalo.py`. The radius is the halo width: 1.5 px at the
picture's own size and 0.85 px per time the picture was enlarged (3.4 px at x4).

| Case | PSNR | SSIM | rim beside edges |
| --- | --- | --- | --- |
| Sharp crops, halos drawn by unsharp masks of radius 1.5 and 2.5 | +1.7 to +2.0 | +0.011 to +0.013 | -43 to -45 % |
| Real-ESRGAN x4 of a sharpened source, Dehalo after (radius 3 to 4) | +0.7 | +0.003 | 9.8 to about 5.5 |
| Photo M x4 of a sharpened source, Dehalo after (radius 3 to 4) | +0.8 | +0.003 | 6.1 to about 2.3 |
| the same, Dehalo before the upscaler (radius 1 to 1.5) | +0.3 to +0.5 | 0 | |
| Real-ESRGAN x4 output without added halos | +0.22 | 0 | 4.2 to 2.9 |
| NomosWebPhoto x4 output | -0.05 | -0.001 | 1.1 to 1.0 |
| Photo M x4 output | -0.24 | -0.002 | 0.3 to 0.3 |

So LocalSR's own upscalers draw little halo of their own: on Photo M and Nomos output Dehalo is
neutral to slightly negative, and its real use is a source that was sharpened too hard or a
Real-ESRGAN-type result, where it takes off roughly half the rim. That is why it runs after the
main model (1.5 to 2 times the gain of running before it). Tone-mapped HDR photos have much wider
"glow" halos; on a tone-mapped CC0 photo of a balcony railing it changed 17 % of the pixels by
more than 2 levels and the effect is faint: a wider radius would be a second control and is not
exposed. A thin bright line on flat ground keeps about 94 % of its contrast, and texture away from
strong edges is left as it is (`tests/test_sharpen_steps.py`).

## Registry and host

No Rust or window code was needed beyond the generic step-stage path: the two steps are
model-less step stages, so both planners place them after the main model, validate `strength`
(0 to 1) from `steps.json`, and send them as ordinary `stages[]` entries.

- `src/localsr/core/steps.py`: the two steps; `steps.json` regenerated. The step-stage limit
  goes from 7 to 9 (tests in Python, Rust and TypeScript).
- Photos: `_run_sharpening_stage` in `image_job.py`; the preview patch runs the same handler.
- Video: `VideoJobConfig.postprocess_stages`, filled by `_run_video_job` from every stage that
  runs after the main model (also in a job without a main model); the chain runs them after
  `_resize_and_anchor_stage`, in registry order; any other step after the main model is still
  refused.
- Catalog: `nafnet_reds_deblur`, `model-catalog.json` regenerated. Its `relative_time` is 0 with a
  reason in `scripts/model_examples/relative_time.json` (not measured: the Mac and AMD runs of
  that script are the way to get it; the network and size are GoPro Deblur's, which has 6.9), and
  its example recipe (`blur-reds`) is `borrows`: the Model library shows the Blur fix's picture
  until its own is made (`ModelLibrary.test.ts`).

## Speed (rough, see the note at the top)

These figures are from the Mac (M1 Pro), taken before the heavy-work rule moved measurements to
the Linux box: wall-clock time was useless at a load of 150 to 200, so the step was timed as CPU
seconds of one thread (`process_time`, OpenCV and PyTorch limited to one thread), three
interleaved rounds on one 23 MP photo (5922 x 3948) and one 1920 x 1080 frame. They are Mac
numbers and are not to be mixed with ddp ones:

| | CPU seconds, one thread |
| --- | --- |
| Dehalo, 24 MP photo (radius 1.5 / 3.4) | 1.7 to 3.1 / 2.1 to 3.9 |
| Natural sharpen, 24 MP photo | 2.0 to 2.8 |
| Dehalo, one 1080p frame | 0.10 to 0.11 |
| Natural sharpen, one 1080p frame | 0.09 to 0.11 |

On a quiet machine with all cores the wall time is a fraction of that: a 24 MP photo takes a few
seconds for either step, and a 1080p clip about 0.1 s per frame and step (about 25 s for a 10 s
clip at 25 fps). At 24 MP the process peaked at 0.93 GB with the 0.28 GB photo tensor in it
(measured as peak RSS after loading the photo), small next to an upscale of the same photo.
Neither step touches the GPU.

## What the designer needs

1. **Natural sharpen**: a row for photos and for frame-by-frame video, off by default; value
   shows `Off` or the strength. Popover: the strength control of the other fixes, but the
   default stop is Medium (0.5), not Full, with Light 25 %, Medium 50 %, Full 100 %; 0
   means off. Suggested hint: "Crisper edges for a photo that is soft at its own size. It adds
   no halos and leaves noise alone. An upscaler already sharpens, so use less after one."
2. **Dehalo**: a row for photos and video, off by default, default strength Full (1.0), same
   strength control. Hint: "Removes the bright and dark rims beside edges that over-sharpened
   sources and some upscalers leave."
3. **Motion blur**: rename the Blur row's label (the registry keeps `Blur` so the window tests
   hold) and show the model choice: GoPro Deblur (default, strong on clean straight streaks)
   and REDS Deblur (cleaner on mixed scenes, less added texture). The existing fix strength
   control applies.
4. **Lens blur**: no row. If the designer wants to tell the user: "Out-of-focus blur cannot be
   undone reliably yet. Natural sharpen helps with a slightly soft photo."
5. **Placement**: both rows belong to a "Finish" group after the Upscale and Faces rows in the
   plan card, in the order Dehalo, Natural sharpen. They are step stages
   (`settings.step_stages`, entries `{step, params: {strength}}`); `STEP_ROWS` in `fixRows.ts`
   is the list to add them to, and nothing else in the planners changes.
6. **Availability**: show the rows when the engine lists `image_dehalo` / `image_sharpen`; on
   a video, only for frame-by-frame models (the plan already drops step stages for SeedVR2 and
   FlashVSR); disable them with HDR preservation ("Not available when keeping HDR").
7. **Preview patch**: the chips are named by the registry (`Dehalo`, `Natural sharpen`); a new
   strength is a free remix; a square of a photo at the final size is the right place to judge
   them (suggest the preview at 100 %).
8. **Recipes**: not saved in recipes, like Reflections (`in_recipe_stages` is false).
9. **Plan and time**: the plan row has no model or download; the time of the steps is not in the
   Start estimate (a few seconds on a photo, about 0.1 s of CPU per 1080p frame).

## Open questions

- Make NAFNet REDS the default Blur model? (Tests to change: `plan.test.ts` 347 and 394, the
  job-plan parity fixture, `tests/test_presets.py`, and the e2e fixtures that name the GoPro id.)
- A "Halo width" control for the wide halos of tone-mapped HDR photos?
- A "Detail size" control for Natural sharpen? The radius is automatic and was tuned on
  blur of 0.8 to 1.8 px.
- Whether a Natural sharpen above 100 % (weight above 2) is wanted.
