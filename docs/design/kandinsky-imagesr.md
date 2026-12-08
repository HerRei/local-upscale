# Kandinsky ImageSR 2.0

Build spec for LocalSR 0.7.0, on `w/070-kandinsky` (from `rc/0.7.0`). It follows the layout,
copy rules and components of `docs/design/enhance-panel.md`, the model rules of
`docs/design/video-models-in-model-picker.md` and `docs/design/size-decides.md`, and the format
of `docs/design/low-light.md`. Paths are relative to `desktop/` unless they start with `docs/`,
`src/localsr/`, `tests/` or `scripts/`. Line numbers are those of the working tree on
2026-11-29 (`c4e30423` plus the engine task's uncommitted changes); every reference also names
its function or its text. Layout notation as in `enhance-panel.md`: 340 px, 16 px padding.

One model: **Kandinsky ImageSR 2.0** (Kandinsky Lab), a Labs upscale model for photos. It
redraws a photo in one step, without a prompt: at the same size, or enlarged 2× or 4×. It is
chosen in the Model library like every other upscaler and has one control of its own,
**Creativity**, a number from 0 to 8.

The engine task works in this worktree in parallel. What it has built is read from its
uncommitted files and not specified again here:

| | Built by the engine task |
| --- | --- |
| Catalog | `catalog.photo_models` (schema 4), typed `CatalogVideoModel`: `kandinsky_imagesr_2_q8` (`Kandinsky ImageSR 2.0 Q8 — Labs`) and `kandinsky_imagesr_2_bf16` (`… BF16 — Labs`), family `kandinsky_imagesr_2`, `engine_kind` `kandinsky_sr`, `scales` 1, 2, 4, `parameters` `["creativity"]`, `quantized`, `licenses` per part, dots 4 and 0 |
| Feature | `image_kandinsky_sr`, listed when the engine's runtime can load the model |
| Parameter | `creativity` on the `upscale` step (`steps.json`): a whole number, 0 to 8, default 4 |
| Settings, start | `UiSettings.primary_params` and `StartBatchInput.primary_params` (`lib/types.ts`, `lib/startInput.ts`); the host keeps only what the chosen model declares (`keep_declared_primary_params`, `src-tauri/src/commands.rs`) |
| Plan | a primary stage `kind: 'upscale'` with `photoModel` in both planners (`resolvePlan`, `lib/plan.ts`; `resolve_plan`, `src-tauri/src/job_plan.rs`), counted by `pendingDownloads` |
| Same size | Upscale at 1× runs the model's own ×1 mode (`photoModelRunsAt1x`, `plan.ts`; `photo_model_runs_at_1x`, `catalog.rs`); the file ends in `_enhanced` |
| Helpers | `lib/photoBundles.ts`: `photoModelsForJob`, `creativityOf`, `photoModelUnavailable`, the constants |
| Timing | a job is counted in the model's own tiles, and `creativity`, tile size and halo are no part of the key (`work_profile`, `src-tauri/src/queue_timing.rs`) |
| Download | both variants are bundles that share the VAE file (`downloads.rs`) |

Given to this spec (catalog and `docs/models/kandinsky-imagesr.md`, not run again for it):

| | Q8 | BF16 |
| --- | --- | --- |
| Download (`formatBytes` of the files) | `4.4 GB` | `8.1 GB` |
| Mac (`min_unified_memory_gb`) | 16 GB | 24 GB |
| NVIDIA, AMD (`min_vram_gb`) | 10 GB | 16 GB |
| CPU (peak plus 2 GB of memory) | about 10 GB | about 14 GB |
| Not on | DirectML, Intel XPU, OpenVINO | the same |

It works in tiles of 1024 output pixels that overlap by a quarter; the tile size is the
model's own. Every creativity level runs the same single step and costs the same time. 3× runs
the ×4 mode and is resized when saved. The preview patch runs the model on the square with
tiles of its own. No time has been measured by LocalSR yet (the Measurements section of the
model's doc is empty), so this spec prints none.

What exists and is not rebuilt: a hand-picked upscaler (`quality: 'custom'`, the model line's
`title`, `EnhancePanel.svelte:804-822`), a model with an engine of its own in the library with
its tag and reason (`videoRow`, `ModelLibrary.svelte:822-862`; the `selectedVideo` pane,
`:1445-1520`), a chosen model that cannot run here (`temporalUnavailableReason`,
`App.svelte:880`; the warning line, `EnhancePanel.svelte:1161-1162`), a value that opens a
popover with a slider (Low light, `FixList.svelte:415-476`; `Popover.svelte`; `.range-row`),
download on Start, the cost line, tile progress with a remaining time
(`lib/workerEvents.ts`), and the patch's `Update preview` button.

## Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Where | An upscale model of a photo, chosen with `Models…` and `Use for this job`. Not a Fix row, not an Edit model. | It makes the enlarged picture, which is the upscaler's job; the fixes, Dust & scratches, Low light and Backgr. keep their places around it. It takes no prompt, so it is not Edit. |
| Quick and Best | Never choose it, and it cannot be pinned to them. Chosen, neither segment is pressed. | As SeedVR2 and FlashVSR (`video-models-in-model-picker.md`, "Quick and Best stay frame-by-frame recipes"). Quick and Best hold what gives a clean, faithful result on every computer. |
| The board's `Detail: Faithful ▾` **(deviation)** | Not built. The control belongs to the model that has it and shows only while that model is chosen. | `enhance-panel.md` ("Later") puts a `Detail` select beside Quality once the catalog has a creative upscaler. That select would make a Labs model a choice of every job. See "Later". |
| Labs | `Labs` on the model line, on its rows and in its details; the list head says `Labs`. | One convention. New, measured on one Mac, and it invents detail. |
| Library | Under a second list head, `Generative · Labs`, after the upscalers in `For this job` and in `Upscale photos`. No group of its own in the rail. | As the video models sit under `Several frames at once · Labs`. The head tells the two kinds apart before a row is read. |
| SeedVR2 | Stays a video model. When it takes photos (`w/070-seedvr2`), its rows join this list; nothing here waits for it. | It is not in `photo_models` today. |
| Variants | Two rows, Q8 first, each with `Use for this job`. No automatic choice and no size switch on the panel. | Two rows are not worth a rule or a second control. The catalog calls Q8 "nearly the same result" at half the memory, so the first row is the one most computers can run, and a row that does not fit says what it needs. WindowSeat chooses a size by itself because its row is a tick; this model is picked from a list anyway. |
| Same size | With this model chosen, `Same` runs its ×1 mode: the photo is redrawn at its own size. Stored as `task: 'upscale'`, `output_scale: 1`. | The engine has it, and it is the model's own mode. The ticked fixes run before it as before any upscale, so Same size's rule "the last fix is the model" (`size-decides.md`) is not touched. |
| 3× | Offered. It runs ×4 and is resized. | As every 4× model at 3× (`size-decides.md`, Size tip). |
| Creativity: form | A number, 0 to 8, on a slider in a popover. No named stops. | The scale is the model's own, and what is written about it uses these numbers ("0 to 4 for faces"). Nine values do not fit three segments, and the right one depends on the photo. Low light already has a slider in a popover (`low-light.md`, "Value"). |
| Creativity: place | A line under the model line: `Creativity` left, the value right, as a Fix row has its value. The slider is in its popover. | The model line has no room for a second control at 340 px, and `Creativity` does not fit the 76 px label column (`Backgr.` was shortened for it). A bare `4` beside `2.0` in the name would read as a version. |
| Creativity: default | 4, the release's. | Given. It is the upper end of what is safe for faces; the popover says so. |
| Creativity: kept | Saved in `primary_params` and kept while another model is chosen. **(deviation)** A fix forgets its strength when it is unticked. | Built so by the engine task. Nothing changes unseen: the value shows whenever the model is chosen, and no other model receives it. |
| Download | With the first start that uses the model, or ahead in the library. | The rule of every model. |
| Cannot run here | The row carries a tag, the details the reason, `Use for this job` is off. Chosen all the same (a recipe, a changed device): one warning line in the foot, Start off. | As a video model (`video-models-in-model-picker.md`, "An unavailable video model cannot be taken"). |
| An engine without the feature | The rows are not listed. An installed variant is under `Installed`; a chosen one keeps its model line and the warning. | A row there could only say "not yet". It also keeps every existing library screenshot and count. |
| Time | The cost line shows a time once this computer has finished two runs with the same plan. No number in any text. | The existing rule (`typical_seconds_per_unit`, `queue_timing.rs`). LocalSR has measured none. |
| Preview patch | No new chip: the model's picture is the last chip, as for every upscaler. Under `Automatic` it waits for `Update preview` until this computer has timed the model; after that the 5 s rule decides. | An unknown time counts 0 and would load 4 to 8 GB by itself on the first look. A new creativity is a new run of the model, so nothing follows the slider. |
| Recipes | Saved with the model: the variant and its creativity. | A recipe already names its upscaler; a recipe stage already takes `params` (fix strength, `tools-wave.md`). |
| Workflows | None uses it. | `Recommended` holds what was run on test pictures and held. |
| Video | Not offered. | `photoModelsForJob` answers for photos only; the engine refuses it on video. |
| Plan sheet | Tile, Halo, Precision and Safe memory are not shown with this model. | It works in tiles of its own, as the video models do (`RunSettings.svelte:146`, `:191`). |
| Fixtures | The e2e `FEATURES` (`e2e/fixtures.ts:3`) stays. Three new scenarios list the feature. | No existing screenshot changes. |

## Layout

### Photo, the model chosen, not downloaded, a 16 GB graphics card

```
┌──────────────────────────────────────────────────────┐
│ Enhance                                    Recipes ▾ │
│ Task ?     [● Upscale & restore ][      Edit       ] │
├──────────────────────────────────────────────────────┤
│ YOUR PHOTO                        1600 × 1067 · JPEG │
│ Content ?  [● Photo           ][ Illustration      ] │
├──────────────────────────────────────────────────────┤
│ Fix ?                                                │
│ [ ] Dust & scratches                                 │
│ [ ] Low light                                   Labs │
│ [ ] Blur                                             │
│ [ ] JPEG artifacts                                   │
│ [✓] Noise                                     Full ▾ │
│ [ ] Colour                                           │
├──────────────────────────────────────────────────────┤
│ RESULT                                   6400 × 4268 │
│ Size ?     [ Same ][ 2× ][ 3× ][● 4× ]               │
│ Quality ?  [ Quick            ][ Best              ] │
│            Kandinsky ImageSR 2.0 Q8 · Labs   Models… │
│            Creativity                            4 ▾ │
│ Backgr. ?  [● Keep            ][ Remove            ] │
╞══════════════════════════════════════════════════════╡
│ Noise → Upscale 4×                                 ▸ │
│ Output     JPEG 98 · Desktop                       ▸ │
│                                 4.4 GB to download ? │
└──────────────────────────────────────────────────────┘
 status bar, unchanged:     [ Download 4.4 GB, then upscale ]
```

The `Creativity` line is a `.panel-row` with an empty label cell, as the model line above it
(`EnhancePanel.svelte:804-806`): the word left in the model line's type, the value right as a
`fix-value` button with the chevron. It shows only while the chosen model declares
`creativity`, and adds 30 px to the Result block then.

### The popover

230 px, as every row popover. Head, slider, one line of facts, one note, link:

```
│            Creativity                            4 ▾ │
│ Backgr. ?  [● Keep  ┌──────────────────────────────┐ │
╞═════════════════════│ Kandinsky ImageSR 2.0 Q8     │═╡
│ Noise → Upscale 4×  │ Creativity                 4 │ │
│ Output     JPEG 98 ·│ ━━━━━━━━━━━━━●────────────── │ │
│                     │ Labs · 4.4 GB download ·     │ │
                      │ needs 10 GB of GPU memory    │
                      │ 0 stays closest to the       │
                      │ photo. Higher levels add     │
                      │ finer detail, and more of it │
                      │ is made up. With faces, stay │
                      │ at 4 or below: at 8 it adds  │
                      │ wrinkles that are not there. │
                      │         See it on this photo │
                      └──────────────────────────────┘
```

It opens above the line when it would be cut off below, as every row popover
(`Popover.svelte`). The slider is the app's own: `.range-row` with `.range-head` (label left,
value right) and a native `<input type="range">`, 0 to 8 in steps of 1. No tick marks, no
number field. No new CSS beyond the line's own two rules (the word's colour, the value's
alignment), if the model line's do not already serve.

### Same size

```
│ RESULT                                   1600 × 1067 │
│ Size ?     [● Same ][ 2× ][ 3× ][ 4× ]               │
│ Quality ?  [ Quick            ][ Best              ] │
│            Kandinsky ImageSR 2.0 Q8 · Labs   Models… │
│            Creativity                            4 ▾ │
╞══════════════════════════════════════════════════════╡
│ Noise → Enhance                                    ▸ │
 status bar:                             [ Restore selected ]
```

Content stays enabled: the task is still Upscale.

### The chosen model cannot run here

```
│            Kandinsky ImageSR 2.0 BF16 · Labs Models… │
│            Creativity                            4   │
╞══════════════════════════════════════════════════════╡
│ ! Kandinsky ImageSR 2.0 BF16 needs 16 GB of GPU      │
│   memory. This GPU has 12 GB.                        │
│ Upscale 4×                                         ▸ │
 status bar:                         [ Upscale selected ]  (off)
```

### Model library, `For this job`, a photo, a 12 GB graphics card

```
 FOR THIS JOB                                          sorted by quality
 LocalSR Photo S          ●●○○ ●●●○   2 MB
   …
 GENERATIVE · LABS ?               add detail of their own · much slower
 Kandinsky ImageSR 2.0 Q8 — Labs            ●●●● ○○○○   4.4 GB
   One-step diffusion for photos, Q8                Not downloaded
   [Labs] [MIT · Apache-2.0] [Chosen]
 Kandinsky ImageSR 2.0 BF16 — Labs          ●●●● ○○○○   8.1 GB
   One-step diffusion for photos, BF16              Not downloaded
   [Labs] [MIT · Apache-2.0] [Needs 16 GB]
```

The rows are `videoRow`'s; the tag is a `pill bad`. The first head keeps its text.

## When it shows, and its states

`features` is `snapshot.engine?.features`; `bundles` is `snapshot.catalog.photo_models ?? []`;
`chosen` is `photoModel(snapshot, settings.selected_model_id)` while the task is `upscale`;
`reason` is `photoModelUnavailable(chosen, snapshot.engine, snapshot.capabilities,
settings.device_id)?.reason`.

| | Rows in the library | Model line and `Creativity` |
| --- | --- | --- |
| Shows when | a photo job (`context.task` is `upscale` or `denoise`, slot `primary` or `browse`), `features` has `image_kandinsky_sr` and `bundles` is not empty | `chosen` exists |
| Also | an installed variant is listed under `Installed`, whatever the engine lists | |
| Never | a video job; choosing a fix's model; Edit | a video; Edit; Same size without this model |
| Content `Illustration` | listed as for a photo | shown |
| Several files | | one model and one creativity for every photo of the start; each photo is a job of its own, never a batch (`image_batch.py`) |

| State | Panel | Foot, Start, patch |
| --- | --- | --- |
| Chosen, not downloaded | model line, `Creativity` `4`; the popover opens | cost line `4.4 GB to download`; Start `Download 4.4 GB, then upscale` (`then restore` at Same size); last patch chip `↓ 4×`, button `Download 4.4 GB and preview` |
| Downloading | the same | the status bar's download line; a second Start is refused with `Wait for the download to finish.` |
| Ready | the same | the patch offers `Update preview` |
| Download failed, offline, no disk space | the same | the download's own line with its retry; Start waits |
| Variant removed in the library while chosen | as "not downloaded" | |
| Cannot run here (`reason`) | the model line stays; the value is readable and does not open | the warning line with `reason`; Start off; no Download in the Plan sheet's row |
| Engine lacks the feature | as above | `This installation cannot run Kandinsky ImageSR 2.0 Q8. Update LocalSR or choose another model.` |
| On the CPU | the popover's facts line ends `on the CPU: much slower` | Start is not blocked |
| Not enough free graphics memory at the start | | the job ends with the engine's sentence in `Last error` (`admit`, `src/localsr/core/kandinsky_sr.py`) |
| Locked (`settingsLocked`) | disabled with the body's `fieldset`; the value does not open | |
| Running | | `Step 2 of 2 · Upscale 4×`, under it `Preparing Kandinsky ImageSR 2.0 Q8.`, then `7 of 28 tiles · ETA ≈ 0:41` |
| Stopped while it runs | | the finished rows are kept as for every photo (`unfinished-results.md`) |
| Same size | Size `Same` pressed | plan line `Enhance`; Start `Restore selected`; the file ends in `_enhanced` |
| The catalog no longer has the saved id | no model line | no primary stage; the foot's `Models…` opens the library, as today |

## Copy

| Where | String |
| --- | --- |
| Model line | `Kandinsky ImageSR 2.0 Q8 · Labs` (`videoModelShortName`, then `Labs`; no `your pick`, as a video model) |
| Model name `title` | `Chosen by you. Pick Quick or Best to go back.` (unchanged) |
| Creativity line | `Creativity`, value `4` |
| Value `title` | `Creativity 4 of 8` |
| Value, accessible name | `Creativity options, 4` (the popover group is `Creativity options`) |
| Popover head | `Kandinsky ImageSR 2.0 Q8` |
| Slider | label `Creativity`, value `4` at the right of the head; `aria-valuetext` `4 of 8` |
| Popover, facts line | `Labs`, then `4.4 GB download` while missing, then `needs 10 GB of GPU memory` (Apple GPU: `needs 16 GB of memory`; CPU: `on the CPU: much slower`), joined with ` · ` |
| Popover, note | `0 stays closest to the photo. Higher levels add finer detail, and more of it is made up. With faces, stay at 4 or below: at 8 it adds wrinkles that are not there.` |
| Popover link | `See it on this photo`, when a photo is open and the preview patch is on offer |
| Size tip, this model chosen | `Same size redraws the photo with more detail and keeps its pixel size. 2× and 4× enlarge it; 3× is made at 4× and resized down, so it takes as long as 4×. The fixes you picked run first. For the fixes alone, press Quick or Best.` |
| Plan line | `Upscale 4×` · Same size `Enhance` · another creativity than 4: `Upscale 4× (creativity 6)`, `Enhance (creativity 2)` |
| Plan line, accessible name | `Plan: Noise, Upscale 4× (creativity 6)` |
| Plan sheet row | stage as on the plan line, name `Kandinsky ImageSR 2.0 Q8`, note `Creativity 4 · Labs` |
| Start | `Upscale selected` · `Download 4.4 GB, then upscale` · Same size: `Restore selected`, `Download 4.4 GB, then restore`, `Restore all 12` |
| Step label while running | `Step 2 of 2 · Upscale 4×` · `Step 2 of 2 · Enhance` |
| Step chip after a job, last patch chip | `4×` as today · Same size `Enhance`, `title` `The picture after it was redrawn at its own size` |
| Patch button | `Update preview` · `Update preview · about 9 s` once timed · `Download 4.4 GB and preview` |
| Warning line, cannot run here | the reason of `photoModelUnavailable`, as built: `… needs 16 GB of memory. This Mac has 8 GB.` · `… needs 10 GB of GPU memory. This GPU has 8 GB.` · `… needs about 10 GB of memory on the CPU. This computer has 8 GB.` · `… runs on Apple, NVIDIA and AMD graphics or on the CPU. Choose one of those devices, or another model.` · `… is unavailable until the engine has started.` |
| Library, list head | `Generative · Labs` · right: `add detail of their own · much slower` |
| Library, head tip | `Generative: the model draws the picture anew from the photo and adds fine detail of its own: single hairs, skin, fabric. The detail is made up to fit the photo, not recovered from it, so the result is less true to the original than the models above give. Much slower, and it needs several GB of memory. Still experimental (Labs).` |
| Library row | `model.name`; second line `videoModelSummary(model)`; pills `Labs`, the licences of its parts joined with ` · ` (`MIT · Apache-2.0`), `Chosen`, the tag (`Needs 16 GB`, `Not on this device`, `Unavailable`) |
| Library details, head | `Kandinsky ImageSR 2.0 Q8 — Labs`; under it `Kandinsky Lab · 2 files` |
| Library details, text (catalog `description`, to replace the engine task's) | Q8: `Redraws a photo in one step, without a prompt: at the same size with more detail, or enlarged 2× or 4×. It adds fine detail of its own (single hairs, skin, fabric), which is made up to fit the photo and not recovered from it. Creativity, from 0 to 8 and 4 at first, sets how much: with faces stay at 4 or below, at 8 it adds wrinkles that are not there. It does not invent text. It works in tiles of 1024 pixels of the result and is much slower than the other upscalers. For photos, not for video. Q8 weights: about half the memory of BF16 at nearly the same result.` · BF16: the same up to `For photos, not for video.`, then `The release's BF16 weights: twice the download and more memory than Q8.` |
| Library facts | `Download` `4.4 GB` · `Needs` `10 GB GPU memory` (Apple GPU `16 GB memory`, CPU `about 10 GB memory`) · `Scale` `Same size, 2×, 4×` · `Creativity` `0 to 8` |
| Library details, reason | the reason, as a `.fit` line with the warn dot; on the CPU, when it fits: `Runs on the CPU here: much slower than on a graphics card.` |
| Library details, list | one line per part from `licenses`: `Transformer` `MIT · Kandinsky Lab`, `VAE` `Apache-2.0 · Black Forest Labs (FLUX.1-schnell)`, each a link; Source; `Files` `2 files`; integrity and rights as a video model; the `Labs` pill |
| Library buttons | `Download 4.4 GB` · `✓ Installed · integrity checked before use` · `Use for this job` · `Remove from this computer` |
| `Installed` group | name `Kandinsky ImageSR 2.0 Q8`, role `One-step diffusion for photos, Q8` |
| File name, Same size | `IMG_2041_enhanced.jpg` (built) |
| `CHANGELOG.md`, 0.7.0 | `**Kandinsky ImageSR 2.0 (Labs).** A new kind of upscale model for photos, under Generative in the Model library (Models…). It redraws the photo in one step and adds fine detail of its own, at 2×, 3× or 4×, or at Same size. The detail is made up to fit the photo, so the result is less true to the original than the other upscalers'. Creativity, a line under the model's name, sets how much from 0 to 8: it starts at 4; with faces stay at 4 or below. Two variants: Q8 (4.4 GB; a Mac with 16 GB of memory or a graphics card with 10 GB) and BF16 (8.1 GB; 24 GB or 16 GB). It is much slower than the other upscalers and is never chosen by Quick or Best. Not for video. Recipes save the model and its creativity.` |

The model's name is always the catalog's. `Creativity` is the model's own word; a level is
written as a bare number (`4`), in a sentence as `creativity 6`. Sizes are what `formatBytes`
prints for the catalog's bytes.

## Behaviour

### Choosing it (`App.svelte`)

```ts
/** The chosen photo bundle: only in Upscale, only on a photo. */
$: chosenPhotoModel = settings.task === 'upscale'
  ? photoModel(snapshot, settings.selected_model_id) : undefined;
$: photoModelReason = chosenPhotoModel
  ? (photoModelUnavailable(chosenPhotoModel, snapshot.engine, snapshot.capabilities,
      settings.device_id)?.reason ?? '') : '';
function usePhotoModelForJob(model: CatalogVideoModel | undefined): void;
```

- `usePhotoModelForJob` writes `selected_model_id`, `task: 'upscale'`, `quality: 'custom'`,
  `enable_face_model: false`, `allow_unsafe_pickle_model: false`, and `output_scale`: 1 when
  Size shows Same (`restoring`, or already 1), else the current one. `fix_stages`, `fixes` and
  `primary_params` stay. It clears `upscalerBeforeSameSize` and `termsAccepted` and closes the
  library, as `useVideoModelForJob` (`:3766`).
- `setSize` (`:3088`): with `chosenPhotoModel` and `photoModelRunsAt1x(chosenPhotoModel)`,
  `Same` is `updateSettings({ output_scale: 1 })` and nothing else. 2× to 4× from there is
  the existing last branch.
- At `output_scale: 1` with this model the task stays `upscale`, so three places that send
  Upscale at 1× to Same size's `denoise` leave it alone when the selected model runs at 1×:
  `normalizeLoadedSettings` (`photoUpscale1x`, `:2388`), the Task switch back from Edit
  (`EnhancePanel.svelte:545`) and `isRestoreRecipe` (`lib/recipes.ts:98`).
- Quick or Best at Same size with this model: `applyPreset` (`:3821`) first goes to Same
  size's own task (`setTask('denoise')`), then picks as today. The fixes stay ticked.
- `Use for this job` on another upscaler from Same size is `selectPrimaryModel` (`:3778`) as
  it is: the size becomes 2×.
- `startVerb` (`:1701`) and `allPhrase` (`:1867`) say `restore` when the task is `upscale`
  and `output_scale` is 1.
- `modelReady` (`:1026`) and `prepareReady` (`:1676`) are false while `photoModelReason` is
  set, as they are for `temporalUnavailableReason`.
- `sizeMaxScale` needs nothing: without a catalog image model it is 4.
- Every place that checks `selected_model_id` against `catalog.models` keeps a photo bundle's
  id: `chooseInitialModel` (`:2497`), `resolveRecipe` (`:2513`, with `keepPrimary`), `setTask`
  (`kept`, `:3133`).

### The Creativity line (`EnhancePanel.svelte`, new `CreativityRow.svelte`)

- Rendered after the model line when `primaryStage?.photoModel?.parameters?.includes(
  CREATIVITY_PARAM)`.
- `CreativityRow.svelte` holds the line, the `Popover` and the slider. Props: `model`
  (`CatalogVideoModel`), `value` (`creativityOf(settings.primary_params)`), `disabled`
  (`settingsLocked` or a `reason`), `facts` (the facts line), `patchLink`, `onChange(value)`,
  `onSee()`.
- `on:input`: the line's value and the popover's head show the slider's number; nothing is
  saved. `on:change` (release, and every key press): `updateSettings({ primary_params: {
  ...settings.primary_params, creativity: value } })`. Closing the popover drops an unsaved
  number. The value is written at 4 too.
- The pointer may leave the popover during a drag; the release must still write and the
  popover must stay open. `keepPopoverThroughDrag` moves from `FixList.svelte:125` into
  `Popover.svelte`'s module or `lib/enhancePanel.ts` and both sliders use it.
- The link calls `seeFixOnPhoto` (`App.svelte:4358`) with the key of the plan's last step
  (`patchStepKey`, `lib/previewPatch.ts`), so the patch opens with that chip pressed
  (`showPatchStep`, `PreviewPane.svelte:551`); the action's argument widens to a string.
- `primaryMeta` (`EnhancePanel.svelte:406-419`) gives `Labs` for a stage with a `photoModel`,
  as for a `videoModel`. `stageName` (`:268`) and `stageTarget` (`:258`) read `photoModel`.
- The warning line (`:1161`) also shows `photoModelReason`.

### Names

`lib/photoBundles.ts` gains:

```ts
/** `creativity 6`, or '' at the default: what the plan line adds in brackets. */
export function creativityNote(primaryParams: Record<string, number> | undefined): string;
/** `needs 10 GB of GPU memory`, `needs 16 GB of memory`, `on the CPU: much slower`. */
export function photoModelNeeds(model: CatalogVideoModel, deviceId: string): string;
/** `MIT · Apache-2.0`: the licences of the parts, each once; `license_name` without parts. */
export function photoModelLicences(model: CatalogVideoModel): string;
/** Bundles listed for choosing: `photoModelsForJob` while the engine lists the feature. */
export function listedPhotoModels(catalog, task, features): CatalogVideoModel[];
```

`listedPhotoModels` takes `denoise` as a photo job too (Same size), so the rows are in
`Upscale photos` there. `lib/planLine.ts` (`stageStepName`, the primary branch at `:70-74`):
for a stage with a `photoModel`, `Enhance` at `output_scale` 1, else `Upscale N×`, and with
`amounts` the bracket of `creativityNote`. `lib/jobSteps.ts` (`stepName`, `:43-47`; the last
chip, `:162`): `Enhance` at 1 for such a job. `PlanSheet.svelte` (`:85-96`, `:133`): the row's
name and its note `Creativity 4 · Labs`; no `Labs · several frames at once`.
`lib/recipeList.ts:512`, `lib/workerEvents.ts` (`modelDisplayName`), `lib/previewPatch.ts`
(`patchPlanEntries`, `modelName`), `App.svelte:1649` and `:2917` (the download target of a
stage): each also reads `photoModel` or `catalog.photo_models`.

### Plan sheet (`RunSettings.svelte`)

New prop `ownTiles` (true with `chosenPhotoModel`). Tile, Halo, Precision and Safe memory
hide when it or `usingTemporalVideo` is true (`:146`, `:191`). Hardware lists
`capabilities.devices` and reads `settings.device_id`, as for a video model (`:33-49`), so a
device the model cannot use can be chosen and then shows the warning line. `Try others…`
stays and lists the catalog's image models, as today.

### Model library (`ModelLibrary.svelte`)

- `jobPhotoModels = listedPhotoModels(snapshot.catalog, context.task, features)` for slot
  `primary`; `photoUnavailable` maps each id to `photoModelUnavailable(…)`.
- Group `job` and group `photos`: after the rows, the list head of the Copy table with its
  `HelpTip`, then `videoRow` for each bundle (`:1251-1263` is the pattern). `videoRow` takes
  the tag map and the `Chosen` test as arguments: for a bundle, `Chosen` is
  `chosenPhotoModel?.model_id === model.model_id`, and the licence pill is
  `photoModelLicences(model)`.
- Counts: `job` and `photos` grow by `jobPhotoModels.length` (`:319-333`); `installed` by the
  installed bundles (`:363-372`), which are listed there with the video bundles
  (`installedVideoModels`, `:1265`).
- `selectedVideo` (`:427`) also finds an id among `photo_models`. Its pane (`:1445-1520`)
  gets, for a bundle with `scales`: the facts and list of the Copy table in place of
  `Memory … unified`, `Engine` and `Works on`; `Use for this job` calls the new prop
  `usePhotoForJob` and is disabled while `busy` or unavailable. A variant that is not
  downloaded can be taken: Start downloads it.
- No `Use for Quick`, no `Use for Best`, no `Try on this photo`, no example picture.
- Opened while the job uses a bundle, the library selects its row (`selectedId`).
- The model line carries no count of other models, so nothing on the panel changes with the
  two rows.

## Preview patch

- The chips are the plan's; the model's picture is the last one (`4×`, `2×`, `Enhance`).
- The square is 384 px of the photo at most: one tile at Same size and at 2×, four at 4×.
- **Waits until timed.** In `request_checked` (`src-tauri/src/patch_preview.rs:369`), a
  primary stage whose model is a photo bundle and that has no measured seconds on this device
  makes the request wait for a click under `Automatic`, and the button carries no time. Once
  timed, `runs_by_itself` (`:306`) decides as for every step: by itself at 5 s or less.
- Under `Always update by itself` it runs, as that setting says. `Update when I click` is
  unchanged.
- A new creativity is a new signature of the stage (`step_signature`, `:333`): the frame goes
  dashed and the rule above decides. Creativity is not added to `step_base` (`:341`): it is
  no mix.
- Model missing: `↓ 4×` and `Download 4.4 GB and preview`, from the plan stage.
- The model stays loaded between requests and is released as every model (built).
- `Try on this photo` is not offered for a bundle; see "Later".

## Recipes

- Save (`buildRecipe`, `App.svelte:4624`): the `upscale` stage carries `params: { creativity }`
  when `chosenPhotoModel` exists, at every value. `model_id` is the variant's id, as today.
- Apply (`recipeSettingsPatch`, `lib/recipes.ts`): the stage's `creativity`, when it is a whole
  number from 0 to 8, becomes `primary_params.creativity`; other keys of `primary_params`
  stay. A recipe whose stage has none leaves `primary_params` as it is.
- Match (`recipeMatches`): for a recipe whose model is a photo bundle, `creativityOf` of both
  sides is compared too. A recipe saved at 4 loses its ✓ at 6 and `Update “<name>”` shows.
- Line (`recipePlanLine`, `lib/recipeList.ts`): `Upscale 4× (creativity 6)`, `Enhance`.
- A recipe at `output_scale: 1` with a bundle applies as Upscale at Same size
  (`isRestoreRecipe`, above), subtitle `same size`.
- A recipe whose variant cannot run here applies, shows the warning line and cannot start.
- Host: `validate_recipe_stages` (`commands.rs:1325`) checks a stage's `params` against its
  step, and `upscale` now declares `creativity`; a test holds it.
- Workflows (`src-tauri/resources/workflows.json`) are not changed.

## Keyboard and accessibility

- Tab order in the Result block: Size, Quality, `Models…`, the Creativity value (a button,
  `aria-expanded`), Backgr.
- Opened from the keyboard, the popover puts focus on the slider. Left and Down take 1 off,
  Right and Up add 1, Home is 0, End is 8. Every key press writes the setting. Tab goes to
  `See it on this photo`. Escape closes and returns focus to the value.
- The slider is a native range with a `<label>` and `aria-valuetext`. The number is also text
  in the head and on the line.
- A model that cannot run says so in text in the foot (`role="status"`) and in the library's
  details; the tag repeats it. The download is said on the cost line and on Start.
- Nothing is told by colour alone, and nothing animates.

## Engine and host contract

What the window relies on beyond the table at the top. Check when the engine task merges.

| Item | Needed |
| --- | --- |
| Catalog `description` of both variants | the Copy table's texts (they carry the faces sentence). Keep "nearly the same result" only if Q8 and BF16 were compared on the same photos. |
| `summary` | as built |
| Stage sent | `params: { "creativity": n }` on the primary stage; absent is 4 (built) |
| Progress | `completed_tiles` and `total_tiles` with the remaining seconds after each tile, as the upscalers report them |
| Memory | refused before loading with one sentence (built, `admit`) |
| Patch | answers `cached: true` when no tile ran, so its time is not recorded as the model's |
| Measurements | when LocalSR has times, one sentence in `description` (`Measured on <device>: <time> for a 12 MP photo at 4×.`); the window prints nothing else |

Host, to change:

| Place | Change |
| --- | --- |
| `patch_preview.rs` (`request_checked`, `:369`) | the wait under `auto` for an untimed photo bundle |
| `commands/tests.rs` | a recipe with `creativity` on its `upscale` stage passes `validate_recipe_stages`; 9 is refused |

## Components and files

New: `src/CreativityRow.svelte`, `src/CreativityRow.test.ts`.

| File | Change |
| --- | --- |
| `src/lib/photoBundles.ts` | `creativityNote`, `photoModelNeeds`, `photoModelLicences`, `listedPhotoModels`, `GENERATIVE_TIP` |
| `src/lib/planLine.ts`, `src/lib/jobSteps.ts`, `src/lib/recipeList.ts`, `src/lib/previewPatch.ts`, `src/lib/workerEvents.ts` | the names |
| `src/lib/recipes.ts` | `isRestoreRecipe`; creativity in `recipeSettingsPatch` and `recipeMatches` |
| `src/lib/enhancePanel.ts` | `usePhotoModelForJob`, `photoModelReason`; `seeFixOnPhoto` takes a step key |
| `src/App.svelte` | the two derived values, `usePhotoModelForJob`, `setSize`, `applyPreset`, `normalizeLoadedSettings`, `startVerb`, `allPhrase`, `modelReady`, `prepareReady`, `buildRecipe`, the kept-id places, the download targets |
| `src/EnhancePanel.svelte` | the Creativity line, `primaryMeta`, `stageName`, `stageTarget`, the Size tip, the warning line, `:545` |
| `src/PlanSheet.svelte`, `src/RunSettings.svelte` | the row's name and note; `ownTiles` |
| `src/ModelLibrary.svelte` | the list head, the rows in two groups, the counts, the pane, `usePhotoForJob` |
| `src/FixList.svelte`, `src/Popover.svelte` | `keepPopoverThroughDrag` moves; no other change |
| `src-tauri/src/patch_preview.rs`, `commands/tests.rs` | the two host changes |
| `e2e/fake-host.ts` | `photo_models` in the scenario's `installed` list and in the model lookups (`:478`, `:621`, `:1633`); the patch holds an untimed bundle `stale` until `force` |
| `e2e/fixtures.ts` | scenarios `kandinsky`, `kandinskyMid`, `kandinskySmall` |
| Docs | `CHANGELOG.md` under 0.7.0; `KNOWN_LIMITATIONS.md` (Labs, invented detail, faces, memory, slow, photos only, the patch can differ at a tile edge); `docs/design/enhance-panel.md:78`, `:1042` point here |

Not touched: `src/lib/plan.ts`, `src/lib/types.ts`, `src/lib/startInput.ts`,
`src/lib/jobPlanClient.ts` (built), `src/lib/fixRows.ts`, `src/lib/workflows.ts`,
`src/PreviewPatch.svelte`, `src/styles.css`, `workflows.json`.

## Implementation checklist

### Tasks

Each ends with `./local-ci.sh frontend` green, and `rust` where it touches the host.

| # | Task | Touches | Done when |
| --- | --- | --- | --- |
| K0 | Engine (parallel, mostly built): the two descriptions, tile progress, `cached` on the patch. Check it against "Engine and host contract". | the engine files | its pytest and cargo cases pass; the catalog export check passes |
| K1 | Window, pure: the helpers, the names, recipes | `lib/photoBundles.ts`, `planLine.ts`, `jobSteps.ts`, `recipeList.ts`, `recipes.ts`, `previewPatch.ts`, `workerEvents.ts`, their tests | vitest cases "Kandinsky" pass |
| K2 | Window: choosing, Same size, the unavailable state | `App.svelte`, `lib/enhancePanel.ts`, `EnhancePanel.svelte`, `App.test.ts` | App.test block "Kandinsky ImageSR", cases 1 to 14, passes |
| K3 | Window: the Creativity line and its popover; Plan sheet | `CreativityRow.svelte`, `EnhancePanel.svelte`, `PlanSheet.svelte`, `RunSettings.svelte`, `Popover.svelte`, `FixList.svelte` | the remaining App.test cases and `CreativityRow.test.ts` pass |
| K4 | Library | `ModelLibrary.svelte`, `ModelLibrary.test.ts` | the block "Generative" passes |
| K5 | Patch: the wait until timed (failing host test first) | `patch_preview.rs`, `fake-host.ts`, `preview-patch.e2e.ts` | the host and e2e patch cases pass |
| K6 | e2e, the shots, docs | `e2e/fixtures.ts`, the e2e files below, docs | e2e green on Chromium and WebKit at both sizes; no existing baseline differs. By hand on a Mac with 16 GB and on the Linux machine: a portrait and a street photo at 2× and 4× with creativity 0, 4 and 8, and one at Same size, give the result the patch showed; the first Start downloads and then runs; the third run shows a time on the cost line. |

### pytest and host (K0, built unless marked)

`tests/test_kandinsky_sr.py`, `queue_timing` (`kandinsky_counts_its_own_tiles_and_its_creativity_costs_nothing`),
`commands/tests.rs` (ten cases from `a_job_sends_the_bundle_directory_and_its_creativity` to
`the_catalog_lists_both_variants_as_photo_bundles_with_their_licences`), `downloads.rs`
(`kandinsky_downloads_as_a_verified_bundle_that_shares_its_vae`), the parity fixture.

New:

| Test | Expected |
| --- | --- |
| `patch_preview` tests, `an_untimed_photo_bundle_waits_for_a_click` | mode `auto`, no time: `stale` with no seconds; `force` runs; mode `live` runs; with 2 s per tile measured, a 2× request runs by itself and a 4× request (8 s) waits with its seconds |
| `patch_preview` tests, `a_new_creativity_runs_the_model_again` | a request that differs only in `creativity` is not estimated as 0 s |
| `commands/tests.rs::a_recipe_keeps_its_creativity` | `params: { "creativity": 6 }` on an `upscale` stage is accepted; 9 and 2.5 are refused |

### vitest

`lib/photoBundles.test.ts`: `creativityNote` is `''` for no params and for 4, `creativity 6`
for 6; `photoModelNeeds` gives the three forms; `photoModelLicences` gives `MIT · Apache-2.0`
and the plain `license_name` without parts; `listedPhotoModels` is both variants for
`upscale` and `denoise` with the feature, `[]` without it, for `video` and for `edit`.
`lib/planLine.test.ts`: `Upscale 4×`, `Upscale 4× (creativity 6)`, `Enhance`,
`Enhance (creativity 2)`, and no bracket with `amounts: false` or for an image model with a
stale `primary_params`. `lib/jobSteps.test.ts`: `Enhance` and the chip's `title`.
`lib/recipes.test.ts`: a bundle recipe at scale 1 is no restore recipe; the patch sets
`primary_params.creativity`; a recipe at 4 does not match settings at 6; a recipe of an image
model ignores `primary_params`. `lib/previewPatch.test.ts`: `modelName` `Kandinsky ImageSR
2.0 Q8`; `patchRequestKey` differs for two creativities.

`App.test.ts`, block "Kandinsky ImageSR"

| # | Case | Expected |
| --- | --- | --- |
| 1 | photo, feature listed, `Models…` | `For this job` ends with the head `Generative · Labs` and two rows, Q8 first |
| 2 | feature not listed; a video; a fix's `Change…` | no such head, no such rows |
| 3 | `Use for this job` on Q8 at 4× | `saveSettings` gets `selected_model_id: 'kandinsky_imagesr_2_q8'`, `task: 'upscale'`, `quality: 'custom'`, `output_scale: 4`, the old `fix_stages`; model line `Kandinsky ImageSR 2.0 Q8 · Labs`; neither Quality segment pressed |
| 4 | not downloaded | cost line `4.4 GB to download`; Start `Download 4.4 GB, then upscale` |
| 5 | Size → Same | `output_scale: 1`, `task` still `upscale`; plan line `Noise → Enhance`; Start `Restore selected`; Content enabled; no `Nothing to run` |
| 6 | then Size → 2× | `output_scale: 2`; plan line `Noise → Upscale 2×` |
| 7 | at Same size, Quick | `task: 'denoise'`; Quick's noise model; no model line; Noise still ticked |
| 8 | `Use for this job` on Q8 from Same size with Noise ticked | `task: 'upscale'`, `output_scale: 1`, Noise still a fix |
| 9 | loaded settings `task: 'upscale'`, `output_scale: 1`, Q8 selected | not migrated; Same pressed; the same with an image model still migrates |
| 10 | Edit, then Upscale & restore, Q8 at Same size | back at Upscale, Same pressed |
| 11 | a 12 GiB card, BF16 saved | the warning line with the GPU sentence; Start disabled; the value does not open; after Q8 is taken Start is enabled |
| 12 | feature not listed, Q8 saved | the model line stays; the warning line `This installation cannot run …`; Start disabled |
| 13 | Start, creativity 6 | `startJobs` gets `model_id` and `primary_params: { creativity: 6 }`; after an image model is taken, `primary_params` is still saved and the plan line has no bracket |
| 14 | job running, `stage_started`, then a progress event | `Step 2 of 2 · Upscale 4×`; `Preparing Kandinsky ImageSR 2.0 Q8.`; `7 of 28 tiles · ETA ≈ 0:41`; the value does not open |
| 15 | the Creativity line | text `Creativity`, value `4`; absent for an image model, a video and Edit |
| 16 | the popover | head `Kandinsky ImageSR 2.0 Q8`; slider `Creativity` at 4, min 0, max 8; the facts line; the note |
| 17 | slider to 6 (`change`) | `primary_params: { creativity: 6 }`; value `6`; plan line `… → Upscale 4× (creativity 6)`; the popover stays open |
| 18 | slider `input` without `change` | the value reads the number; `saveSettings` is not called |
| 19 | Plan sheet | row `Upscale 4×`, name `Kandinsky ImageSR 2.0 Q8`, note `Creativity 4 · Labs`; no Tile, Halo, Precision, Safe memory |
| 20 | save a recipe at 6, set 2, apply it | the recipe's stage has `params: { creativity: 6 }`; ✓ lost at 2, back after applying; `primary_params.creativity` is 6 |
| 21 | `See it on this photo` | the patch is on with its last chip pressed |

`ModelLibrary.test.ts`, block "Generative": with the feature, `Upscale photos` and `For this
job` end with the head and two rows, and both counts are two higher; without it, neither and
the old counts; a 12 GiB card gives BF16 the pill `Needs 16 GB`, the reason in its details
and a disabled `Use for this job`; the pane has `Needs`, `Scale`, `Creativity`, the two
licence lines, `2 files`, no `Engine`, no `Works on`, no `Use for Quick`; the job's variant
carries `Chosen` and is selected on opening; installed without the feature, listed under
`Installed` only.

### e2e (Playwright)

Scenarios in `e2e/fixtures.ts`: `kandinsky` (`ready` plus `image_kandinsky_sr`,
`stage_params_and_masks` and `patch_preview`, `devices: 'cuda'`, `memoryGb: 16`, nothing
installed, `output_directory` set, settings with Q8 chosen at 4×), `kandinskyMid` (`memoryGb:
12`) and `kandinskySmall` (`memoryGb: 8`).

New `e2e/kandinsky.e2e.ts`:

| Case | Expected |
| --- | --- |
| `choosing it in the library` | scenario `upscale` with the feature: `Models…`, the head, Q8, `Use for this job`; the model line, the Creativity line, `4.4 GB to download`, Start `Download 4.4 GB, then upscale`; the fake download ends and the job starts with `primary_params` absent or 4 |
| `the arrow keys change the creativity and the plan line follows` | model installed: opened with Enter, focus on the slider; Right gives `5` on the line and `(creativity 5)` on the plan line; Home `0`, End `8`; Escape returns focus to the value |
| `a release outside the popover keeps it open and saves` | a drag that ends below the popover |
| `Same size runs the model` | `Same`: plan line `Enhance`, Start `Restore selected`; `start_jobs` gets `task: 'upscale'`, `output_scale: 1` |
| `the line adds one row and moves nothing above it` | the tops of Size, Quality and the model line are the same before and after the model is taken (± 0.5 px); Backgr. is 30 px lower |
| `nothing is cut at 1024 × 700 and at interface_scale 125` | the Creativity line and its value do not overflow; the model name may end in an ellipsis and its `title` holds the name; the popover is inside the window |
| `a card with too little memory` | `kandinskySmall`: both rows tagged `Needs …`, both `Use for this job` disabled; `kandinskyMid` with BF16 saved: the warning line, Start disabled |
| `a video and an engine without the feature have no rows` | scenarios `video` and `upscale` |

`preview-patch.e2e.ts`, new: `an untimed Kandinsky model waits for Update preview and then
runs` (the frame dashed, the button without a time; after the click the last chip has a
picture); `a new creativity makes the patch wait again`. `downloads.e2e.ts`, new: `Start with
the Kandinsky model missing` (one status line, one percentage for the two files).
`recipes.e2e.ts`, new: `a recipe brings its creativity back`.

### `@visual` baselines

- New in `screens.e2e.ts`: `panel-kandinsky` (`kandinsky`: the model line, `Creativity` `4`,
  `4.4 GB to download`), `panel-kandinsky-creativity` (the model installed, the popover open at
  4) and `library-kandinsky` (`kandinskyMid`: `For this job` scrolled to the head, Q8 selected,
  BF16 with `Needs 16 GB`). Twelve files over the four projects (`chromium-1024`,
  `chromium-1440`, `webkit-1024`, `webkit-1440`).
- No existing baseline changes. The shared `FEATURES` does not list `image_kandinsky_sr`, so
  no library list or count gains the rows; no existing scenario has a bundle chosen, so no
  panel gains the line; `keepPopoverThroughDrag` moves without a change of markup.
- A differing old baseline is a bug: a changed library shot or count means a bundle is listed
  without the feature; a changed panel shot means the line shows for a model that does not
  declare `creativity`.
- None is unavoidable.

## Later

| Part | Appears when | Where and how |
| --- | --- | --- |
| `Detail` beside Quality | a generative model has left Labs | the board's select (`enhance-panel.md`, "Later"): `Faithful` keeps Quick's and Best's models, the other values choose this model with a creativity |
| `Try on this photo` | the patch can replace the primary with a bundle | in the pane, as for an image model; this model beside the job's own in two squares |
| Two creativities side by side | the same | the patch's second square at another level |
| A size chosen by itself | a variant is measurably weaker | the largest that fits, as WindowSeat (`remove-reflections.md` on `w/070-windowseat`) |
| SeedVR2 for photos | its photo path ships | rows under the same list head |
| A measured time in the text | LocalSR has measured one | one sentence in the catalog's description |
| A hint `· faces: stay at 4 or below` | a face detector feature exists | under the slider only when the photo has faces |

## What may not work as drawn

- **Faces above 4.** Nothing stops 8 on a portrait; the note is the only guard, and a recipe
  saved at 8 for landscapes applies to portraits too.
- **The result is not the photo.** The detail is invented at every level above 0 and partly
  at 0. The tip and the description say so; the panel's one word `Labs` does not.
- **The patch can differ from the saved photo** at a tile edge: it runs tiles of its own on
  the square. At 4× the square is four tiles, so a seam can lie inside it that the job does
  not have there.
- **`Same` means two things.** With this model it runs the model; with any other it runs the
  fixes alone. The Size tip says how to get the fixes alone. Someone who chose this model at
  4× and clicks `Same` to "switch it off" gets a long job.
- **`Restore selected` over a plan line that says `Enhance`.** Restore is the name of the
  photo job at Same size; the step has the model's own word.
- **A hand-picked upscaler from Same size jumps to 2×** (`selectPrimaryModel`), which is
  today's rule and more visible here.
- **The name is long.** `Kandinsky ImageSR 2.0 BF16 · Labs` and `Models…` fill the line at
  340 px and are cut at `interface_scale: 125`.
- **The fold.** The Result block is 30 px higher with this model; at 1024 × 700 `Backgr.` is
  further under the edge of the scrolling body.
- **On the CPU it is offered** wherever the memory is there. A 12 MP photo at 4× is several
  hundred tiles; no time is shown before the third run. See open question 3.
- **"Fits" is the catalog against the device's total.** Free graphics memory is checked only
  at the start, by the engine.
- **The first preview is slower than its number**: it loads 4 to 8 GB first.
- **The cost of the second variant** counts the shared VAE again: 0.2 GB too much.
- **Drawings.** The rows show with Content `Illustration`; the model was made for photos.
- **4 is not named on the plan line.** A screenshot of the plan line alone says which level
  ran only when it differs from 4.

## Open questions

Each has a default the spec builds.

1. **Creativity as a number.** A slider from 0 to 8 (built); or three stops, `Faithful` 0,
   `Balanced` 4, `Creative` 8, which need no slider and hide the model's own scale.
2. **The list head.** `Generative · Labs` (built); or `Diffusion · Labs`, the technical name,
   or the board's `Creative`.
3. **The CPU.** Offered where the memory is there, with `much slower` in the popover and the
   details (built, as the engine admits it); or not offered on the CPU until a time is
   measured there.
4. **An engine without the feature.** No rows (built), so a Windows computer on DirectML never
   sees the model; or listed with `Unavailable` and its reason, as SeedVR2 is, which changes
   the counts in every existing library screenshot.
5. **The Start label at Same size.** `Restore selected` (built), the name of every photo job
   at Same size; or `Enhance selected`, the model's word.

## As built

The window follows the tables above, with these changes the owner approved or the measured facts
required.

- **Creativity has three stops, not a slider.** `Faithful` 0, `Balanced` 4 (the start) and
  `Creative` 8 (open question 1, the second option). The line shows the stop's name; the popover
  is a three-way choice like a fix's strength, 250 px wide. The engine still accepts 0 to 8: a
  recipe that holds another whole number shows it as the number and keeps it. No slider means
  `keepPopoverThroughDrag` stays in `FixList.svelte`, and the plan line says `Upscale 4× (Creative)`
  or `(creativity 6)`, never a number for a stop.
- **The note speaks of faces, lettering and the stops from what was measured.** At 4× the model
  redraws faces at every stop, so they are not the real people, and at Creative they look older;
  clear lettering stays exact and at Creative damaged lettering can turn into other letters
  ("903-A" became "9035A"). The catalog descriptions, the popover and the changelog say so. The
  spec's "does not invent text" and "with faces stay at 4 or below" are gone.
- **Times are printed where they were measured:** the Q8 description gives about 27 to 28 seconds
  per tile on an M1 Pro with 16 GB, about 1 minute for a 1 MP photo at the same size, 3 minutes at
  2× and 13 minutes at 4×. BF16 carries what it needs and no time.
- **No CPU.** Both variants are `gpu_only`, so there is no CPU line: the tag is `Not on the CPU`,
  the Needs fact `Not on the CPU`. DirectML, Intel and OpenVINO devices read `Not on this device`.
- **Library details** list the licence of each part as a link of its own (`open_model_license`
  takes the part), and `Creativity` reads `Three stops`.
- **The patch's `4×` chip and key** now include `primary_params` (`patchRequestKey`), so a new
  stop is a new request.

