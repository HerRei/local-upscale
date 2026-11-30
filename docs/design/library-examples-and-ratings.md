# Library examples and plain ratings

Build spec for LocalSR 0.7.0, on `w/070-examples2` (from `rc/0.7.0`). It continues section 4 of
`docs/design/previews-and-recipes.md` ("Example pictures in the Model library") and follows the
layout, copy rules and format of that spec, `docs/design/video-models-in-model-picker.md` and
`docs/design/low-light.md`. Hermes's request:

- "Give all versions a before after image and maybe make the rating system a bit more relevant
  for the user and easier to understand."

Line numbers refer to `c4e30423`; every reference also names its function, selector or text.
Paths are relative to `desktop/` unless they start with `docs/`, `src/localsr/`, `scripts/` or
`tests/`. The example generator (`scripts/make_model_examples.py`, `scripts/model_examples/`,
`tests/test_model_examples.py`) and the new `src/lib/examples.ts` were in this worktree,
uncommitted, when this was written (2026-11-29). This spec adopts their format and lists, in
"The generator: adopted, with seven changes", exactly what must change.

Five things change:

1. **The Quality and Speed dots go.** A row says what the model is for, how long it takes on
   this device, and whether it fits this device.
2. **The details show `Time here`** with where the number comes from (measured in the user's own
   jobs, or an estimate, named as such), and the memory need against what the device has.
3. **A model that comes in several sizes shows them side by side** (`Sizes of this model`): name,
   download, time, fit.
4. **Every model and every variant has an example picture**, made by us with that model in
   LocalSR. Variants of one family use the same picture, and the switch gets a third segment
   that flips to the other size.
5. **The picture says where it comes from**: source, author, licence, settings, what we changed.

No stars, no scores, no new colours or components. The catalog gains three fields
(`family`, `variant`, `relative_time`) and wording rules for `role`. The worker protocol gains
one request with one answer, behind an engine feature. The host gains two read-only commands.

## Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Quality dots | Removed, not replaced by another scale. Quality is shown by the `role` line, the `Quick` and `Best` pills, and the example picture. | Four dots say nothing a user can check. "Used by Best" and a picture can be checked. |
| Speed dots | Replaced by a time for a named job on the selected device. | "≈ 12 s for a 1 MP photo" answers the question the dots only hinted at. |
| `quality_tier`, `speed_tier` | Stay in the catalog. They choose the Quick and Best models (`src/lib/plan.ts:84-94`, `src/localsr/core/presets.py:79-151`, `src-tauri/src/commands.rs:3137-3149`) and sort the photo list (`ModelLibrary.svelte:387`). They are no longer displayed. | Removing them would change which model a preset picks. |
| Where a time comes from | First the user's own runs of that model on that device. Otherwise an estimate from another model's measured speed on the same device and the catalog's `relative_time`. Otherwise no time. | A number from another machine is not "on your device". |
| Marking | `≈` on every time. A second line under it says `measured here` or `estimate`. The details name the model the estimate was scaled from. | An estimate can be off by a factor of two; the user has to see which kind it is. |
| The job a time is for | Upscalers: a 1 MP photo enlarged by the model's own scale. Fixes and steps: a 12 MP photo. Opened from a job: this photo. | 1 MP to 16 MP is the job the Benchmark already words (`benchmarkOneMpExample`, `src/lib/benchmark.ts:21`). A fix is run on camera photos at their own size. With a photo open, its own size is the only relevant one. |
| No measured time, no anchor | The cell is empty and the details say how a time appears. No "Fast / Medium / Slow" fallback. | The words are the dots again. |
| `time_factor`, `speed_factor` | Not used for estimates; a new `relative_time` is measured. | They are hand-set weights and contradict the real order: SPAN ×4 has `time_factor` 0.96 and HAT-S 0.65 (`src/localsr/core/model_catalog.py`), yet SPAN is the fast one. |
| Variants | One block in the details lists the sizes of a family. The row keeps the model's name. | Small against Large is a decision between two models, made next to each other. |
| Example for every model | Yes, one per model id, made with that model. Audio models have none. | The request. A sound model has no picture. |
| Detail or whole | A detail at one picture pixel per device pixel where the change is fine (upscale, noise, JPEG, blur, marks, video, added frames). The whole picture, reduced, where the change is global (colour, low light, background, reflections, edits); the first four also carry a detail. | An upscaler's work cannot be seen in a reduced picture; a colourised photo cannot be judged from 156 source pixels. |
| Same source per family | Enforced: all members of a family, and an add-on with its model, share one before file, size and crop. | Only then does flipping show the difference between the models and not between two photos. |
| Switch or slider | The switch stays (`Before`, `After`, radio group, press and hold for Before). No slider. | Decided in `previews-and-recipes.md` ("Flipping shows small differences that side by side hides"); the frame is 312 px wide, and half of it is too little to judge texture. |
| Comparing two sizes | A third segment in the same switch, named after the other size. Only inside a family and for an add-on. | The question "is Large visibly better than Small" is answered by one click in place. For unrelated models the picture keeps its place when another row is selected, which gives the same flip. |
| Video | A still: one frame of a CC0 clip, a detail at 1:1. No loop. | A loop in 312 px cannot show flicker honestly and costs about 1 MB per model. |
| Frame interpolation | Before: the two neighbouring frames laid over each other. After: the frame the model made. | It is what the generator makes; the double image shows the motion the model has to resolve. |
| Edit models | The `Colour` prompt example on a black-and-white photo, whole picture, 768 px, seed 42. | It is the only prompt that passed on both tested families (`src/lib/promptExamples.ts:44-51`), and the same photo is the Colour fix's example. |
| Lightning | The same edit as its model's example, 4 steps; the third segment shows the model's own 40-step result. | Quick against Best on one picture. |
| One try | Every example is the first result of a fixed recipe: fixed source, crop, settings and seed. Nothing is retouched, and no result is chosen from several tries. | Otherwise the picture is an advert. |
| Provenance | Behind `About this picture` under the example: source, author, licence, link, settings, what we changed, the prompt. | It has to be there; it does not have to be read every time. |
| Budget | 8,000,000 bytes for the folder (about 4.5 MB expected), WebP, quality 88 for details and 82 for whole pictures. | Far below the 20 MB ceiling; quality 88 is the earlier spec's value and keeps WebP's own blocks out of the JPEG and noise examples. |
| No example yet | A family member's example with a caption that names its maker; otherwise no picture and no placeholder. | A grey box with "coming soon" is worse than the description moving up. |

## 1. Ratings

### The row

`.row` today (`ModelLibrary.svelte:1203-1248`, `src/styles.css:4435-4452`): name, `role`, fit
line and pills on the left; the dots in a 124 px column (`meters`, `:803-821`); size and install
state in a 96 px column. The dots' column becomes the time cell, 92 px wide.

```
 Upscale photos                                    Times for a 1 MP photo
├───────────────────────────────────────────────────────────────────────────┤
│ RealPLKSR ×4 NomosWebPhoto                       ≈ 12 s          30 MB    │
│ Photo detail, also from compressed JPEGs     measured here   Installed    │
│ ● Runs well here · Apple M1 Pro                                           │
│ [Best]                                                                    │
├───────────────────────────────────────────────────────────────────────────┤
│ HAT-L ×4 ImageNet                                ≈ 1 min         166 MB   │
│ Clean photos, closest to the source               estimate                │
│ ● Runs well here · Apple M1 Pro                                           │
├───────────────────────────────────────────────────────────────────────────┤
│ SwinIR ×4 Real                                                   67 MB    │
│ Photos with mixed blur and compression                                    │
│ ● Runs well here · Apple M1 Pro                                           │
└───────────────────────────────────────────────────────────────────────────┘
```

- Grid: `grid-template-columns: minmax(0, 1fr) 92px 96px`. The name column gains 32 px.
- The time cell is built like `.row .right` (`styles.css:4585-4595`): a `b` with the time
  (12 px, `--text`, `font-variant-numeric: tabular-nums`) and a `span` with the basis (11 px,
  `--secondary`), right aligned. Class `right time`. No dot, no colour for the basis.
- A model with no time has an empty cell (`<div class="right time"></div>`), as
  `interpolationRow` keeps an empty cell today (`:883`).
- The list head's right side (`.list-head > span`, `:1167-1177`) names the job the times are
  for. It is empty when no row of the list has a time.
- The fit line, the pills and the right column do not change. `Heavy here` and `Too heavy` stay
  the only fit badges.
- A model that is `too_heavy` shows no time.
- Rows without a middle column today keep their layout: `Installed` rows (`.installed-row`),
  `Try others…` rows (`.trial-row`), audio rows.

Which rows get a time cell:

| Rows | Time | Second line |
| --- | --- | --- |
| Photo and illustration upscalers, fix models (`:1203`) | for the list's job | `measured here` or `estimate` |
| Video models (`videoRow`, `:822-861`) | per frame | `per frame` |
| Frame interpolation (`interpolationRow`, `:862-889`) | per frame made | `per frame` |
| Edit models and the Lightning add-on (`:994-1062`) | one edit | `per edit` |

Video, interpolation and edit rows show measured times only, so their second line carries the
unit and not the basis.

### The details

Classic models (`:1833-2020`). The title block gets a fixed height so the picture below it
stays in one place when another row is selected:

- `h3` is one line with an ellipsis; the `Labs` pill moves to the right end of that line.
- `.role` is one line with an ellipsis and the full text as `title`.

```
│ HAT-S ×4                                   │
│ Clean photos, on laptops and small GPUs    │
│ ┌────────────────────────────────────────┐ │
│ │        (the example, 312 × 195)        │ │
│ └────────────────────────────────────────┘ │
│ [ Before ][● Small ][ Large ]              │
│ Example · 4×            About this picture │
│ The lightest official HAT variant. …       │
│ ┌───────────────────┬────────────────────┐ │
│ │ Time here         │ Memory             │ │
│ │ ≈ 25 s            │ about 2 GB of 16 GB│ │
│ │ 1 MP photo to 16  │                    │ │
│ ├───────────────────┼────────────────────┤ │
│ │ Scale  ×4         │ Download  81 MB    │ │
│ ├───────────────────┴────────────────────┤ │
│ │ Runs on  Apple GPU (Metal)             │ │
│ └────────────────────────────────────────┘ │
│ ● Runs well here · Apple M1 Pro            │
│ Estimate, from how fast RealPLKSR ×4       │
│ NomosWebPhoto ran on Apple M1 Pro. One job │
│ with this model replaces it.               │
│ SIZES OF THIS MODEL                        │
│ ● Small  HAT-S ×4      81 MB   ≈ 25 s      │
│   Large  HAT-L ×4     166 MB   ≈ 1 min     │
│ License …                                  │
```

- `.facts` (`:1846-1873`): `Time here` takes the place of `Speed` and moves to the first cell.
  Order: `Time here`, `Memory`, `Scale`, `Download`, `Runs on`. `speedLabel` (`:586-588`) goes.
- `Time here` has two lines in its `dd`: the time, and in a `small` (10 px, `--secondary`) the
  job it is for. With no time the `dd` reads `No time yet` and has no second line.
- `Memory` (was `Memory while running`): `memoryLabel` (`:590-595`) followed by ` of 16 GB`, the
  total memory of the device the model runs on (`device.total_memory`, the device `fitLine`
  uses, `src/lib/neuralEngine.ts:154-172`). Without a total: the need alone, as today.
- Under the fit line, one sentence in `.time-basis` (11 px, `--secondary`, the style of
  `.custom-edit-meta`) says where the time comes from. See Copy.
- `Sizes of this model` follows when the model's family has two or more members in the catalog.

Step models (`selectedStep`, shown under Installed) keep their reduced fact list (`Download`)
and gain `Time here` when a time exists.

The video pane (`:1445-1517`), the interpolation pane (`:1519`) and the edit pane (`:1647`) get
the example after their title block, the `Time here` fact as their first fact, and
`Sizes of this model` where a family has several members (SeedVR2-3B and its FP8; the
quantizations of an edit family). The audio pane does not change.

### Time here

One function, `modelTime(model, speeds, reference)` in a new `src/lib/modelTime.ts`, serves the
row and the details, so they cannot disagree.

**Sources**, in this order:

1. **Measured.** The engine's speed table (`src/localsr/core/speed_table.py`) holds, per model
   and per request (device, precision, Neural Engine on or off), the seconds per megapixel of a
   step's output that the user's own jobs took; DDColor is stored per run
   (`src/localsr/worker/job_progress.py:110-150`, `_learn_speed`, `:200`). An entry whose subject
   is the model id, for the request the next job would send, is the measured speed. A Benchmark
   result for this model on this device (`latest_benchmark.device_results`, `seconds_per_input_mp`
   divided by the scale squared) counts as measured too.
2. **Estimate.** No entry for this model, but an entry (or a Benchmark result) for another
   model on the same device and backend, and both models have a `relative_time` above 0:
   `speed = anchor speed × relative_time(model) / relative_time(anchor)`. Of several anchors the
   one whose `relative_time` is nearest to the model's is used, own jobs before the Benchmark.
   This is how the progress bar already weighs a step it has not measured
   (`configure_work`, `job_progress.py:139-147`).
3. **None.**

No estimate is made across backends (a Neural Engine measurement says nothing about the Apple
GPU), for models stored per run, for step models without a table entry, or for video and edit
models.

**The job.** `seconds = speed × megapixels of output`:

| List | Reference | Megapixels | List head |
| --- | --- | --- | --- |
| `Upscale photos`, `Illustration` | a 1 MP picture at the model's own scale | scale² | `Times for a 1 MP photo` · illustration: `Times for a 1 MP picture` |
| `Fix noise, blur, JPEG, colour` | a 12 MP photo | 12 (DDColor: one run) | `Times for a 12 MP photo` |
| `For this job`, opened from a photo job | the selected photo | width × height × scale² ÷ 10⁶ (fix: × 1) | `sorted by quality · times for this photo` |
| `For this job`, video or several kinds | as the model's own list | | `sorted by quality` (as today) |
| `Installed` | no times in rows | | unchanged |

The details name the job in the fact's second line: `1 MP photo to 16 MP`, `1 MP photo to 4 MP`
for a 2× model, `12 MP photo`, `this photo, 4000 × 3000`.

The selected photo's size comes in as a new optional prop `jobPhoto: { width, height }` from
`App.svelte`. Without it the model's own list reference is used.

**Video and edit models** have no megapixel speed. Their time is the typical time of the user's
own finished jobs with that model on the selected device, from the host's job table
(`typical_seconds_per_unit`, `src-tauri/src/queue_timing.rs:186`), newest workload first:

| Kind | Shown | Details, second line |
| --- | --- | --- |
| Video model | seconds per frame | `per frame · 480 × 270 to 1080p` (the measured workload) |
| Frame interpolation | seconds per frame made | `per frame made · 960 × 540` |
| Edit model | one edit | `per edit · 768 px, 40 steps` |
| Lightning add-on | one edit with it | `per edit · 768 px, 4 steps` |

Two finished runs of one workload are needed, as for the cost line (`:180-186`).

**Rounding**, in a new `formatRoughDuration(seconds)` beside `formatDuration`
(`src/lib/format.ts:8`). A rating is coarser than a countdown:

| Seconds | Text |
| --- | --- |
| under 1 | `under 1 s` (no `≈`) |
| 1 to 9.5 | whole seconds: `≈ 4 s` |
| to 57.5 | steps of 5: `≈ 25 s` |
| to 59.5 min | whole minutes, at least 1: `≈ 3 min` |
| above | hours and steps of 10 minutes: `≈ 1 h 20 min` |
| per frame, under 10 | one decimal: `≈ 1.4 s` |

**When it is asked.** On opening the library, when the device, precision or Neural Engine
setting changes while it is open, and when a job finishes while it is open. Not while typing or
scrolling. The answer is kept for the session; a failed or missing answer means sources 2 and 3
from the Benchmark only.

### Fits here

Unchanged in logic and wording: `fitFor` (`src/lib/plan.ts:133-139`), `FIT_LABELS` (`:141-146`),
`fitLine`, `shownFit` for Low light, `EDIT_FIT_LABELS` (`src/lib/editing.ts:84-89`),
`videoUnavailable`. The only addition is the device's total in the `Memory` fact, so "about
2 GB" has something to be measured against.

### Sizes of this model

A list of the family's members, smallest download first, under the time basis line.

```
 SIZES OF THIS MODEL
 ● Compact      Q2_K     11.6 GB   needs 16 GB
   Balanced     Q4_K_M   19.0 GB   needs 32 GB   ≈ 4 min
   Full detail  Q8_0     27.6 GB   needs 48 GB   Too heavy
```

- Heading: `.list-head`'s type (11 px, 600, `--secondary`), text `Sizes of this model`.
- One line per member, a `button` in a `ul`: the variant name, the technical tag in `.tech`
  (`styles.css` `.row .name .tech`), the download, and at the right the time here, or the fit
  when it is not `runs` (`Heavy here`, `Too heavy`, `Unavailable`). Bundle models (video, edit)
  show `needs N GB` before it, with the number the row uses (`min_unified_memory_gb` on a Mac,
  `min_vram_gb` elsewhere).
- The shown model's line has the filled dot (the `.fit i` dot without the glow) and
  `aria-current="true"`. A click on another line selects that model, exactly as a click on its
  row, and scrolls its row into view. If its row is hidden behind
  `Show N more that need more memory…`, the list opens first (`showHeavyEdit`, `:539`).
- Classic models use `Small`, `Medium`, `Large` from the catalog's new `variant`. Edit models
  use `editVariantName` (`src/lib/editing.ts:95-101`) and `quantization`, as their rows do.
- No sentence about quality. The third segment of the example shows it.

### The `role` line

`role` exists (`model_catalog.py:96-97`, "One plain-language line for the model library") and is
already the row's second line. Its texts mix purpose, speed, size and architecture. Rules:

1. It says what the model is for, in the words of the picture or the problem: `Noisy photos`,
   not `Fast photo denoising`.
2. No speed and no size words (`fast`, `slow`, `tiny download`, `large download`): the time cell
   and the size column say that, for this device.
3. Hardware only when it says who the model is for (`on laptops and small GPUs`). No
   `Neural Engine`: `Runs on` and the fit line say that.
4. No architecture or model names. Exception: a face companion names its partner.
5. A weakness goes in after a semicolon, only when the description states it
   (`can soften fine lines`).
6. No `best`, `strongest`, `highest`. The `Best` pill marks the model Best uses.
7. Sentence case, no full stop, at most 40 characters.

Video models get the same line in `summary` (`CatalogVideoModel.summary`, `:1002`), which
`videoModelSummary` already prefers (`src/lib/videoEngines.ts:43-51`).

Proposed lines, each reworded from today's `role` and `description` and nothing else. They are
confirmed against the finished example of each model (task R0) before they go in:

| Model | Today | New |
| --- | --- | --- |
| HAT-S ×4 | Lighter HAT for laptops and small GPUs | Clean photos, on laptops and small GPUs |
| HAT-S ×4 Face | Face companion for HAT-S; bring your own checkpoint | Faces, with HAT-S ×4 · your own file |
| HAT-L ×4 ImageNet | Highest fidelity on clean sources; slow | Clean photos, closest to the source |
| HAT-L ×4 Face | Face companion for HAT-L; bring your own checkpoint | Faces, with HAT-L ×4 · your own file |
| RealPLKSR Denoise | Fast photo denoising | Noisy photos |
| NAFNet SIDD Width64 | Strongest camera-noise removal; large download | Strong camera noise |
| SCUNet Color | Blind denoising for real photos with unknown noise and compression | Mixed noise and compression |
| ESRGAN ×4 HFA2k | Best anime and illustration; keeps colours and fine lines | Anime and illustration; keeps fine lines |
| RealPLKSR ×4 HFA2k | Anime and illustration · high quality | Anime frames; can soften fine lines |
| Real-ESRGAN ×4 Anime | Fast anime and illustration upscaler; clean lines and flat colour | Anime and line art; clean, flat colour |
| LocalSR Photo S | Fast everyday photos; Neural Engine and tiny download | Everyday photos |
| LocalSR Photo M | Detailed photos and soft camera shots; Neural Engine | Detailed photos and soft camera shots |
| SPAN ×4 NomosUni | Fast everyday photos; seconds even on CPU | Everyday photos, also without a GPU |
| RealPLKSR ×4 NomosWebPhoto | Best photo detail; trained on real-world JPEG damage | Photo detail, also from compressed JPEGs |
| Real-ESRGAN ×2 | Native 2× for modest enlargements | Photos at 2×, for modest enlargements |
| Real-ESRGAN ×4 | The classic real-world photo upscaler; robust on unknown damage | Mixed damage; smoother on fine texture |
| SwinIR ×4 Real | Transformer upscaler trained on real-world degradation; sharp, slower | Photos with mixed blur and compression |
| DAT2 ×4 BHI Real | Lettering, buildings and clean photos; very slow | Lettering, masonry and clean photos |
| DAT2 ×4 RealWebPhoto v4 | Noisy, compressed web and phone photos; very slow | Resized, compressed web and phone photos |
| FBCNN Color | Removes JPEG blocking before upscaling | JPEG blocks, before enlarging |
| NAFNet GoPro Deblur | Camera motion deblurring | Blur from camera movement |
| DDColor | Photo colorization (DDColor-L); large download | Colour for black-and-white photos |
| BiRefNet | Background removal | Removes the background of a photo |
| MI-GAN | Fills wider marks in Dust & scratches | unchanged |
| HVI-CIDNet | Brightens dark photos in Low light | unchanged |
| SeedVR2-3B, SeedVR2-3B FP8 | (first sentence of the description) | Video restoration, several frames at once |
| FlashVSR v1.1 | (first sentence of the description) | Video upscaling in one diffusion step |
| RIFE 4.26 | (first sentence of the description) | In-between frames for smoother motion |

Descriptions keep their text. Where a description states a speed against another model
("Up to ten times slower than Best", both DAT2 entries), task M0 checks it against the measured
`relative_time` and corrects the sentence or removes it.

### Catalog fields

`src/localsr/core/model_catalog.py`, exported by `scripts/export_desktop_catalog.py` to
`src-tauri/resources/model-catalog.json`, read by `src-tauri/src/types.rs:35-44` and
`src/lib/types.ts:14-57`. All three are optional in the manifest, so an older catalog still
loads.

| Field | On | Type, default | Meaning |
| --- | --- | --- | --- |
| `family` | `CatalogModel` (new; `CatalogVideoModel` and the edit catalog have it) | `str`, `""` | Models that are sizes of one design share it. |
| `variant` | `CatalogModel`, `CatalogVideoModel` | `str`, `""` | The size in plain words, relative to the family's largest listed member. Required when `family` has two members. |
| `relative_time` | `CatalogModel` | `float`, `0.0` | Seconds per megapixel of output relative to Real-ESRGAN ×4 (1.0), measured by us (task M0). 0 means not measured: the model gets no estimate. |

Values:

| Family | Members | `variant` |
| --- | --- | --- |
| `hat` | `hat_s_x4`, `hat_l_x4_imagenet` | `Small`, `Large` |
| `hat_face` | `hat_s_x4_face`, `hat_l_x4_face` | `Small`, `Large` |
| `localsr_photo` | `localsr_quick_x4_v1`, `localsr_best_x4_v1` | `Small`, `Medium` |
| `seedvr2_3b` (exists) | `seedvr2_3b`, `seedvr2_3b_fp8`, `seedvr2_3b_q4` | `Full detail`, `Compact`, `Light` |
| `seedvr2_7b` | `seedvr2_7b_q4`, `seedvr2_7b_sharp_q4` | `Balanced`, `High detail` |
| `kandinsky_imagesr_2` (when merged) | `…_bf16`, `…_q8` | `Full detail`, `Compact` |
| edit families, WindowSeat | by `quantization` | `editVariantName`, no new field |

Wording rule for `variant`: `Small`, `Medium`, `Large` where the model's own name carries S, M
or L; otherwise `Compact`, `Balanced`, `High detail`, `Full detail`, the words the edit rows
already use. The technical name (`FP8`, `Q4_K_M`) stays in the `.tech` tag.

`relative_time` is measured, not judged (task M0): each tiled model runs once on the prepared
picture of its recipe at 2 MP or more on two reference devices (an Apple silicon GPU through
Metal, an NVIDIA GPU through CUDA), the engine's own speed table gives the seconds per
megapixel, and the value is the geometric mean of the two ratios to Real-ESRGAN ×4, to two
significant figures. The generator already runs each model in a worker with its own speed table
(`Worker.__init__`, `LOCALSR_SPEED_TABLE`), so this is a `--measure` mode of it. A pytest holds
every `MODEL_CATALOG` entry with a megapixel speed to a `relative_time` above 0.

## 2. Examples

### What each kind shows

"Detail" is a 624 × 390 px part of the result, shown at one file pixel per device pixel
(312 × 195 CSS px on a 2× display). "Whole" is the whole picture reduced to fit 624 × 390.

| Kind | Models | Before | After | Views |
| --- | --- | --- | --- | --- |
| Photo upscaler, 4× | every 4× photo upscaler | 156 × 98 px of a phone photo reduced to 1000 px wide, enlarged 4× with bicubic | the same part enlarged by the model | detail |
| Photo upscaler, 2× | Real-ESRGAN ×2 | 312 × 195 px around the same point, enlarged 2× with bicubic | by the model | detail |
| Specialists | DAT2 ×4 BHI Real · DAT2 ×4 RealWebPhoto v4 | a street sign at 400 px wide · the phone photo with noise and JPEG damage added | by the model | detail |
| Illustration upscaler | the three illustration models | line art on white at 300 px wide, enlarged 4× with bicubic | by the model | detail |
| Face model | HAT-S ×4 Face, HAT-L ×4 Face | a small face, enlarged 4× with bicubic | its upscaler with the face model at fidelity 0.7 | detail |
| Noise | the three denoisers | a camera JPEG at ISO 12800, reduced to half its width | the fix | detail |
| JPEG | FBCNN Color | a street sign at 1000 px wide, saved at JPEG quality 20 | the fix | detail |
| Blur | NAFNet GoPro Deblur | a street sign with real camera shake, at 1300 px wide | the fix | detail |
| Colour | DDColor | a black-and-white film scan | the fix | whole, detail |
| Remove background | BiRefNet | an animal with fur against plants | the cut-out on the checkered background | whole, detail (the fur's edge) |
| Dust & scratches | MI-GAN | a street photo with light marks we drew | the marks filled | detail |
| Low light | HVI-CIDNet | a dark photo | Low light at 50 % | whole, detail |
| Reflections (when merged) | WindowSeat Q2, Q3, Q4 | a photo through a shop window | the step | whole, detail |
| Video model | SeedVR2-3B, its FP8, FlashVSR | the middle frame of a 13-frame clip at 480 × 270, enlarged 4× with bicubic | the same frame of the model's 1080p result | detail |
| Frame interpolation | RIFE 4.26 | two neighbouring frames laid over each other | the frame made between them | detail |
| Edit model | every quantization of every family | the black-and-white photo | the `Colour` prompt, 768 px, seed 42, the model's own steps | whole |
| Speed add-on | Lightning 4-step | the same photo | the same edit with Qwen Image Edit 2511 Q4_K_M in 4 steps | whole |
| Kandinsky ImageSR (when merged) | Q8, BF16 | as the 4× photo upscalers | by the model | detail |
| Audio | DeepFilterNet3, DPDFNet | none | none | none |

A model with a whole view opens on it. Its detail is one click away (`Detail`).

### One source per group

The recipes (`scripts/model_examples/recipes.json`) already give one source and one crop to
every model a recipe matches. What the example pane relies on:

| Group | Shares before file, size and crop |
| --- | --- |
| The 4× photo upscalers (`photo-upscale`) | all of them, and Kandinsky (`before_name: "photo-upscale"`) |
| The illustration upscalers | all three |
| The denoisers | all three |
| A family (`hat`, `localsr_photo`, `seedvr2_3b`, `seedvr2_7b`, each edit family, WindowSeat) | all members: `--check` fails otherwise |
| The Lightning add-on and the model it ran with | both: `edit-speed` gets `before_name: "edit"` |
| The Colour fix and the edit models | the same source photo; the crops differ and need not match |

The two DAT2 specialists use their own sources on purpose: a picture of what each is for.

### The control

`ModelExample.svelte` today: the frame, `Before | After` as a radio group, press and hold for
Before, a caption at the right. New, in the same component:

```
 two states                     three states                  with a whole view
┌──────────────────────────┐   ┌──────────────────────────┐   ┌──────────────────────────┐
│                          │   │                          │   │                          │
└──────────────────────────┘   └──────────────────────────┘   └──────────────────────────┘
[ Before ][● After ]           [ Before ][● Small ][ Large ]  [ Before ][● After ] [● Whole ][ Detail ]
Example · Noise   About this…  Example · 4×     About this…   Example · Colour  About this…
```

- **The switch** (`.seg-inline.example-switch`, radio group `Example picture`). Two segments as
  today. A third appears when the model has a partner whose example has the same before file,
  width, height and view:
  - in a family: the family's largest member that has such an example; for the largest itself,
    the smallest. The second segment is then named after the shown model's `variant`, the
    third after the partner's. If both names are the same (`Compact` for Q2_K and Q3_K_S), both
    use the technical tag.
  - for a speed add-on: the model it was made with (`made.base_model_id`). Segments
    `4 steps` and `40 steps`, from `default_steps` of the two.
  - nowhere else.
- **The view switch**, a second `.seg-inline` at the right end of the same line, radio group
  `View`, segments `Whole` and `Detail`, only when the entry has a `whole` pair. It wraps under
  the first switch when the line is too narrow.
- **Press and hold** on the picture shows Before in every state, as today.
- **The picture.** A detail is never scaled (`.example-frame img`, `styles.css:3888-3898`,
  unchanged). A whole picture is fitted: `object-fit: contain` at every pixel density, centred
  on `--recess`. An after picture with transparency lies on the viewer's checkered background
  (`--well-checker`, `styles.css:1611-1614`), in both views.
- **State kept.** The chosen segment and view stay while another model is selected, so a click
  on a neighbouring row flips the picture in place. If the new example has no third segment or
  no whole view, the switch falls back to `After` and to the entry's own view.
- **The line below**: the caption at the left (it was at the right of the switch), the
  `About this picture` button at the right (`.link-button`, `aria-expanded`).

### About this picture

Opens a `dl.kv` under the caption line; closed by default, open or closed for the session.

```
 Picture     Clothes line in use, Nowa Huta
             Mateusz Konieczny · CC0-1.0 · Source ↗
 Made with   LocalSR 0.7.0 · 4× · HAT-S ×4
 Prepared    reduced to 1000 × 750 px by us;
             before enlarged 4× with bicubic for display
 Shown       a detail, one picture pixel per screen pixel
 Also for    10 other models use this picture
 Nothing was retouched, and no result was picked from several tries.
```

- `Source ↗` is a `.link-button`. The window sends the source's id, not a URL: a new host
  command opens the page pinned for that id in `scripts/model_examples/sources.json`, as
  `openSource(modelId)` does for a model (`:1380-1390`).
- `Prepared` lists `made.notes`. It is left out when there are none.
- `Prompt` (edit kinds only) holds the whole prompt text, between `Made with` and `Prepared`.
- `Also for` shows when other examples use the same before file; it is left out otherwise.
- On a 1× display a detail's `Shown` reads `the middle of a detail at full size`.

### No example yet

`exampleChoice` (`src/lib/examples.ts`) today: the model's own, else its fix's, else none. New
order, for any catalog model (classic, video, interpolation, edit, add-on):

1. its own example;
2. a family member's, the nearest in download size (the caption names it);
3. for a fix model, the fix's first example (as today);
4. none: no frame, no switch, no placeholder; the description follows the title.

The first example of a fix in the manifest is the Quick default's, because the manifest is in
catalog order (`write_manifest`).

`python scripts/make_model_examples.py --check` already fails for a model whose recipe has
status `run` and no example. For `heavy` and `no-download` recipes a missing example is allowed
in the tree and listed by `--list`; the 0.7.0 release checklist names each one that is still
missing.

### Files, sizes, budget

`src/assets/examples/`, bundled by Vite, WebP, no metadata.

| | Value |
| --- | --- |
| Detail | 624 × 390, quality 88 |
| Whole | fitted into 624 × 390 without enlarging, quality 82 |
| One file | at most 200,000 bytes |
| The folder | at most 8,000,000 bytes; `--check` and the vitest add it up |
| File names | before: `<recipe id or before_name>[-x<scale>]-before.webp`, shared by the recipe's models; after: `<model id with hyphens>-after.webp`; whole: `<…>-whole-before.webp`, `<…>-whole-after.webp` (as the generator names them) |

Expected for today's catalogs with Kandinsky and WindowSeat: 44 examples, about 75 files,
about 4.5 MB.

### The manifest

`src/assets/examples/examples.json`, a list in catalog order, one entry per model. The
generator's format, with the three `made` additions:

```json
{
  "id": "hat_s_x4",
  "kind": "upscale",
  "model_id": "hat_s_x4",
  "view": "detail",
  "before": "photo-upscale-x4-before.webp",
  "after": "hat-s-x4-after.webp",
  "width": 624,
  "height": 390,
  "crop": { "x": 1408, "y": 1561, "width": 624, "height": 390 },
  "alt": "Example: a photo enlarged 4 times by HAT-S ×4, before and after",
  "source": {
    "id": "clothes-line",
    "title": "Clothes line in use, Nowa Huta",
    "author": "Mateusz Konieczny",
    "url": "https://commons.wikimedia.org/wiki/File:Clothes_line_in_use,_Nowa_Huta.jpg",
    "licence": "CC0-1.0"
  },
  "made": {
    "app": "0.7.0",
    "settings": "4× · HAT-S ×4",
    "notes": ["reduced to 1000 × 750 px by us", "before enlarged 4× with bicubic for display"],
    "device": "Apple M1 Pro (mps)",
    "seconds": 8.7
  }
}
```

| Field | Rule |
| --- | --- |
| `id` | equal to `model_id` |
| `kind` | `upscale`, `fix`, `face`, `step`, `video`, `interpolate`, `edit` |
| `fix` | with `kind: "fix"`: `noise`, `jpeg`, `blur`, `colour` |
| `step` | with `kind: "step"`: the step id (`remove_background`, `repair`, `lowlight`, `dereflect`) |
| `view` | what `before` and `after` show: `detail` or `whole` |
| `width`, `height` | of `before` and `after`, which are the same size |
| `crop` | the shown part in pixels of the source file |
| `whole` | optional: `before`, `after`, `width`, `height` of the whole picture, reduced |
| `alt` | one sentence, names the model |
| `source` | `id` (in `sources.json`), `title`, `author`, `url` (https), `licence` |
| `made.app` | the LocalSR version that made it |
| `made.settings` | what the job was, in the plan line's words, without notes |
| `made.notes` | **new**: what we did to the source and for display, one entry each; may be empty |
| `made.prompt_title`, `made.prompt` | **new**, `kind: "edit"` only: `Colour` and the full prompt text |
| `made.base_model_id` | **new**, speed add-ons only: the edit model the example ran with |
| `made.device`, `made.seconds` | kept for our records; not shown (a detail runs on a crop, so its seconds say nothing about a photo) |

### The generator: adopted, with seven changes

`scripts/make_model_examples.py` and `scripts/model_examples/` are adopted as they are:
recipes matched by catalog fields, pinned sources with SHA-256, jobs through a real worker,
`--list`, `--check`, `--only`, the file names, `view`, `crop`, `whole`, `source`, `made`.
What must change:

1. **`made.notes`.** `display_settings` (`:1091-1126`) appends the notes in brackets to
   `made.settings`. Write them as the list `made.notes` and leave `made.settings` without the
   bracket.
2. **`made.prompt_title`, `made.prompt`, `made.base_model_id`** for `job.type == "edit"`, from
   the recipe's `prompt_title`, `prompt` and `base_model`.
3. **`edit-speed` shares the before file**: add `"before_name": "edit"` to that recipe, as
   `kandinsky-imagesr` has `"before_name": "photo-upscale"`.
4. **Output settings** in `recipes.json`: `"quality"` becomes `{"detail": 88, "whole": 82}`;
   `"budget_bytes": 8000000`; `"max_file_bytes": 200000`. `save_webp` takes the quality of the
   view it writes.
5. **`--check` holds families together**: every catalog model with a `family` (and an add-on
   with its `made.base_model_id`) that has an example has the same `before`, `width`, `height`
   and `view` as the other members that have one. It also requires `made.notes` to be a list,
   and the three edit fields on `kind: "edit"`.
6. **The eight older entries are made again** in the new format (`--check` reports them today:
   `missing width, height`). Their ids become model ids, so
   `src-tauri/resources/workflows.json` changes with them: `photo-quick` →
   `localsr_quick_x4_v1`, `noise` → `denoise_realplksr_1x`, `art-quick` →
   `realesrgan_x4plus_anime_6b`, `jpeg` → `fbcnn_color`. A vitest holds every workflow's
   `example` to an id in the manifest; today a wrong id only makes the card's picture vanish
   (`RecipesLibrary.svelte:135`).
7. **`--measure`** (task M0): runs each tiled model on its recipe's whole prepared picture and
   prints model id, megapixels, seconds per megapixel from the worker's speed table and the
   ratio to `realesrgan_x4plus`. It writes no file; the values are typed into the catalog.

Not asked of the generator: an `against` field (the pane works the partner out from the catalog
and the manifest), a loop for video, a third picture for interpolation.

## Copy

### Rows and list heads

| Where | String |
| --- | --- |
| Time, measured | `≈ 12 s` over `measured here` |
| Time, estimate | `≈ 25 s` over `estimate` |
| Time, video and interpolation | `≈ 1.4 s` over `per frame` |
| Time, edit | `≈ 4 min` over `per edit` |
| Under one second | `under 1 s` |
| Read aloud (visually hidden, in place of `≈` and with the job) | `about 12 seconds for a 1 MP photo, measured here` · `about 25 seconds for a 1 MP photo, estimate` · `about 1.4 seconds per frame` · `about 4 minutes per edit` |
| List head, photos | `Times for a 1 MP photo` |
| List head, illustration | `Times for a 1 MP picture` |
| List head, fixes | `Times for a 12 MP photo` |
| List head, job with a photo | `sorted by quality · times for this photo` |

### Details

| Where | String |
| --- | --- |
| Fact label | `Time here` |
| Fact, second line | `1 MP photo to 16 MP` · `1 MP photo to 4 MP` · `12 MP photo` · `this photo, 4000 × 3000` · `per frame · 480 × 270 to 1080p` · `per frame made · 960 × 540` · `per edit · 768 px, 40 steps` |
| Fact, no time | `No time yet` |
| Fact label | `Memory` (was `Memory while running`) |
| Fact value | `about 2 GB of 16 GB` · without a total `about 2 GB` · not estimated `Not estimated` (as today) |
| Basis, measured in jobs | `Measured in your own jobs on {device}.` |
| Basis, measured by the Benchmark | `Measured by the Benchmark on {device}.` |
| Basis, estimate | `Estimate, from how fast {anchor model} ran on {device}. One job with this model replaces it.` |
| Basis, none, image models | `No time yet. It appears after one job with this model, or after the Benchmark in Settings.` |
| Basis, none, video and edit | `No time yet. It appears after two jobs with this model.` |
| Basis, DDColor | `Measured in your own jobs on {device}. The time does not depend on the photo's size.` |
| Basis, Lightning, both measured | `With it ≈ 25 s, without ≈ 4 min, for a 768 px edit on {device}.` |
| Heading | `Sizes of this model` |
| Line | `Small` `HAT-S ×4` `81 MB` `≈ 25 s` · bundle: `Compact` `Q2_K` `11.6 GB` `needs 16 GB` |
| Line, fit in place of time | `Heavy here` · `Too heavy` · `Unavailable` |
| Line, read aloud | `Small, HAT-S ×4, 81 MB, about 25 seconds, shown` · `Large, HAT-L ×4, 166 MB, heavy here` |

`{device}` is the name the fit line uses (`Apple M1 Pro`, `Neural Engine`, `NVIDIA RTX …`).

### The example

| Where | String |
| --- | --- |
| Switch, group name | `Example picture` (as today) |
| Segments | `Before`, `After` · in a family `Before`, `{variant}`, `{partner's variant}` · add-on `Before`, `4 steps`, `40 steps` |
| View switch, group name | `View` |
| View segments | `Whole`, `Detail` |
| Caption, own | `Example · 4×` · `Example · Noise` · `Example · Faces` · `Example · Remove background` · `Example · Dust & scratches` · `Example · Low light` · `Example · Reflections` · `Example · one video frame` · `Example · Frame interpolation` · `Example · “Colour” prompt` |
| Caption, the fix's example (as today) | `Example of the Noise fix, made with RealPLKSR Denoise` |
| Caption, a family member's | `Example made with {name}` (`Example made with Balanced · Q4_K_M`) |
| Button | `About this picture` |
| `Picture` | `{title}` · second line `{author} · {licence} ·` `Source ↗` |
| `Made with` | `LocalSR {app} · {settings}` |
| `Prompt` | the prompt text |
| `Prepared` | the notes, joined with `; ` |
| `Shown` | `a detail, one picture pixel per screen pixel` · on a 1× display `the middle of a detail at full size` · `the whole picture, reduced` |
| `Also for` | `1 other model uses this picture` · `{n} other models use this picture` |
| Last line | `Nothing was retouched, and no result was picked from several tries.` |
| `Source ↗` failed | `The page could not be opened: {error}` (`role="status"`, under the list) |
| `alt` | from the manifest; with the third segment shown: `{alt of the partner's example}` |

Strings that go: the visually hidden `Quality: n out of 4` and `Speed: n out of 4`, the labels
`Quality` and `Speed` in rows, the fact `Speed` with `Fast`, `Medium`, `Slow`.

## States

| State | Row | Details |
| --- | --- | --- |
| Measured | time, `measured here` | time, job, `Measured in your own jobs on …` |
| Estimate | time, `estimate` | time, job, `Estimate, from how fast … ran on …` |
| No time | empty cell | `No time yet`, the sentence how one appears |
| No row of the list has a time | empty cells, empty list head | as above |
| Too heavy here | empty cell; the pill `Too heavy` | `No time yet` is not shown; the fit line says why |
| The model runs on another unit than the one chosen (CPU for DDColor on DirectML, Low light's device) | the time for the unit it runs on | the basis names that unit, as the fit line does |
| A job is running | the last answer stays | the same; it is asked again when the job ends |
| Engine without `model_speeds`, or the request fails | times from the Benchmark only | the same; no error text |
| Opened from a job with several photos selected | times for the first selected photo | second line `this photo, W × H` |
| Family with one member, or no family | | no `Sizes of this model` |
| Example: own | | frame, switch, caption |
| Example: partner present | | third segment |
| Example: partner has no example or another before file | | two segments |
| Example: whole and detail | | opens on `Whole` |
| Example: borrowed from a family member or a fix | | `Example made with …`; no third segment |
| Example: none | | no frame; the description follows the title |
| Example file missing from the bundle (`exampleUrl` returns `''`) | | as none; `--check` and the vitest catch it before release |
| `About this picture` open | | the list under the caption; stays open for the session |

## Keyboard and accessibility

- A row is one `button`; its name is its text. The time cell's `≈` is `aria-hidden`, and a
  visually hidden span carries the spoken form with the job (see Copy), because the list head
  is not part of the row's name. An empty time cell adds nothing to the name.
- The basis is text, not colour: `measured here` and `estimate` have the same colour.
- `Sizes of this model` is a `ul` labelled by its heading; each line is a `button`; the shown
  model's has `aria-current="true"`. Tab reaches each line; Enter and Space select.
- The example's switches are radio groups with a roving tab stop: Left and Right move through
  two or three segments and stop at the ends (today's `arrows` handles two;
  `ModelExample.svelte:13-23`). Tab order: switch, view switch, `About this picture`, `Source ↗`.
- Press and hold is a pointer shortcut only; `Before` is always reachable by the switch.
- `About this picture` has `aria-expanded` and `aria-controls`; the list is a `dl`.
- `alt` follows the shown picture's entry: the partner's sentence while the third segment is
  on. The alt does not change between Before and After, as today.
- Contrast: the time, the basis, the list head and `.time-basis` are at least 4.5 : 1 on a
  plain and on a selected row in every theme (`layout.e2e.ts:678-692` checks `.meter` today
  and checks `.row .time span` instead).
- Targets: the segments stay 26 px high (`.example-switch button`); `About this picture`,
  `Source ↗` and the size lines are at least 24 px high.
- Reduced motion: nothing here moves. Forced colours: the shown size's dot is drawn with
  `CanvasText`.

## Engine and host contract

Additive; nothing existing changes.

| | |
| --- | --- |
| Engine feature | `model_speeds` |
| Request | `model_speeds_request` `{ request_id, device, precision, neural_engine }`, the three values the next job would carry |
| Answer | `model_speeds` `{ request_id, speeds: [{ model_id, unit: "megapixel" \| "run", seconds, backend, updated }] }`: the speed table's entries for that request (`SpeedTable`, entries whose `request` matches and whose subject is a single catalog model id; a `model+face` subject is left out) |
| Host command | `model_speeds(device)` → the worker's answer, plus `runs: [{ model_id, unit: "frame" \| "edit", seconds, detail }]` from the job table: for each video, interpolation and edit model, the typical seconds per unit of its newest workload on that device with two finished runs; `detail` holds the input size, the output size or the edit size and steps, and `speed` for edits |
| Host command | `open_example_source(source_id)` → opens the page of that id; the ids and pages are compiled in from `scripts/model_examples/sources.json` |
| Snapshot | nothing new; the Benchmark anchor is read from `latest_benchmark.device_results` |

An engine without the feature gets no request; the host then answers with `speeds: []`.

## Components and files

| File | Change |
| --- | --- |
| `src/lib/modelTime.ts` (new) | `modelTime`, `referenceFor(group, model, jobPhoto)`, the anchor rule, `timeBasisText` |
| `src/lib/format.ts` | `formatRoughDuration` |
| `src/lib/examples.ts` | types for `made.notes`, `prompt_title`, `prompt`, `base_model_id`; `exampleChoice` for any catalog model with the new order; `examplePartner(model, catalog)`; captions for video, edit and borrowed family examples; `sharedCount(example)` |
| `src/lib/families.ts` (new) | `familyOf(model, snapshot)`: members in size order with variant name, tag, download, need |
| `src/ModelExample.svelte` | third segment, view switch, caption line, `About this picture`, contain for whole views, checkered background |
| `src/ModelSizes.svelte` (new) | `Sizes of this model` |
| `src/ModelLibrary.svelte` | time cell in the four row kinds; `meters` (`:803-821`) and `speedLabel` removed; list heads; title block; facts; basis line; example in the video, interpolation and edit panes; `jobPhoto` prop; the speeds request |
| `src/RecipesLibrary.svelte` | the workflow card passes no partner; ids from the changed `workflows.json` |
| `src/App.svelte` | passes `jobPhoto`; wires `model_speeds` and `open_example_source` |
| `src/lib/api.ts`, `src/lib/types.ts` | the two commands; `family`, `variant`, `relative_time` |
| `src/styles.css` | `.row` columns; `.row .time`; `.time-basis`; `.sizes`; the example's second line and view switch; `.meters`, `.meter`, `.dots` removed (`--meter-dot-fill` stays, `styles.css:1287` uses it) |
| `src-tauri/src/types.rs`, `commands.rs`, `database.rs`, `lib.rs` | catalog fields; `model_speeds`; `open_example_source` |
| `src/localsr/core/model_catalog.py`, `scripts/export_desktop_catalog.py`, `src-tauri/resources/model-catalog.json` | the three fields, the `role` and `summary` texts |
| `src/localsr/worker/server.py`, `messages.py`, `request_validation.py`, both schemas, `protocol/README.md` | `model_speeds_request` |
| `scripts/make_model_examples.py`, `scripts/model_examples/recipes.json`, `tests/test_model_examples.py` | the seven changes |
| `src-tauri/resources/workflows.json` | the four example ids |
| `e2e/fake-host.ts` | `model_speeds` with a measured, an estimated and an unknown model; `open_example_source` |
| `CHANGELOG.md`, `THIRD_PARTY_NOTICES.md` | 0.7.0 entry; the sources of the examples with author and licence |

## Implementation checklist

### Tasks

**US** tasks are done by us. **ENGINE** tasks touch the worker or the host and end with
`./local-ci.sh rust` and `./local-ci.sh test-only` green. UI tasks run against the fake host.
Baselines wait for the last task of each track.

| # | Task | Touches | Needs | Done when |
| --- | --- | --- | --- | --- |
| G1 | The seven generator changes | `scripts/`, `tests/test_model_examples.py`, `workflows.json` | | pytest "model examples" passes; `--check` reports only missing examples. |
| G2 | **US.** Make the `run` examples on the Mac (23 models and RIFE), look at every pair on the contact sheet | `src/assets/examples/` | G1 | `--check` is clean for `run` recipes. |
| G3 | **US.** Make the `heavy` examples on the large GPU (3 video, 10 edit; Kandinsky and WindowSeat when merged) and the two face examples where the checkpoints are | `src/assets/examples/` | G1 | `--list` shows `made` for each, or the release checklist names what is missing. |
| C1 | Catalog: `family`, `variant`, `relative_time` (0), export, host and window types | catalog files, `types.rs`, `types.ts` | | pytest and host tests "catalog fields" pass. |
| M0 | **US.** `--measure` on the two reference devices; type `relative_time` in; check the descriptions' speed sentences | `model_catalog.py` | G1, C1 | pytest "relative_time" passes; a note of the two ratios per model. |
| R0 | **US.** Confirm each `role` line against its example; write them in | `model_catalog.py` | G2 | The table in "The `role` line" is confirmed or changed in writing. |
| T1 | **ENGINE.** `model_speeds_request` in the worker, feature `model_speeds` | worker files, schemas | | pytest "model speeds" passes. |
| T2 | **ENGINE.** Host: `model_speeds` with `runs`, `open_example_source` | `commands.rs`, `database.rs`, `lib.rs` | T1 | Host tests "model speeds" pass. |
| T3 | `lib/modelTime.ts`, `formatRoughDuration`, fake host | the files and their tests | C1 | vitest "modelTime" passes. |
| T4 | Rows: time cell, list heads, `meters` removed | `ModelLibrary.svelte`, `styles.css`, `App.svelte` | T3 | vitest "Library rows" passes. |
| T5 | Details: title block, facts, basis line | `ModelLibrary.svelte`, `styles.css` | T3 | vitest "Library details" passes. |
| F1 | `lib/families.ts`, `ModelSizes.svelte` in the four panes | the files, `ModelLibrary.svelte` | C1, T3 | vitest "Sizes" passes. |
| X1 | `lib/examples.ts`: any model, new order, partner, captions | the file and its test | G1 | vitest "examples" passes. |
| X2 | `ModelExample.svelte`: third segment, view switch, caption line, About | the file, `styles.css` | X1 | vitest "ModelExample" passes. |
| X3 | The example in the video, interpolation and edit panes; `Source ↗` | `ModelLibrary.svelte`, `App.svelte`, `api.ts` | X2, T2 | vitest "Examples in every pane" passes. |
| E1 | e2e and baselines | `e2e/` | T4, T5, F1, X3, G2 | e2e green on Chromium and WebKit at 1024 and 1440. |

### pytest

| Case | Expected |
| --- | --- |
| `--check` on the shipped folder | no problems for `run` recipes |
| a family whose members name two before files | a problem that names both |
| an edit example without `made.prompt` | a problem |
| `made.settings` holds a bracket | a problem (`made.notes` is the place) |
| a detail saved | quality 88; a whole view 82 |
| every workflow's `example` | an id in the manifest |
| every `MODEL_CATALOG` entry with `family` | has a `variant`, and its family has at least two members |
| every tiled `MODEL_CATALOG` entry (after M0) | `relative_time` above 0 |
| every `role` and `summary` | at most 40 characters, no full stop, none of `fast`, `slow`, `best`, `strongest`, `highest`, `download` |
| `model_speeds_request` with a table of three entries, one for another request, one `a+b` subject | one speed returned |
| the same with no table file | `speeds: []`, no error |

### Host (`cargo test`)

| Case | Expected |
| --- | --- |
| a catalog without the three fields | loads; defaults `""`, `""`, `0.0` |
| `model_speeds`, engine without the feature | `speeds: []`; `runs` still from the job table |
| `runs`: one finished edit of a model | not listed; two of the same workload: listed with their typical seconds |
| `runs`: jobs on another device | not listed |
| `open_example_source("clothes-line")` | opens the pinned page; an unknown id is refused |

### vitest

| Describe | Case | Expected |
| --- | --- | --- |
| modelTime | own table entry | measured; seconds = speed × megapixels of the reference |
| | Benchmark result for the same model and device | measured, basis Benchmark |
| | no entry; an anchor on the same backend; both `relative_time` set | estimate; the anchor with the nearest `relative_time`; own jobs before the Benchmark |
| | anchor on another backend, or `relative_time` 0 | none |
| | DDColor | seconds per run for every photo size |
| | 2× model | megapixels 4 for the 1 MP reference |
| | `jobPhoto` 4000 × 3000, 4× model | megapixels 192 |
| formatRoughDuration | 0.4, 4.4, 23, 58, 200, 4980 | `under 1 s`, `≈ 4 s`, `≈ 25 s`, `≈ 1 min`, `≈ 3 min`, `≈ 1 h 20 min` |
| Library rows | photos list with one measured, one estimated, one unknown | the three cells as in Copy; the head reads `Times for a 1 MP photo` |
| | no speeds at all | no head text, empty cells, no `Quality` or `Speed` text anywhere |
| | a too-heavy model with a speed | empty cell |
| | a row's accessible name | holds `about 12 seconds for a 1 MP photo, measured here` |
| | video row with a measured run | `≈ 1.4 s`, `per frame` (replaces `Quality: 3 out of 4`, `App.test.ts:2992-2995`) |
| Library details | estimate | `Time here` first; the basis names the anchor and the device |
| | no time | `No time yet` and the sentence |
| | `Memory` | `about 2 GB of 16 GB`; without a device total `about 2 GB` |
| | a long role | one line; the full text in `title` |
| Sizes | HAT-S selected | two lines, `Small` current; a click on `Large` selects HAT-L |
| | Qwen Q2_K on a 16 GB device | `Full detail` reads `Too heavy`; a click opens the hidden rows and selects it |
| | a model without a family | no heading |
| examples | every catalog model of the demo snapshot except audio | has an own or borrowed example, or its recipe is `heavy` or `no-download` |
| | partner of HAT-S, of HAT-L, of Lightning | HAT-L, HAT-S, the base model |
| | partner whose before file differs | none |
| | a quantization without its own example | the nearest member's, caption `Example made with …` |
| | budget | the folder is within `budget_bytes` (as today, `ModelLibrary.test.ts:375-399`) |
| ModelExample | three states | `Before`, `Small`, `Large`; Right moves through all three and stops |
| | whole and detail | opens on `Whole`; `Detail` swaps both files; `Before` holds in both |
| | selection changes to a model without a partner while the third segment is on | `After` |
| | `About this picture` | closed first; open: source, author, licence, settings, notes; `Prompt` only for edits |
| | a transparent after | the frame has the checkered background |
| Examples in every pane | SeedVR2-3B, RIFE, Qwen Q4_K_M, Lightning selected | each shows its picture and caption; Lightning has `4 steps` and `40 steps` |
| | DeepFilterNet3 | no picture |
| Workflows | the four cards | each shows its example |

### e2e (Playwright)

| File | Case | Expected |
| --- | --- | --- |
| `screens.e2e.ts` | the photos list with the fake host's speeds | times in the middle column; no `.meter` |
| | click HAT-S, then HAT-L | the example frame's box is the same (± 0 px) for both |
| | DDColor: `Detail`, `Whole`, hold | the picture swaps; nothing in the details pane is cut at 1024 × 700 |
| | `About this picture`, then `Source ↗` | the fake host records `open_example_source` with the id |
| `video-engines.e2e.ts:61-65` | FlashVSR and SeedVR2 rows | the time cell, or an empty cell; the `Quality: n out of 4` checks go |
| `layout.e2e.ts:678-692` | labels on a selected row | `.row .time span` and `.row .time b` at 4.5 : 1 in place of `.meter` |
| `keyboard.e2e.ts` | Tab through the details of HAT-S | switch, `About this picture`, the two size lines, then the license link |
| `layout.e2e.ts` | the library at 1024 and 1440 with the longest role | no row's text overlaps the time cell |

### `@visual` baselines

Changed (all four projects: Chromium and WebKit at 1024 and 1440):

| Shot | Why |
| --- | --- |
| `library-downloads` (`screens.e2e.ts:341`) | the photo rows lose the dots and gain the time cell; the details gain the example's second line and the new facts |
| `library-edit-lightning` (`:412`) | the Lightning pane gains its example with three segments, `Time here` and `Sizes of this model` for the family's rows |
| `recipes-workflow-card` (`:440`) | the example's caption moves under the switch |

Not changed: `panel-plan-sheet-mac`, `panel-plan-sheet-windows`, `patch-two-models`, the theme
shots (none shows the library).

New:

| Shot | Shows |
| --- | --- |
| `library-photo-times` | the photos list: measured, estimate, none; HAT-S selected with three segments and `Sizes of this model` |
| `library-no-times` | the same list with no speeds: empty cells, empty head |
| `library-example-whole` | DDColor selected, `Whole`, `About this picture` open |
| `library-example-cutout` | BiRefNet selected under Installed: the checkered background |
| `library-video-example` | SeedVR2-3B selected: the still, `Sizes of this model` with FP8 |
| `library-edit-sizes` | Qwen Balanced selected: the picture, six sizes, one `Too heavy` |

## Later

Not built now and not specified here: a short loop for video models and three frames to step
through for interpolation; a before and after sound clip for audio models; a face example
with a segment for "without the face model"; a second example per edit family when another
prompt passes; examples downloaded with a newer catalog; `relative_time` per backend;
replacing `time_factor` by the measured values; sorting a list by time.

## What may not work as drawn

- **Estimates across models.** The ratio between two models is not the same on every backend.
  M0 measures it on two; if the two ratios of a model differ by more than a factor of two, that
  model keeps `relative_time` 0 and gets no estimate. If that is most models, estimates are
  dropped and only measured times ship. Rows and details already have that state.
- **Anchors on a Mac.** LocalSR Photo S and M run on the Neural Engine, most other models on
  the Apple GPU. A Mac that has only run Quick and Best has no anchor for the GPU models until
  the Benchmark has measured the GPU or one GPU model has run. Their cells stay empty until
  then; that is the "no time" state, not a fault.
- **Kandinsky's scale.** Its catalog entry has no `native_scale`, so `example_scale` (`:1143`)
  gives 1 and the before file would not be the 4× upscalers'. When it merges, its recipe names
  the scale it runs at.
- **The speed table learns from tiled work only.** A step that reports no tiles (BiRefNet,
  MI-GAN) may never get an entry; those models then show `No time yet` for good. If so, their
  basis sentence is left out in T5.
- **WebP and line art.** Lossy WebP halves the colour resolution; red lines on white can
  fringe. G2 looks at the illustration pairs at 200 %. If they fringe, that recipe is saved
  lossless (the budget has room) with a `"lossless": true` key in the recipe.
- **Quantizations nobody can run.** Qwen Q8_0 needs 48 GB of unified or 24 GB of GPU memory.
  Without a machine for it, its example is borrowed from the largest size we can run, and the
  caption says so.
- **Mage-Flow-Edit-Turbo and the Colour prompt.** The prompt was tested on two families only.
  The rule stands: the first result is the example. If it is poor, the picture shows what the
  model does with that prompt.
- **The title block.** One-line names with an ellipsis cut `RealPLKSR ×4 NomosWebPhoto` at
  about 1024 px only if the `Labs` pill is beside it; no such model has both today.
- **1× displays.** A whole view is scaled there and a detail is the middle part; on Windows at
  125 % and 150 % the browser scales the detail slightly, as it does today.

## Open questions

1. **A face in the bundle.** The face examples need a portrait of a recognisable person
   (`Fishmonger smiling`, CC0). CC0 settles the copyright, not the person's own rights. Ship
   it, use a public-domain portrait of someone long dead, or leave the two face models without
   an example?
2. **Face checkpoints with unresolved rights.** Their examples are made with weights LocalSR
   does not distribute (`Checkpoint rights unverified`). Is a picture made with them fine in
   the app?
3. **Sizes we cannot run.** For Qwen Q5, Q6 and Q8 (and SeedVR2-3B FP16 if no machine holds
   it): is a borrowed example with `Example made with Balanced · Q4_K_M` acceptable for 0.7.0,
   or do these need their own pictures from rented hardware first?
