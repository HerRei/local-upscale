# Remove reflections

Build spec for LocalSR 0.7.0, on `w/070-windowseat` (from `rc/0.7.0`). It follows the layout,
copy rules and components of `docs/design/enhance-panel.md` and the format of
`docs/design/low-light.md`, `docs/design/scan-and-background.md` and
`docs/design/fast-edit-and-large-marks.md`.
Line numbers refer to `c4e30423`; every reference also names its function or its text. Paths
are relative to `desktop/` unless they start with `docs/`, `src/localsr/`, `tests/` or
`scripts/`. Layout notation as in `enhance-panel.md`: 340 px, 16 px padding.

One tool: **`Reflections`**, a Labs row in the Fix list of a photo. It removes what a pane of
glass reflects in a photo taken through it (a shop window, a car window, a museum case, a
picture frame) with WindowSeat, before the other fixes and the upscale. The row's value names
the model; its popover chooses one of the model's three sizes.

The engine is built in parallel in this worktree. When this was written (2026-11-29) only its
change to the editing runtime was there, uncommitted: the options `--cond-file` and
`--one-step` (`packaging/patches/stable-diffusion-cpp-cond-file-one-step.patch`, applied by
`scripts/build_edit_runtime.py` to the runtimes LocalSR builds itself, which are the Mac and
Linux ones). The engine and the host have since landed (`3fee58be`), and this spec was
corrected against them and against the measurements on 2026-11-29: tiles are squares of the
photo's short edge (most photos take two), a Mac was measured, Small and Medium fit a 16 GB Mac
(corrected again on 2026-11-30, see below) and Large is not offered on a Mac, the sizes read 7.9, 10.2 and 13.5 GB, and a tick
stores Medium where Large would also fit. The names of the engine and the host:

| | Name |
| --- | --- |
| Step id, plan stage kind | `dereflect` |
| Catalog family | `windowseat-reflection` |
| Catalog models | `windowseat_q4`, `windowseat_q3`, `windowseat_q2` |
| Engine feature | `image_dereflect` |
| Parameters | none |

Measured on 2026-11-28 (given to this spec, not run again for it), on a 16 GB RX 9060 XT, and
on a 16 GB M1 Pro Mac. The card: about 12 seconds per tile. The Mac: Small (Q2) runs there, with
the VAE on the CPU, in about 2 minutes 40 seconds per tile. On 2026-11-30 the Mac was measured
again with different memory budgets (2.1 to 7.85 GiB): sd-cli's footprint follows the `--max-vram`
the engine passes, a tile took the same time (146 to 160 s) and came out byte-identical at every
budget, so the 7.5 and 9.6 GiB of the first run were the footprints of an unlimited budget, and
Small and Medium both run on a 16 GB Mac with 4.2 GiB. Large is not offered on a Mac (`min_unified_memory_gb` arrives as 0, which means "not on a
Mac").

| Size in the UI | Model | Download | Graphics memory | Per tile | Result |
| --- | --- | --- | --- | --- | --- |
| `Large` | `windowseat_q4` (Q4 mix) | 13.2 GB | 12.9 GiB | about 11.6 s | the reference |
| `Medium` | `windowseat_q3` | 9.9 GB | 9.9 GiB | about 11.2 s | |
| `Small` | `windowseat_q2` | 7.7 GB | 7.8 GiB | about 10.8 s | slightly weaker |

Every size also needs the Qwen VAE (254 MB, the file the Qwen edit bundles use) and a
conditioning file (5 MB). The UI prints what `formatBytes` (`src/lib/format.ts:1`) gives for
the sum of a bundle's files: `13.5 GB`, `10.2 GB` and `7.9 GB` from the numbers above. These
three strings are used in this spec; the build prints the catalog's bytes.

| | |
| --- | --- |
| The model | WindowSeat, an Apache-2.0 LoRA by its authors on Qwen-Image-Edit-2509, merged and quantised by LocalSR, on LocalSR's Hugging Face repo |
| How it runs | no prompt, no seed, one model step with a fixed learned conditioning, on the bundled editing runtime |
| What it removes | the photographer and reflected buildings in shop windows |
| What it leaves | a photo that shows only a reflection is left mostly as it is |
| Side effects | the brightness can change a little (6 to 8 levels brighter on the test photos); the engine keeps full detail outside the reflections (a masked mix); strong reflections can be removed only partly by Small; a tile seam was seen once |
| Where | the bundled editing runtime must support the flags: Mac and Linux at first, Windows later |

**Tiles.** The photo is processed as its authors do (`TilingDataset`; the rule is in
`tests/fixtures/dereflect_grid.json`): square tiles of the photo's short edge, never under
768 px, at most 4 per axis with 64 px or more of overlap, each resized to 768 px for the model
and blended. A photo with a long edge of at most 4 times its short edge, so almost every photo,
has two tiles, a 12 MP photo of 4032 × 3024 two tiles of 3024 px, a square photo one. Panoramas
take more (4000 × 1000 five, 12000 × 1000 thirteen). That gives:

| Photo | Tiles | Large, the step alone |
| --- | --- | --- |
| 1024 × 768 | 2 | about 23 s |
| 12 MP, 4032 × 3024 | 2 | about 23 s |
| a square of 3000 px | 1 | about 12 s |
| a panorama of 4000 × 1000 | 5 | about 1 minute |

The time depends on the tiles and not on the megapixels, so it is the same for a small and a
large photo. The UI never states a tile count of its own: the host mirrors the rule
(`src-tauri/src/dereflect.rs`, tested against the engine's fixture) and the engine reports
`completed_tiles` and `total_tiles` while it runs. The host never picks a size of the model.

What exists and is not rebuilt: `step_stages` in the settings and the start request, a step's
plan row in both planners (`stepStageRow`, `src/lib/plan.ts:381`; `step_stage_row`,
`src-tauri/src/job_plan.rs:342`), a plan stage that carries a bundle of several files and
downloads it on Start (`editModel` on `PlanStage`, `plan.ts:182`, as the `edit_addon` stage
uses it at `:325`; `stageTarget`, `src/EnhancePanel.svelte:258`; `pendingDownloads`,
`plan.ts:624`), Start waiting for a step's model (`stepStagesReady`, `plan.ts:259`), a step
running alone at Same size (`hasStepWork`, `src/App.svelte:1007`), a Fix row ticked by a step
(`STEP_ROWS`, `src/lib/fixRows.ts:96`), the Labs tag (`LABS_ROWS`, `fixRows.ts:298`), the row
popover with three segments (`src/Popover.svelte`; Stabilise, `src/FixList.svelte:374-414`), a
row that is disabled with its reason on a device that is too small (Low light,
`FixList.svelte:181-195`), the memory rules of an editing bundle (`editModelFits`,
`editFitFor`, `src/lib/editing.ts:150`, `:159`), bundles listed by family with their sizes in
the library (`src/ModelLibrary.svelte:987-1032`), tile progress with a remaining time
(`src/lib/workerEvents.ts:330-332`), the patch's `Update preview` button with a time
(`src/PreviewPatch.svelte:284-287`), and the disk space check of a download
(`src-tauri/src/disk_room.rs`).

## Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Fix row, Edit preset or tool | A Fix row on a photo. The earlier research is confirmed. | A reflection is something wrong with the picture, which is what the Fix list holds. As a row it runs at the original size, before the fixes and the upscale, in one job with them, and gets its plan line, cost line, download and patch chip from what exists. An Edit preset would be wrong three times: Edit is the task with a prompt, steps and a seed, and this model has none of them; Edit shrinks the photo to its edit size, and this model works in tiles on the photo as it is; and Edit is a task of its own, so the upscale could not follow in the same job. A tool in the viewer has nothing to hold: there is no paint and no region. |
| Name **(deviation from the research)** | `Reflections`, not `Remove reflections`. | The Fix list names what is wrong with the picture (`Blur`, `Noise`, `Dust & scratches`, `Low light`; `low-light.md`, "Name"). `Remove` is the word of a segment in `Backgr.`, not of a row. The short name also leaves room for the tag and the value at 340 px and keeps the plan line short. See open question 1. |
| Labs | The row carries the `Labs` tag; the library says `Labs` on the three sizes. | One convention (`enhance-panel.md:1038`). It is new, measured on one card and one Mac, and has known side effects. |
| Where in the list | Second: after `Dust & scratches`, before `Low light`. Always shown, never behind `More fixes`. | The list is in run order (`fixRowOrder`, `fixRows.ts:378`); see "Order". If it were not a common row, it and `Colour` would be two hidden rows and `Colour` would move behind `More fixes (2)` (`splitFixRows`, `fixRows.ts`). |
| Value | The model's name, `WindowSeat`, and the chosen size's download (` · 10.2 GB`) while it is not downloaded. | "A ticked row names its model" (the Fix tip, `FixList.svelte:292`). The size's name stays in the popover: `Large` beside `Reflections` would read as large reflections. |
| Control | One: the model's size, `Small` / `Medium` / `Large`, three segments in the row's popover. | The three sizes take the same time and differ in download (7.9, 10.2, 13.5 GB), memory and, for Small, in the result (strong reflections can stay in part). Someone with a 16 GB card and a slow line must be able to take 7.9 GB in place of 13.5, and a 16 GB Mac runs Small and Medium. Three segments in a row popover are what Stabilise has. |
| Size chosen on the tick | The largest size already downloaded that fits this computer; with none downloaded, Medium where it fits, else Small. Large stays selectable in the popover where it fits. Nothing changes it afterwards but the user. | A tick never asks for a download when a usable size is on disk. Without one, Medium: the owner decided that 10.2 GB is the right default and Large a choice (open question 2). On a 16 GB Mac Medium does not fit and Small is stored. |
| No strength | No slider, no blend with the original. | Half a reflection is still a reflection: a blend brings back what was removed at half opacity. The model has no strength of its own. The result also can differ from the original a little in brightness, so a blend is not "less of the fix". |
| No prompt, steps, seed | Not shown anywhere. | The model has none. |
| Download | With the first start that has the row ticked. Nothing downloads on the tick. The size is in the row's value, the cost line and the Start label. The three sizes can also be downloaded ahead in the library. | The rule of every fix, and what Qwen in Edit does with 12.4 GB (`fast-edit-and-large-marks.md`, "The 850 MB file"). |
| Order | `Dust & scratches`, `Reflections`, `Low light`, `Background`, then Blur, JPEG, Noise, Colour, the upscale, Faces. | See "Order". |
| A computer that cannot run it | Too little memory for `Small`, or no graphics the editing runtime uses: the row stays, disabled and unticked, with the reason in its `title` and in the Fix tip. | As Low light (`low-light.md`, "A device that cannot run it"): rows never move, and the reason says what is missing. |
| An engine without the feature | No row. That is Windows in 0.7.0 (the bundled runtime there lacks the flags) and an older engine. | "Shows when" of every step row. A disabled row there could only say "not yet", for which the release notes are the place; the Windows panel and its screenshots stay as they are. See open question 5. |
| Time | The cost line shows a time, for example `about 0:45`, once this computer has finished two runs with the same plan. Before that, no time. The Fix tip carries the measured numbers as what they are. | The existing rule (`typical_seconds_per_unit`, `src-tauri/src/queue_timing.rs:186`; `fast-edit-and-large-marks.md`, "Time"). One card and one Mac were measured; a number for every other would be invented, so times are said only when this computer measured them (the Fix tip carries the two measured ones). |
| Progress | `Step 1 of 3 · Reflections` and under it `1 of 2 tiles · ETA ≈ 0:12`. | Both exist; the step reports its tiles as the upscaler does. |
| Preview patch | A chip `Reflections`. Under `Automatic` the step never runs by itself: the patch waits for `Update preview`, with the time when one is known. | One tile takes about 12 s and loads up to 13 GB into graphics memory (on a Mac a tile takes about 2 minutes 40 seconds). `Automatic` runs by itself what should take 5 s or less. |
| Several photos | One size for every photo of the start. A photo with this step always runs as a job of its own. A video in the same queue ignores the tick. | The step needs most of the graphics memory; photo batches are for small models. |
| Model library | The three sizes are listed as a family, `WindowSeat`, at the end of `Fix noise, blur, JPEG, colour`, with the rows of the Qwen family. They can be downloaded ahead and removed. The size is chosen in the row, not here. | It is a Fix row's model, so it is listed with the fix models. Unlike HVI-CIDNet, BiRefNet and MI-GAN, which are hidden until installed because there is nothing to choose, here a download of 7.9 to 13.5 GB is worth doing ahead. |
| Plan line | `Reflections`. | The plan line names what is removed (`Blur`, `Noise`). |
| File name | Alone at Same size, the result ends in `_dereflected`. | `_cutout`, `_repaired` and `_brightened` exist for the same case (`output_ending`, `src-tauri/src/commands.rs:6693`). |
| Video | No row. | The step's `media` is `image`. |
| Recipes, workflows | Not saved; no workflow sets it. | The existing rule: recipes save `fix_stages` and no `step_stages` (`scan-and-background.md`, "Recipes, workflows"). |
| Fixtures | The e2e `FEATURES` (`e2e/fixtures.ts:3`) stays. New scenarios list `image_dereflect`. | No existing screenshot changes. |

## Layout

### Photo, Reflections ticked, nothing downloaded, a 16 GB card (Medium is stored)

```
┌──────────────────────────────────────────────────────┐
│ Enhance                                    Recipes ▾ │
│ Task ?     [● Upscale & restore ][      Edit       ] │
├──────────────────────────────────────────────────────┤
│ YOUR PHOTO                        4032 × 3024 · JPEG │
│ Content ?  [● Photo           ][ Illustration      ] │
├──────────────────────────────────────────────────────┤
│ Fix ?                                                │
│ [ ] Dust & scratches                                 │
│ [✓] Reflections         Labs  WindowSeat · 10.2 GB ▾ │
│ [ ] Low light                                   Labs │
│ [ ] Blur                                             │
│ [ ] JPEG artifacts                                   │
│ [✓] Noise                                     Full ▾ │
│ [ ] Colour                                           │
├──────────────────────────────────────────────────────┤
│ RESULT                                   8064 × 6048 │
│ Size ?     [ Same ][● 2× ][ 3× ][ 4× ]               │
│ Quality ?  [● Quick           ][ Best              ] │
│            LocalSR Photo S                   Models… │
│ Backgr. ?  [● Keep            ][ Remove            ] │
╞══════════════════════════════════════════════════════╡
│ Reflections → Noise → Upscale 2×                   ▸ │
│ Output     JPEG 98 · Desktop                       ▸ │
│                                10.2 GB to download ? │
└──────────────────────────────────────────────────────┘
 status bar, unchanged:    [ Download 10.2 GB, then upscale ]
```

The tag sits where `Low light` has it: after the name, before the value
(`FixList.svelte:358-360`). Once the model is installed the value reads `WindowSeat`. After
two finished runs of this plan the cost line shows a time.

### The popover

230 px, as every row popover. Head, model, sizes, one line of facts, one note, link (drawn with
`Large` chosen):

```
│ [✓] Reflections         Labs  WindowSeat · 13.5 GB ▾ │
│                     ┌──────────────────────────────┐ │
│ [ ] Low light       │ Reflections                  │ │
│ [ ] Blur            │ Model  WindowSeat            │ │
│ [ ] JPEG artifacts  │ [ Small ][ Medium ][● Large ]│ │
│ [✓] Noise           │ Labs · 13.5 GB download ·    │ │
│ [ ] Colour          │ needs 16 GB of GPU memory    │ │
├─────────────────────│ Removes what the glass       │─┤
│ RESULT              │ reflects: you, the room,     │ │
│ Size ?     [ Same ][│ buildings behind you. The    │ │
│ Quality ?  [● Quick │ brightness of the photo can  │ │
│            LocalSR P│ change a little.             │ │
│ Backgr. ?  [● Keep  │         See it on this photo │ │
│                     └──────────────────────────────┘ │
```

The segments are the app's own: `.seg-inline.strength-switch` (`src/styles.css:2091`), as
Stabilise and fix strength use them. On a 12 GB card `Large` is disabled and `Medium` is the
one chosen on the tick:

```
│ [✓] Reflections         Labs  WindowSeat · 10.2 GB ▾ │
│                     ┌──────────────────────────────┐ │
│                     │ Reflections                  │ │
│                     │ Model  WindowSeat            │ │
│                     │ [ Small ][● Medium ][░Large░]│ │
│                     │ Labs · 10.2 GB download ·    │ │
│                     │ needs 12 GB of GPU memory    │ │
```

No new CSS.

### The preview patch

```
 model installed, not run here   ⠿ [ Original ][ Reflections ][ Noise ][ 2× ]  [ Update preview · about 14 s ]
 no time measured yet            ⠿ [ Original ][ Reflections ][ Noise ][ 2× ]  [ Update preview ]
 running                         ⠿ [ Original ][◌ Reflections ][ Noise ][ 2× ]  Reflections · 7 s
 done                            ⠿ [ Original ][ Reflections ][ Noise ][● 2× ]
 model missing                   ⠿ [ Original ][ ↓ Reflections ][ Noise ][ 2× ]  [ Download 13.5 GB and preview ]
```

The frame is dashed while the patch waits or runs, as today.

### The Plan sheet's row

```
│ Reflections        WindowSeat                        │
│                    Large · Labs                      │
```

No arrows, no `Change…`.

### The Model library, group `Fix noise, blur, JPEG, colour`, a 12 GB card

After the group's own rows, with the markup of a family in `Edit with a prompt`
(`.list-head`, `styles.css:4408`; `.row`, `ModelLibrary.svelte:996-1032`):

```
 WindowSeat              Removes reflections from photos taken through glass
 ┌──────────────────────────────────────────────────┐
 │ Small  Q2                                 7.9 GB │
 │ Needs 8 GB of GPU memory · Labs                  │
 ├──────────────────────────────────────────────────┤
 │ Medium  Q3                               10.2 GB │
 │ Needs 12 GB of GPU memory · Labs       Installed │
 │ [ Chosen ]                                       │
 ├──────────────────────────────────────────────────┤
 │ Large  Q4                                13.5 GB │
 │ Needs 16 GB of GPU memory · Labs                 │
 └──────────────────────────────────────────────────┘
```

All three are always listed, also one that does not fit: three rows are not worth a
`Show 1 more…` line.

## When it shows, and its states

`features` is `snapshot.engine?.features`; `sizes` is `dereflectModels(snapshot.edit)`, the
catalog's WindowSeat bundles; "stored" means the step is in `settings.step_stages`; `device`
is the graphics the editing runtime uses (`editDevice`, `editing.ts:127`), not the device of
the run: the step runs where Edit runs.

| | `Reflections` |
| --- | --- |
| Shows when | the task is Upscale & restore on a photo (`task` is `upscale` or `denoise`), `features` has `image_dereflect` and `sizes` is not empty |
| Also shows when | the step is stored, whatever the engine and the catalog list |
| Never | a video; Edit; no task chosen |
| Content `Illustration` | shown as for a photo (a framed drawing behind glass is a use of it) |
| Several files | one size for every photo of the start; a video in the same queue ignores it (`active_step_stages`, `job_plan.rs:260`) |

| State | Row | Foot, Start, patch |
| --- | --- | --- |
| Not ticked | checkbox, name, `Labs` | nothing about the model |
| Ticked, size not downloaded | value `WindowSeat · 10.2 GB` (Medium, the size a tick stores on a 16 GB card); row `title` ends ` · 10.2 GB download` | plan line has `Reflections`; cost line `10.2 GB to download`; Start `Download 10.2 GB, then upscale` (`then restore` at Same size); patch chip `↓ Reflections` and the button `Download 10.2 GB and preview` |
| Downloading | value `WindowSeat`; the popover stays usable. While Start waits for the download, the job that follows uses the size that is checked when it begins; choosing another size no longer waits for this file (as Quality in Edit, `fast-edit-and-large-marks.md`, "States") | the status bar's download line; a second Start is refused with `Wait for the download to finish.` |
| Ready | value `WindowSeat` | nothing; the patch offers `Update preview` |
| Download failed or offline | value `WindowSeat · 10.2 GB` | the failure line of any download, with its retry; Start waits for the model. A part that was fetched is kept and the next try continues from it (`withKeptBytes`, `plan.ts:649`) |
| Not enough disk space | as "not downloaded" | the download's own sentence (`disk_room.rs:183`) |
| Size removed in the library while ticked | as "not downloaded"; the stored size stays | |
| Another size chosen in the popover | value and cost follow at once; nothing downloads until Start | |
| Not available on this computer, not ticked | checkbox disabled, row dimmed (`.fix-row.disabled`), row `title` from the Copy table | |
| Not available on this computer, stored | the row stays ticked and can be unticked; the value does not open; the same `title` | Start is not blocked: the engine refuses the job at once with its memory text, as any job |
| The stored size is too heavy here, a smaller one fits | ticked; the value opens with the stored size still checked, its facts line reading `Too heavy for this computer`; row `title` `Large needs 16 GB of GPU memory. Choose a smaller size.` | as above |
| Engine lacks the feature, stored | ticked, can be unticked; the value does not open; row `title` `This engine cannot remove reflections. Update LocalSR.` | the host refuses the start: `This engine cannot run Reflections. Update LocalSR.` (`validate_step_stages_engine`, `commands.rs:5361`) |
| Locked (`settingsLocked`) | disabled with the body's `fieldset`; the value stays readable and does not open | |
| Running | | `Step 1 of 3 · Reflections` in the viewer, the status bar and on the plan line; under it `Preparing WindowSeat · Q4.`, then `1 of 2 tiles · ETA ≈ 0:12` |
| Cancelled while it runs | | the job stops inside the tile; nothing of the step is kept |
| Same size, nothing else ticked | | plan line `Reflections`; no `Nothing to run`; Start `Restore selected`; the file ends in `_dereflected` |

"Not available on this computer" is `dereflectFit(sizes, capabilities, device) === 'none'`:
there is no `device`, or `dereflectSizeFit` is `too_heavy` for every size. The numbers are the
catalog's `min_vram_gb` and `min_unified_memory_gb` of each bundle, as for Edit. The window
adds no rule of its own, so the Mac's limits are whatever the catalog says once it is
measured.

## Order

`Dust & scratches → Reflections → Low light → Background → Blur, JPEG, Noise, Colour → Upscale → Faces`.

The step can change the brightness of the picture a little and looks at it in tiles of its
short edge. That decides every place:

| Against | Reflections runs | Reason |
| --- | --- | --- |
| Dust & scratches | after | The marks are painted on the picture as it is, and the model then gets a photo without foreign marks. A bright scratch could otherwise be taken for part of a reflection. |
| Low light | before | 1. Low light judges the brightness of the whole photo; a bright reflection (a lit room in a night window, a ceiling light on a museum case) is not part of the scene and should be gone before that. 2. The step's own 6 to 8 levels are then part of what Low light sees and of what its slider is set against. 3. The preview patch follows the Low light slider in 0.2 s only when nothing costly runs after it: with Reflections after Low light, every slider step would ask for a new tile of 12 s. Not measured on dark photos; see "What may not work as drawn". |
| Backgr. | before | The subject is found on the picture; a reflected photographer across the subject would bend its outline. The model then also never gets a picture with a new transparent area. |
| Blur, JPEG artifacts, Noise | before | The VAE softens fine detail and changes grain and compression blocks. Fixes that ran first would have part of their work undone; after it they work on the picture as it will be. A step row can only run before all fixes or after the main model (`stepStage`, `src/lib/steps.ts:130-133`), so "between the fixes" is not on offer anyway. |
| Colour | before | DDColor colours the picture it is given: a framed black-and-white print is cleared of its reflection first. |
| Upscale | before | The model sees every tile at 768 px. After a 4× upscale the tiles would be far larger and be worked on at a fraction of their size, which would throw away what the upscaler made. Before it, whatever the model changes goes into an upscaler that is built for soft input. |
| Faces | before | As every fix. Faces after the upscale also repairs small faces that the VAE softened. |

In the registry that is phase `cleanup` between `repair` and `lowlight`
(`src/localsr/core/steps.py`, the `repair` and `lowlight` entries). The orders 3, 4 and 5 are
taken, so the engine task renumbers: `repair` 3, `dereflect` 4, `lowlight` 5,
`remove_background` 6, or any numbers in that sequence. The window reads the place from
`steps.json` (`fixRowOrder`; `activeStepStages`, `plan.ts:205`), so list, plan line and patch
follow without code of their own.

## Copy

| Where | String |
| --- | --- |
| Row | `Reflections`, tag `Labs` |
| Row `title` | `Removes reflections from a photo taken through glass: a shop window, a car window, a museum case, a picture frame.` and, while the chosen size is missing, the final stop replaced by ` · 10.2 GB download` (the stored size's download) (as `rowTitle` does for Low light, `FixList.svelte:191-193`) |
| Row `title`, not available, a graphics card that is too small | `Not available on this device: Reflections needs a graphics card with 8 GB of memory.` (the smallest size's `min_vram_gb`) |
| Row `title`, not available, a Mac that is too small | `Not available on this Mac: Reflections needs 16 GB of memory.` (the smallest size's `min_unified_memory_gb`; the number here is an example) |
| Row `title`, not available, no graphics the runtime uses | `Not available on this device: Reflections needs Apple Silicon or a CUDA or ROCm graphics card.` |
| Row `title`, the stored size is too heavy | `Large needs 16 GB of GPU memory. Choose a smaller size.` |
| Row `title`, engine without the feature | `This engine cannot remove reflections. Update LocalSR.` |
| Row value | `WindowSeat` · `WindowSeat · 13.5 GB` while the chosen size is missing and not downloading |
| Value `title` | `WindowSeat · Large`, and ` · 13.5 GB` while missing |
| Value, accessible name | `Reflections options, WindowSeat · 13.5 GB` (the popover's `label`, then the visible value; the popover group is `Reflections options`) |
| Popover head | `Reflections` |
| Popover, model line | `Model` `WindowSeat` |
| Segments | `Small`, `Medium`, `Large` (radios; the group's accessible name is `Model size`) |
| Segment `title`, fits | `7.9 GB download · needs 8 GB of GPU memory · may remove strong reflections only partly` · `10.2 GB download · needs 12 GB of GPU memory` · `13.5 GB download · needs 16 GB of GPU memory`; `Installed` in place of the download once it is on disk; on a Mac `needs 16 GB of memory` for Small and for Medium; Large is not offered on a Mac |
| Segment `title`, does not fit (disabled) | `Needs 16 GB of GPU memory.` · on an 8 GB Mac `Needs a Mac with 16 GB of memory.` · Large, which has no Mac number: `Not offered on a Mac.` |
| Popover, facts line | `Labs`, then `13.5 GB download` while missing, then `needs 16 GB of GPU memory`, joined with ` · ` as a fix's line is (`FixList.svelte:323-334`); on a Mac that it fits but mostly fills, `Needs most of the memory` (`EDIT_FIT_LABELS.heavy`, `editing.ts:86`); for a stored size that does not fit, `Too heavy for this computer` |
| Popover, note | `Removes what the glass reflects: you, the room, buildings behind you. The brightness of the photo can change a little.` and, while Small is chosen, ` Small may remove strong reflections only partly.` |
| Popover link | `See it on this photo`, when a photo is open and the preview patch is on offer |
| Fix tip, photo, row offered, added before the Low light sentence | ` Reflections (Labs) removes what a pane of glass reflects in a photo taken through it: a shop window, a car window, a museum case, a picture frame. It runs before the other fixes, and the brightness of the photo can change a little. A photo of a reflection itself, in a mirror or on water, is left mostly as it is. The Small size may remove strong reflections only partly.` |
| Fix tip, measured sentence, a card with its own memory | ` Measured on a 16 GB graphics card: about 12 seconds for each part of the photo; most photos take two parts.` |
| Fix tip, measured sentence, Mac | ` Measured on a 16 GB Mac with Small: about 2 minutes 40 seconds for each part of the photo; most photos take two parts.` |
| Fix tip, added when not available | ` It is not available on this device: it needs a graphics card with 8 GB of memory.` and the two other forms of the row's `title` |
| Plan line | `Reflections` |
| Plan line, accessible name | `Plan: Reflections, Noise, Upscale 2×` |
| Plan sheet row | stage `Reflections`, name `WindowSeat`, note line `Large · Labs` (with ` · Needs most of the memory` or ` · Too heavy for this computer` when that applies) |
| Cost line | `10.2 GB to download` (the sum, when other models are missing too) · a time, only once measured on this computer |
| Start | `Download 10.2 GB, then upscale` · `Download 10.2 GB, then restore` at Same size |
| Step label while running | `Step 1 of 3 · Reflections` |
| Status detail while running | `Preparing WindowSeat · Q4.`, then `1 of 2 tiles · ETA ≈ 0:12` (the existing texts, `workerEvents.ts:264`, `:332`) |
| Step chip after a job | `Reflections`, `title` `The picture with the reflections removed` |
| Patch chip | `Reflections`; done `title` `After Reflections · 12 s`; missing `↓ Reflections`, `title` `WindowSeat is not downloaded.` |
| Patch button | `Update preview · about 14 s` · `Update preview` before a time is known · `Download 10.2 GB and preview` |
| Engine, not enough free memory (suggested; shown in `Last error`) | `Reflections needs about 12.9 GB of free graphics memory, and 9.4 GB is free now. Close other apps that use the graphics card and start again, or choose a smaller size in the Reflections row.` |
| Library, family head | `WindowSeat`, then `Removes reflections from photos taken through glass` |
| Library row | name `Small`, `Medium` or `Large`, small `Q2`, `Q3` or `Q4`; second line `Needs 8 GB of GPU memory · Labs` (on a Mac `Needs 16 GB of memory`; when it does not fit `Needs a Mac with 16 GB`, as the edit rows, `ModelLibrary.svelte:1009-1015`); right the size and `Installed`, `Waiting`, `Downloading` or `Failed`; the pill `Chosen` on the size the ticked row uses |
| Library details, head | `WindowSeat · Q4` (the catalog `name`); under it `Removes reflections · 3 files` |
| Library details, text | `Removes reflections from photos taken through glass, for the Reflections fix. WindowSeat is an add-on by its authors for Qwen Image Edit 2509; LocalSR merged the two and made three sizes of the result. It works without a prompt. Small may remove strong reflections only partly.` |
| Library facts | `Download` `13.5 GB` · `Needs` `16 GB GPU memory` (on a Mac `16 GB memory`) |
| Library details, list | License `Apache-2.0`, author and Source from the catalog; `Format` `GGUF Q4 · 3 files`; integrity and rights as an edit model; the `Labs` pill |
| Library buttons | `Download 13.5 GB` · `✓ Installed · integrity checked before use` · `Remove from this computer`. No `Use for this job`. |
| Library, under Remove while the ticked row uses this size | `Reflections uses this model. Removing it means downloading 13.5 GB again.` (the existing line, `ModelLibrary.svelte:2011-2013`) |
| Library, `Installed` group | name `WindowSeat · Q4`, role `Removes reflections · 3 files` |
| File name, alone at Same size | `IMG_2041_dereflected.jpg` |
| `CHANGELOG.md`, 0.7.0 | `**Remove reflections (Labs).** A photo gets a Reflections row in the Fix list, after Dust & scratches. Tick it for a photo taken through glass (a shop window, a car window, a museum case, a picture frame): what the glass reflects is removed before the other fixes and the upscale, with WindowSeat. It needs no prompt. The model comes in three sizes, 7.9, 10.2 and 13.5 GB, chosen in the row; LocalSR picks the largest one you already have that fits, else Medium where it fits, else Small, and downloads it with the first start that uses it. Most photos take two tiles of about 12 seconds each on a 16 GB graphics card, and about 2 minutes 40 seconds each on a 16 GB Mac, where Small and Medium run (Large is not offered on a Mac). The brightness of the photo can change a little, and Small may remove strong reflections only partly. The preview patch has a Reflections chip that updates when you click Update preview. On Mac and Linux, with a graphics card of 8 GB or more or a Mac with 16 GB; not on Windows yet. Not for video, and not saved in recipes.` |

Sizes read `7.9 GB`, `10.2 GB` and `13.5 GB`, as `formatBytes` prints them. Memory reads `16 GB of GPU
memory`, the catalog's `min_vram_gb`, in the words the edit rows use; the measured 12.9 GiB
appears only in the engine's own text.

## Behaviour

### The sizes (new `src/lib/dereflect.ts`, pure)

```ts
export const DEREFLECT_STEP = 'dereflect';
export const DEREFLECT_FEATURE = 'image_dereflect';
export const DEREFLECT_FAMILY = {
  id: 'windowseat-reflection',
  label: 'WindowSeat',
  summary: 'Removes reflections from photos taken through glass',
};

/** The catalog's bundles for the step, smallest first; empty on an older host. */
export function dereflectModels(edit: Pick<EditSetup, 'step_models'>): EditModel[];
/** `Small`, `Medium`, `Large`: by place among the family's sizes, smallest first. */
export function dereflectSizeName(model: EditModel, models: readonly EditModel[]): string;
/** `Q4`: the quantization's first two characters, for the library's small label. */
export function dereflectTech(model: Pick<EditModel, 'quantization'>): string;
/** `editFitFor` on the editing device; `unknown` without a memory reading. */
export function dereflectSizeFit(model: EditModel, capabilities: CapabilityInfo,
  device: DeviceInfo | undefined): Fit;
/**
 * The size a tick stores: the largest installed one that fits; else the largest whose fit is
 * `runs`; else the largest that fits at all (`heavy`); undefined when none fits.
 */
export function dereflectDefault(models: readonly EditModel[], capabilities: CapabilityInfo,
  device: DeviceInfo | undefined): EditModel | undefined;
/** The size the stored entry names, when the catalog still has it. */
export function dereflectChosen(models: readonly EditModel[],
  entry: StepStageSelection | undefined): EditModel | undefined;
/** `{ step: 'dereflect', model_id }`. No params. */
export function dereflectStage(model: EditModel): StepStageSelection;
/** `none`: no editing device, or no size fits it. `some`: at least one fits. */
export function dereflectFit(models: readonly EditModel[], capabilities: CapabilityInfo,
  device: DeviceInfo | undefined): 'some' | 'none';
/** Where it cannot run and what it needs, for the row's title and the Fix tip. */
export function dereflectNeed(models: readonly EditModel[],
  device: DeviceInfo | undefined): { where: string; need: string };
/** `needs 16 GB of GPU memory`, `needs 16 GB of memory` on a Mac. */
export function dereflectNeeds(model: EditModel, device: DeviceInfo | undefined): string;
```

A device without a memory reading counts as able, as for Low light. `dereflectDefault` skips
no size by its name: the catalog's minimums are the whole rule.

### The row (`src/lib/fixRows.ts`)

- `STEP_ROWS`, `LABS_ROWS` and `COMMON_ROWS` (`fixRows.ts:96`, `:298`, `:300`) gain
  `'dereflect'`.
- `copyForRow` (`:315`) gets the case with the Copy table's label and `title`.
- `FixRow` gains `sizes?: true`: the row's value is its model, and its popover chooses among
  the model's sizes. `fixRows` (`:401`) sets it for the step, with `source: 'step_stage'` and
  `tag: 'Labs'`. The step needs a model, so the row is offered only when `modelled` lists it
  or it is stored; `FixList` passes `DEREFLECT_STEP` in `modelled` when `sizes` is not empty
  (`FixList.svelte:97-100`) and counts the step in `storedSteps` (`:86-88`).

### The row in `FixList.svelte`

- New props `capabilities` and `stepModels` (`snapshot.edit.step_models ?? []`), passed from
  `EnhancePanel.svelte:693-715`. The device is `editDevice(capabilities, settings)`.
- Ticking, in `toggleRow` (`:217-242`): `updateSettings({ step_stages:
  withStepStage(settings.step_stages, 'dereflect', dereflectStage(dereflectDefault(…))) })`,
  which stores `{ step: 'dereflect', model_id: 'windowseat_q3' }` on a 16 GB card. Unticking passes `null` and
  forgets the size, as Low light forgets its strength. Other entries keep their place.
- A fourth value branch beside those at `:374`, `:415` and `:478`: `ticked && row.sizes`.
  Trigger: `fix-value`, the value of the Copy table, the chevron. `disabled` when
  `settingsLocked`, when the engine lacks the feature, or when no size fits.
- Popover content, in order: `.fix-pop-head`; `.fix-pop-model`; `<div class="seg-inline
  strength-switch" role="radiogroup" aria-label="Model size">` with one `role="radio"` button
  per size, `aria-checked`, `class:active`, `title`, `on:keydown={radioGroupKeydown}`, and
  `disabled` for a size whose fit is `too_heavy` unless it is the stored one; one
  `.fix-pop-note` with the facts line; one `.fix-pop-note` with the note; `.fix-pop-change`
  with the link.
- A click on a segment: `updateSettings` with `dereflectStage(size)`. The popover stays open.
  Nothing downloads.
- `isRowDisabled` (`:181`) and `rowTitle` (`:187`): the rows of the states table. An unticked
  row on a computer where no size fits is disabled; a stored one keeps an enabled checkbox.
- `fixTipFor` (`:278`) takes whether the row is offered, whether it fits and its need, and
  adds the Copy table's sentences for a photo in front of Low light's.
- The link calls `seeFixOnPhoto('dereflect')`; the action's argument widens by that key
  (`EnhancePanelActions`, `src/lib/enhancePanel.ts`; `App.svelte:4358`). It shows when
  `patchLink === 'photo'`, installed or not.

### The plan

- `stepStageRow` (`plan.ts:381`): a step that needs a model first looks among the step
  bundles, `resolvePlan`'s new option `stepModels`: the bundle whose `model_id` the entry
  names and whose `task` is the step's `model_task`. Found, the stage is `kind: 'dereflect'`,
  `role: 'step'`, `label` from the registry, `editModel: bundle`, with `installed`,
  `canDownload`, `needsFile` and `sizeBytes` as the `edit_addon` stage sets them
  (`plan.ts:325-334`). Not found (the catalog lost the id), `missingStage`, and Start waits.
- Because the stage carries an `editModel`, the cost line, `Download 10.2 GB, then upscale`,
  the download line, the patch's `↓` chip and `stepStagesReady` work as they are. Nothing is
  wired by hand.
- The host's planner does the same in `step_stage_row` (`job_plan.rs:342`) with
  `edit_model_id`; the parity fixture covers it.
- `PlanStage['kind']` (`plan.ts:149-165`) gains `'dereflect'`.

### Names

`src/lib/planLine.ts` (`stageStepName`, `:48`): kind `dereflect` is `Reflections`.
`src/lib/jobSteps.ts` (`stepName`, `:30`) returns the same; `resultStepChips` uses the Copy
table's `title`. `src/PlanSheet.svelte:90-103`: the row's name is `DEREFLECT_FAMILY.label`
for a stage of this kind, ahead of the `stage.editModel` branch, which would print the family
id; its note (`:111-115`) is `dereflectSizeName`, `Labs` and the fit label, not the Edit
task's `editFit`. `src/lib/workerEvents.ts:264`: `modelDisplayName` finds a step bundle by
its id, so the detail reads `Preparing WindowSeat · Q4.`.

### Model library (`src/ModelLibrary.svelte`)

- `stepBundles` is `dereflectModels(snapshot.edit)`. The family is listed in the `fix` group,
  after its rows, when `features` has `image_dereflect`; the group's count (`:343-348`) grows
  by the sizes listed. With the feature missing, an installed size is listed under
  `Installed` only.
- Rows and details reuse the edit bundle's markup and its `selectedEdit` pane (`:1648-1830`)
  with three changes for a bundle of this kind: the head and text of the Copy table; no
  `Largest edit here` fact and no `Use for this job`; the `Labs` pill.
- `selectedEdit` (`:413`) also finds an id among `stepBundles`. `installedEditModels`
  (`:235`) includes installed step bundles, so the `Installed` group, its count and
  `installedBytes` hold them; their role line is the Copy table's.
- `Chosen` is on the size that `dereflectChosen` returns while the row is ticked.
- Download, verification and removal are the commands of an edit bundle. The three sizes are
  one family, so the VAE and the conditioning file are fetched once and survive the removal
  of one size while another is installed (`remove_bundle_in`, `src-tauri/src/editing.rs:788`).
- The edit group, `EDIT_FAMILIES` and `recommendAnyEditModel` never see these bundles: the
  host keeps entries with a `kind` out of `edit.models`.

## Time and progress

- **Before a run.** The cost line shows a time only from this computer's own runs: two
  finished jobs with the same plan, size of model and hardware.
- **Units.** `work_profile` (`queue_timing.rs:5`) counts a job's work in the upscaler's tiles.
  A job whose stages include `dereflect` is counted in this step's tiles in their place:
  `dereflect_tiles(width, height)`, 2 for a 12 MP photo and for 1024 × 768, 5 for 4000 × 1000. The step is the
  slow part of such a job, and photos from one camera have one tile count, so the time of the
  last runs is the time of the next. The key stays the whole request, so a plan with and
  without the step never share a time.
- **One mirror of the tile rule.** New `src-tauri/src/dereflect.rs`: `dereflect_grid(width,
  height)` returns the tile side and the tiles' places; `dereflect_tiles` is their number.
  The engine writes `tests/fixtures/dereflect_grid.json` (a dozen sizes with their grids) from
  its own function, and a host test reads the same file. The window has no copy of the rule.
- **While it runs.** The stage reports `completed_tiles` and `total_tiles` with the remaining
  seconds after each tile; the status line is the existing one. Loading the model is part of
  the first tile, so the first remaining time appears after it.
- **What the time line shows** for a 12 MP photo on the measured card, `Noise` and 2× Quick:
  nothing on the first two starts, then a time: about 23 s for the two tiles of any size and
  the rest of the plan. Alone at Same size, about 23 s. A 24 MP photo has two tiles too.

## Preview patch

- The chip sits where the step runs: after `Original` and `Dust & scratches`, before
  `Low light`. Nothing is added to `VIDEO_ONLY_KINDS` (`src/lib/previewPatch.ts:135`).
- **The square must show what the job will make there.** The engine lays the job's own tiles
  over the whole photo, runs the ones the square touches (one in most places, two or four
  where it lies on an overlap) and blends them as the job does. The model always gets a whole
  tile: a 384 px square alone holds too little of a reflection to remove it.
- **Kept tiles.** The engine keeps finished tiles per file, model and tile; the host notes
  them as it notes Low light's analyses (`analyses`, `src-tauri/src/patch_preview.rs:67`).
  Moving the square inside a tile, a new strength of another row, another upscaler: the step
  is not run again and counts 0 s.
- **Never by itself under `Automatic`.** In `request_checked` (`patch_preview.rs:369`) a
  `dereflect` step with a tile to run makes the request wait for a click, whatever its time:
  measured, it is the tiles to run times this device's seconds per tile, which is above
  `AUTO_SECONDS` anyway; not measured, it would count 0 and run, so it is held by kind. The
  button's time is the sum of the steps that would run and is left out while this step's time
  is not known.
- Under `Always update by itself` it runs, as that setting says, also after a move of the
  square. Under `Update when I click` nothing changes.
- A click on `Update preview` (`force: true`) runs the step and then the steps after it. A
  move of the square or a job that starts stops a running tile.
- While the step waits, the chips after it have no picture and the frame is dashed: the later
  steps would otherwise be shown on a picture the job never makes.
- Model missing: chip `↓ Reflections`, later chips without a picture, the button
  `Download 10.2 GB and preview` (the stored size's download; `patchMissingStage` also takes a step's own bundle). These follow from the plan stage (`patchChips`,
  `previewPatch.ts:184`); `PatchPlanEntry.modelName` is `WindowSeat` for this kind
  (`patchPlanEntries`, `:149`).
- With `Low light` ticked too, its slider still moves the patch in 0.2 s once the square has
  been run: the tile is kept, and only the brightening is mixed again.
- Two models (`Try on this photo`): both sides share the step and its kept tiles.
- The step's graphics memory is given back when its tiles are done, before the next step of
  the patch loads its model.

## Several photos

- `Upscale all N` sends the one stored size with every photo. Each photo is a job of its own
  with its own tiles and its own progress.
- A job with this step never joins a photo batch: `image_batch_key`
  (`src-tauri/src/worker.rs:776`) answers none for it. Today a lone stage with a model and no
  parameters would be batched, which is the case of this step alone at Same size.
- The download is asked once for the start, whatever the number of photos.
- A video in the same queue ignores the tick.
- A photo without a reflection still costs its tiles and its brightness can still change a
  little. The row is a choice for the start, not per photo, as every row.

## Recipes and workflows

- **Recipes.** The row and its size are not saved, set or compared. `buildRecipe`
  (`App.svelte:4624`), `recipeSettingsPatch` and `recipeMatches` (`src/lib/recipes.ts`) are
  not touched. A recipe keeps its ✓ whatever the row says. The row joins Stabilise, Dust &
  scratches, Low light, Scan and Backgr. when recipes save `step_stages` ("Later").
- **Workflows.** None ticks it, and no card mentions it: `Recommended` holds what was run on
  test pictures and held (`previews-and-recipes.md`, "The four"), and a workflow that asks for
  8 GB of graphics memory and a download of 8 GB or more would not apply on most computers.

## Keyboard and accessibility

- Tab order in the Fix list: the `Reflections` checkbox, then its value (a button,
  `aria-expanded`), then the next row. The tag is text.
- Opened from the keyboard, the popover puts focus on its first control, the `Small` segment
  (`Popover.svelte:108-110`), as the Stabilise popover does with `Light`. Left, Right, Up,
  Down, Home and End move and choose (`radioGroupKeydown`, `App.svelte:3106`); they pass over
  a disabled size and wrap at the ends. Choosing by key writes the setting and starts no
  download. Tab goes to `See it on this photo`. Escape closes and returns focus to the value.
- Each segment's facts are in its `title` and, for the checked one, in the facts line as text.
  A disabled segment cannot take focus, so what the larger sizes need is also in the library,
  which is reached from the foot's `Models…`.
- The disabled row's reason is in its `title` and, for keyboard and screen-reader users, in
  the Fix tip. The download is said in text on the cost line and on Start; the row's
  ` · 10.2 GB` and the chip's `↓` repeat it and are never its only place.
- `Update preview` is a button in the patch tab's status region, reached by Tab after the
  chips; the running step's seconds are announced there as today.
- The checked segment is told by `aria-checked` and the raised background, in high contrast
  by the inset ring. Nothing is told by colour alone, and nothing animates.

## Engine and host contract

What the window relies on. The engine task owns these files; the names in the first two rows
are proposals where the task has not fixed them. Check the list when it merges.

| Item | Needed |
| --- | --- |
| Registry (`src/localsr/core/steps.py`, exported to `src-tauri/resources/steps.json`) | `id="dereflect"`, `media=("image",)`, `phase="cleanup"`, an order between `repair` and `lowlight`, `needs_model=True`, `in_image_pipeline=True`, `label="Reflections"`, `stage_label="Removing reflections"`, `required_feature="image_dereflect"`, `model_task="dereflect"`, no parameters. Not `in_recipe_stages`, not `dev_only` when it ships. |
| Catalog (`src/localsr/core/edit_catalog.json`) | three entries with `kind: "step_model"` and `task: "dereflect"`, family `windowseat-reflection`: `model_id`, `name` (`WindowSeat · Q4`), `quantization`, three files with the roles `diffusion`, `vae` and `conditioning` (the VAE with the file name and hash of the Qwen bundles), `min_vram_gb` and `min_unified_memory_gb` from measurements, Apache-2.0 with author and source, `automated_download_allowed`. Entries with a `kind` stay out of `edit_catalog()`. |
| Feature | `image_dereflect` is listed only when the bundled runtime has the options the step needs (`--cond-file`, `--one-step`) and the catalog's memory numbers for this platform exist. The step always uses the bundled runtime, never one chosen under `Choose runtime…`. |
| Stage sent | `{"kind": "dereflect", "step": "dereflect", "model_id": …}` with the paths of the three files, among the stages before the fixes (`image_pipeline_stages`, `commands.rs:6427`), after `repair`, before `lowlight` |
| The picture | same size, bit depth, colour profile and metadata; a picture with transparency keeps it; a photo smaller than a tile is handled by the engine and comes back at its own size |
| Tiles | the grid of `tests/fixtures/dereflect_grid.json`; progress after each tile; cancel stops inside a tile within about two seconds |
| Memory | before loading, the engine compares the size's need with the free graphics memory and refuses with one sentence (Copy table); the memory is given back when the stage ends |
| Patch | the square equals the job's picture there; finished tiles are kept per file, model and tile and given up on `patch_release` and before a job; a request that runs no tile answers `cached: true` |
| Photo batches | never (`image_batch_key`) |

Host, generic and unchanged: the feature gate (`validate_step_stages_engine`,
`commands.rs:5361`); download, verification and removal of an edit catalog entry; `start_edit`
already refuses an entry with a `kind` as the model to edit with (`editing.rs:263`, `:282`).

Host, to change:

| Place | Change |
| --- | --- |
| `editing.rs` (`SPEED_ADDON_KIND`, `:77`; `addons_in`, `:210`) | `STEP_MODEL_KIND`; `step_models_in`; `EditSetup.step_models` beside `addons` (`:138`). An entry is never in two lists. |
| `job_plan.rs` (`step_stage_row`, `:342`) | the bundle branch, with `edit_model_id` |
| `commands.rs` (`validate_step_stages`, `:5306`) | a `dereflect` entry must name a step bundle whose `task` is the step's; no parameters |
| `commands.rs` (`image_pipeline_stages`, `:6427`) | the stage with the three files' paths; a start with a file missing is refused with `Choose or download the required models before starting.` |
| `commands.rs` (`output_ending`, `:6693`) | `_dereflected` for a restore job with no model and no fix whose steps include `dereflect`, after the `_brightened` case; with Low light ticked as well, `_dereflected` wins (it runs first) |
| `worker.rs` (`image_batch_key`, `:776`) | none for a job with a `dereflect` stage |
| new `dereflect.rs`; `queue_timing.rs` (`work_profile`, `:5`) | the grid; the units of a job with the step |
| `patch_preview.rs` | the kept tiles in the book; the step's seconds per tile and device; the wait under `auto`; `PatchStep` for an edit bundle's id |

## Components and files

New: `src/lib/dereflect.ts`, `src/lib/dereflect.test.ts`, `src-tauri/src/dereflect.rs`,
`tests/fixtures/dereflect_grid.json`.

| File | Change |
| --- | --- |
| `src/lib/types.ts` | `EditModel.kind` gains `'step_model'`, `EditModel.task?: string` (`:77-101`); `EditSetup.step_models?: EditModel[]` (`:111-117`) |
| `src/lib/fixRows.ts` | the three sets, `copyForRow`, `FixRow.sizes`, the `modelled` rule |
| `src/lib/plan.ts` | `PlanStage['kind']`; `stepStageRow`; `resolvePlan`'s option `stepModels` |
| `src/lib/planLine.ts`, `src/lib/jobSteps.ts`, `src/lib/previewPatch.ts` | the names; the chip's `title`; `modelName` |
| `src/lib/workerEvents.ts` | `modelDisplayName` for a step bundle |
| `src/lib/enhancePanel.ts` | `seeFixOnPhoto` takes `'dereflect'` |
| `src/FixList.svelte` | the props, the row's value and popover, the disabled and `title` rules, the tip |
| `src/EnhancePanel.svelte` | passes `capabilities` and `stepModels` to `FixList` (`:693-715`); `stageName` (`:268`) for the download line |
| `src/PlanSheet.svelte` | name and note of the `dereflect` row |
| `src/App.svelte` | `stepModels` into `resolvePlan`; `seeFixOnPhoto` (`:4358`) |
| `src/ModelLibrary.svelte` | the family in the `fix` group, its details, `Installed`, the counts |
| `src/lib/demo.ts` | the catalog split (`:27-28`): entries of kind `step_model` to `edit.step_models` |
| `src-tauri/src/editing.rs`, `job_plan.rs`, `commands.rs`, `worker.rs`, `queue_timing.rs`, `patch_preview.rs`, `types.rs`, `lib.rs` | the host changes above |
| `e2e/fake-host.ts` | `patchSteps` (`:243`) orders `dereflect` after `repair` and before `lowlight`, and holds it `stale` until `force`; `edit.step_models` with the scenario's `installed` list |
| `e2e/fixtures.ts` | scenarios `glass`, `glassMid`, `glassSmall` |
| Docs | `CHANGELOG.md` under 0.7.0; `KNOWN_LIMITATIONS.md` (Labs, the platforms, the memory, brightness can change a little, Small can miss strong reflections, a seam can show, photos only); `docs/architecture/steps.md`; `docs/model-licenses.md` and `THIRD_PARTY_NOTICES.md` (WindowSeat and Qwen Image Edit 2509, Apache-2.0, the merge by LocalSR); `docs/models/README.md`; `docs/platforms.md` (not on Windows yet) |

Engine files (the parallel task, not edited for this spec): `src/localsr/core/steps.py`,
`steps.json`, `edit_catalog.json`, the step's module, `src/localsr/worker/server.py`,
`image_job.py`, `patch_preview.py`, `scripts/refresh_edit_catalog.py`, their tests.

Not touched: `src/lib/stepRows.ts`, `src/lib/recipes.ts`, `src/lib/workflows.ts`,
`src/lib/fixStages.ts`, `src/lib/editing.ts`, `src/Popover.svelte`, `src/PreviewPatch.svelte`,
`src/styles.css`, `src-tauri/resources/model-catalog.json`, `workflows.json`.

## Implementation checklist

### Tasks

Each ends with `./local-ci.sh frontend` green, and `rust` or `pytest` where it touches them.

| # | Task | Touches | Done when |
| --- | --- | --- | --- |
| RF0 | Engine (parallel): the step, the three catalog entries, the feature, the job stage with tiles and progress, the memory check, the patch's tiles, the grid fixture. Check it against "Engine and host contract". | the engine files above | The pytest cases below pass; `scripts/export_desktop_steps.py --check` passes. |
| RF1 | Host: `step_models` in the edit setup, the plan row, the entry's validation, the stage, `_dereflected`, no batch; the parity fixture | `editing.rs`, `job_plan.rs`, `commands.rs`, `worker.rs`, their tests | The host cases below pass. |
| RF2 | Host: the grid mirror and the units (failing test first) | `dereflect.rs`, `queue_timing.rs` | The grid test reads the engine's fixture; the timing cases pass. |
| RF3 | Window, pure: `dereflect.ts`, the row, the plan stage, the names | `lib/dereflect.ts`, `fixRows.ts`, `plan.ts`, `planLine.ts`, `jobSteps.ts`, `previewPatch.ts`, `workerEvents.ts`, `demo.ts`, their tests | vitest cases "reflections" pass. |
| RF4 | Window: the row and its popover in `FixList`; the states; the tip; the Plan sheet row | `FixList.svelte`, `EnhancePanel.svelte`, `PlanSheet.svelte`, `App.svelte`, `App.test.ts` | App.test block "Reflections" passes. |
| RF5 | Library: the family, its details, `Installed` | `ModelLibrary.svelte`, `ModelLibrary.test.ts` | The block "WindowSeat" passes. |
| RF6 | Patch: the wait under `auto`, the kept tiles, the button's time | `patch_preview.rs`, `fake-host.ts`, `preview-patch.e2e.ts` | The host and e2e patch cases pass. By hand in `npm run tauri dev`: the patch waits, a click runs one tile, moving the square inside it costs nothing, a Low light slider on top follows. |
| RF7 | e2e, the shots, docs | `e2e/fixtures.ts`, `enhance-panel.e2e.ts`, `downloads.e2e.ts`, `library.e2e.ts`, `screens.e2e.ts`, docs | e2e green on Chromium and WebKit at both sizes; no existing baseline differs. By hand on the Linux machine: a shop-window photo of 12 MP with Noise and 2× gives the result the patch showed, in 2 tiles; the first Start downloads and then runs; a second run shows a time on the cost line. The hand checks of "What may not work as drawn" are written down. |

### pytest (RF0, in the engine task)

| Test | Expected |
| --- | --- |
| `test_steps_registry.py::test_dereflect_is_a_photo_cleanup_step` | phase `cleanup`, order after `repair` and before `lowlight` and `remove_background`, `needs_model`, `model_task` `dereflect`, no parameters, not in recipes, not dev-only |
| `test_dereflect.py::test_feature_follows_the_runtime` | `image_dereflect` is listed with a runtime whose help has the flags and left out with one that lacks them |
| `::test_grid_matches_the_fixture` | the grids of `tests/fixtures/dereflect_grid.json`; never more than 4 tiles per axis, never less than 64 px of overlap, no tile side under 768 |
| `::test_size_depth_profile_and_alpha_are_kept` | an RGBA 16-bit picture with a profile comes back with its size, depth, profile and alpha (a stub runtime) |
| `::test_it_runs_after_repair_and_before_low_light` | with `repair`, `dereflect`, `lowlight` and a noise fix in one job, each gets the output of the one before |
| `::test_progress_and_cancel` | one progress event per tile with `completed_tiles` and `total_tiles`; cancel during a tile ends the job and keeps nothing |
| `::test_too_little_free_memory_is_refused_before_loading` | the sentence of the Copy table, and the runtime is not started |
| `::test_catalog_entries_are_no_edit_models` | `edit_catalog()` lists none of the three; each has the three roles and both memory fields |
| `test_patch_preview.py::test_the_dereflect_square_equals_the_job` | the patch's pixels equal the job's picture at that region, within two levels, also on an overlap |
| `::test_moving_the_square_inside_a_tile_runs_nothing` | the second request starts no runtime and answers `cached: true` |

### Host (`cargo test`)

| Test | Expected |
| --- | --- |
| `editing.rs`, the embedded catalog | `models` has the nine bundles, `addons` the Lightning entry, `step_models` the three sizes with `task` `dereflect`; a `start_edit` with `windowseat_q4` as `model_id` is refused |
| `editing.rs::removing_a_size_keeps_the_files_another_size_uses` | the VAE and the conditioning file survive while a second size is installed |
| `job_plan.rs::dereflect_follows_repair_and_precedes_low_light` | real registry and catalog: kind `dereflect`, role `step`, `edit_model_id` `windowseat_q4`, the bundle's bytes while missing, 0 when installed; absent for a video task |
| parity fixture (`UPDATE_JOB_PLAN_FIXTURE=1`, `lib/jobPlanParity.test.ts`) | new cases: a photo with `dereflect` missing and installed; with `repair`, `dereflect`, `lowlight` and `remove_background`; alone at Same size; an entry that names an unknown id; stored on a video task |
| `commands/tests.rs::a_dereflect_entry_must_name_one_of_its_sizes` | `cidnet_lowlight`, a Qwen edit bundle and the Lightning add-on are refused as its model; an entry with `params` is refused |
| `commands/tests.rs::reflections_alone_is_named_dereflected` | `_dereflected.jpg`; with Low light as well `_dereflected`; with a fix `_denoised`; with an upscale `_upscaled_2x` |
| `worker/tests.rs::a_job_with_reflections_is_never_batched` | two equal lone `dereflect` jobs at Same size are dispatched one by one |
| `dereflect.rs::the_grid_is_the_engines` | every case of `tests/fixtures/dereflect_grid.json` |
| `queue_timing` tests, `a_job_with_reflections_is_counted_in_its_tiles` (written first) | 12 units for 4032 × 3024 and 2 for 1024 × 768 whatever the upscaler's tile size; two finished 12 MP runs give a third a time; the same plan without the step has another key |
| `patch_preview` tests, `reflections_wait_for_a_click` | mode `auto`, no time measured: the request is `stale` with no seconds; with 12 s measured, `stale` with the sum; `force` runs; mode `live` runs |
| `patch_preview` tests, `a_kept_tile_costs_nothing` | a second position inside the same tile estimates 0 s for the step and runs by itself under `auto` when the rest is fast; a position in another tile waits again |

### vitest

`lib/dereflect.test.ts`

| Case | Expected |
| --- | --- |
| `dereflectModels` | the three sizes, smallest first; `[]` without `step_models` |
| `dereflectSizeName`, `dereflectTech` | `Small` `Q2`, `Medium` `Q3`, `Large` `Q4` |
| `dereflectDefault`, a 16 GiB card | `windowseat_q3` (Medium; Large stays a choice); with only `windowseat_q2` installed, `windowseat_q2`; with q2 and q3 installed, `windowseat_q3`; with q4 installed, `windowseat_q4` |
| `dereflectDefault`, 12 GiB; 8 GiB; 6 GiB; no editing device | q3; q2; undefined; undefined |
| `dereflectDefault` on a Mac | 16 GB: q3; 24 GB: q3; 64 GB: q3 (Large has no Mac number); 8 GB: undefined |
| `dereflectDefault`, a device without a memory reading | the largest |
| `dereflectFit` | `some` at 8 GiB, `none` at 6 GiB and without a device |
| `dereflectNeed` | the three forms of the Copy table: a card, a Mac, no device |
| `dereflectStage`, `dereflectChosen` | `{ step: 'dereflect', model_id: 'windowseat_q3' }` and back; an unknown id gives undefined |

`lib/fixRows.test.ts`: a photo with the feature and the sizes has the rows `repair`,
`dereflect`, `lowlight`, `blur`, `jpeg`, `noise`, `colour`; `dereflect` is `step_stage`,
`Labs`, `common`, has `sizes`; no row for a video, without the feature, without sizes; a row
when stored without the feature; `splitFixRows` shows no `More fixes`.
`lib/plan.test.ts`: `resolvePlan` puts the stage after `repair` and before `lowlight` with
`editModel`, `installed` false and the bundle's bytes; `pendingDownloads` counts them once;
`stepStagesReady` is false until installed; an entry with an unknown id is a missing stage.
`lib/planLine.test.ts`, `lib/jobSteps.test.ts`: `Reflections`; the chip's `title`.
`lib/previewPatch.test.ts`: the entry `Reflections` with `modelName` `WindowSeat`; a `missing`
step gives `↓ Reflections`. `lib/editing.test.ts`: the demo snapshot's `edit.models` and
`edit.addons` hold none of the three; `recommendAnyEditModel` never returns one.

`App.test.ts`, block "Reflections"

| Case | Expected |
| --- | --- |
| photo, feature and sizes, a 16 GiB card | checkbox `Reflections` second in the group `Fix`, unticked, with `Labs`; `About Fix` holds the tip's sentences and the measured one |
| video selected; feature not listed; no `step_models`; Edit | no such checkbox |
| tick | `saveSettings` gets `step_stages: [{ step: 'dereflect', model_id: 'windowseat_q3' }]`; value `WindowSeat · 10.2 GB`; plan line `Reflections → Upscale 4×` |
| tick with `windowseat_q2` installed | `model_id: 'windowseat_q2'`; value `WindowSeat`; no cost line entry |
| model missing | cost line `10.2 GB to download`; Start `Download 10.2 GB, then upscale`; the row's `title` ends ` · 10.2 GB download` |
| the popover | `Model` `WindowSeat`; radiogroup `Model size` with `Large` checked (stored); the facts line `Labs · 13.5 GB download · needs 16 GB of GPU memory`; the note |
| press `Small` | `model_id: 'windowseat_q2'`; value `WindowSeat · 7.9 GB`; cost line `7.9 GB to download`; the popover stays open; no download call |
| a 12 GiB card | the tick stores `windowseat_q3`; `Large` is disabled with its `title` |
| a 6 GiB card | checkbox disabled, the `title` of the Copy table, the tip's added sentence |
| a 6 GiB card, step stored | ticked, enabled, the value does not open |
| a 12 GiB card, `windowseat_q4` stored | the value opens, `Large` is checked and enabled, the facts line reads `Too heavy for this computer`, the row `title` asks for a smaller size |
| feature not listed, step stored | ticked, the `title` `This engine cannot remove reflections. Update LocalSR.` |
| untick, tick again | `step_stages: []`, then the default size again |
| `repair`, `lowlight` and `remove_background` stored beside it | ticking and unticking leave them; plan line `Dust & scratches → Reflections → Low light → Background → …` (the photo has marks) |
| Same size, nothing else | plan line `Reflections`; no `Nothing to run`; Start enabled |
| job running, `stage_started` then a progress event | `Step 1 of 2 · Reflections`; `Preparing WindowSeat · Q4.`; `1 of 2 tiles · ETA ≈ 0:12`; checkbox disabled (the message flow is in `workerEvents.test.ts`) |
| Plan sheet | row `Reflections`, name `WindowSeat`, note `Large · Labs`; no arrows, no `Change…` |
| applying a recipe; `Use workflow` | `step_stages` is not in the saved patch; the row keeps its tick |
| `See it on this photo` | the patch is on with the `Reflections` chip pressed |

`ModelLibrary.test.ts`, block "WindowSeat": with the feature, the `fix` group ends with the
head `WindowSeat` and three rows in the order Small, Medium, Large, each with `Labs`, and its
count is three higher; without the feature, none of them and the old count; no row in `Edit
with a prompt`; details have the Copy table's head and text, `Download 13.5 GB`, no
`Use for this job`, no `Largest edit here`; installed, `Remove from this computer` and, while
the ticked row uses it, the warning line and the `Chosen` pill; installed without the feature,
listed under `Installed` only.

### e2e (Playwright)

Scenarios in `e2e/fixtures.ts`: `glass` (`ready` plus `image_dereflect`,
`stage_params_and_masks` and `patch_preview`, `devices: 'cuda'`, `memoryGb: 16`, no size
installed, `output_directory` set), `glassMid` (`glass` with `memoryGb: 12`) and `glassSmall`
(`glass` with `memoryGb: 6`).

`enhance-panel.e2e.ts`, new:

| Case | Expected |
| --- | --- |
| `Reflections: ticking fills the plan and the cost and moves no other row` | `glass`: plan line starts `Reflections`, cost line `10.2 GB to download`, Start `Download 10.2 GB, then upscale`; the tops of the rows under it and of the Result block are where they were (± 0.5 px) |
| `Reflections: the arrow keys choose a size and the cost follows` | opened with Enter, the popover has focus on `Small`; Right gives `Medium` and `10.2 GB to download`, End `Large` and `13.5 GB to download`, Home `Small` and `7.9 GB to download`; nothing is downloaded; Escape returns focus to the value |
| `Reflections: a size that does not fit is passed over` | `glassMid`: `Medium` is checked after the tick; Right from `Medium` gives `Small`, and End gives `Medium` |
| `Reflections: nothing is cut at 1024 × 700 and at interface_scale 125` | `scrollWidth <= clientWidth` for the name, the tag and the value `WindowSeat · 13.5 GB` (Large chosen) at both window sizes; at interface_scale 125 the value may end in an ellipsis and its `title` holds it; the popover and its three segments are inside the window |
| `Reflections: a card with too little memory has the row disabled with its reason` | `glassSmall` |
| `Reflections: Windows and a video have no row` | scenarios `windows` and `video` |

`preview-patch.e2e.ts`, new: `Reflections waits for Update preview and then runs` (`glass`
with the size installed: the chip after `Original`, the frame dashed, the button; after the
click the chip has a picture and the later chips follow); `a missing size offers its download`
(`↓ Reflections`, `Download 10.2 GB and preview`).

`downloads.e2e.ts`, new: `Start with the Reflections model missing` (one status line `…, then
upscale`, one percentage for the three files; the job starts when the fake download ends).

`library.e2e.ts`, new: `the WindowSeat sizes at both window sizes` (nothing in the rows or the
details is cut).

`eta.e2e.ts`, new: `a job with Reflections shows its tiles` (`1 of 2 tiles` in the status
bar).

### `@visual` baselines

- New in `screens.e2e.ts`: `panel-reflections` (`glass`, the row ticked, `WindowSeat ·
  10.2 GB`, `10.2 GB to download`), `panel-reflections-sizes` (`glassMid`, the popover open,
  `Medium` checked, `Large` disabled) and `library-reflections` (`glass`, the `fix` group
  scrolled to the family, `Large` selected). Twelve files over the four projects
  (`chromium-1024`, `chromium-1440`, `webkit-1024`, `webkit-1440`).
- No existing baseline changes. The shared `FEATURES` does not list `image_dereflect`, so no
  Fix list gets a new second row, the `fix` group of the library keeps its rows and its
  count, and `panel-lowlight` (scenario `dim`) keeps Low light second.
- A differing old baseline is a bug: a changed panel shot means the row leaked past its
  "shows when" rule; a changed library shot or count means a step bundle reached `edit.models`
  or was listed without the feature.
- None is unavoidable.

## Later

| Part | Appears when | Where and how |
| --- | --- | --- |
| Windows | the bundled runtime there has the flags | nothing in the window: the engine lists the feature |
| The original's detail kept where nothing was removed | the engine can tell the changed places from the unchanged | no control; the engine now keeps full detail outside the reflections (a masked mix), so this row is done |
| The same brightness as before | the engine matches the result's levels to the original outside the reflection | no control |
| A job that uses the patch's tiles | the engine keeps them past the start | the first tiles of a job after a preview cost nothing |
| A split time | the host records a step's seconds apart from the job's | the cost line adds the step's tiles to the rest of the plan, so a first run with another upscaler already has a time |
| A hint `· through glass?` | a detector exists | right of the unticked row, as the board's hints (`enhance-panel.md:1039`) |
| The row in recipes | recipes save `step_stages`, and the row has left Labs | `in_recipe_stages`, `recipeSettingsPatch`, `recipeMatches` |
| One VAE file for WindowSeat and Qwen | the host shares files between families | 254 MB less to fetch for someone who edits with Qwen |
| Video | never with this model: 12 s per tile and frame | |

## What may not work as drawn

- **Large photos are seen reduced.** The model sees every tile at 768 px, so a 12 MP photo
  (tiles of 3024 px) is seen at a quarter of its size. The engine keeps the photo's full detail
  outside the reflections (a masked mix), so the UI carries no "softer for large photos" line;
  the brightness can change a little, which is the one neutral sentence the copy keeps.
- **A square on an overlap.** Two tiles overlap by 64 px or more, and a 384 px square can touch
  both: `Update preview` then says about 23 s, not 12.
- **A reflection is a whole-picture thing; the patch is 384 px.** It shows whether texture
  and sharpness survive, and poorly whether the photographer is gone. The step chips after a
  job show the whole picture.
- **The first preview is slower than its number.** The seconds per tile come from earlier
  tiles; a run that has to load 13 GB first takes longer.
- **Low light after Reflections** is reasoned, not measured. A night photo may clear worse
  than its brightened copy. Check three dark photos through glass both ways in RF7; if the
  brightened one wins, the two orders swap in the registry and nothing in the window changes,
  but the Low light slider then asks for a new tile at every step.
- **The patch's Low light looks at the photo as decoded.** The job's Low light analyses the
  photo after Reflections; the patch has only the tiles around the square. With a large
  bright reflection the square's brightness can differ a little from the job's.
- **JPEG artifacts after the VAE.** The round trip smears compression blocks off their 8 px
  grid, and the JPEG fix is trained on the grid. Check one strongly compressed photo in RF7.
- **Faces sharpens what is left.** A reflected face that was only half removed is a face to
  the Faces step.
- **A seam.** One was seen once. Nothing in the UI can repair it; `KNOWN_LIMITATIONS.md`
  says so.
- **Large on a Mac.** Large has `min_unified_memory_gb` 0 (not on a Mac). The window treats a
  size with no Mac number as too heavy: Large is disabled there with `Not offered on a Mac.`,
  its library row reads `Not offered on a Mac · Labs` and its fact `Needs` reads `Not on a Mac`.
- **An 8 GB card.** Small's 7.8 GiB leaves 0.2 GiB on a card that also draws the desktop. If
  the catalog says `min_vram_gb` 8, such a card gets the row and may be refused at every
  start; if it says 10, it gets the disabled row. The engine task decides from a measurement.
- **"Fits" is the catalog against the card's total.** Free memory is checked only at the
  start, by the engine. A browser with video open can make a 16 GB card refuse `Large`.
- **The time line is rough across photo sizes.** A job is counted in this step's tiles; the
  rest of the plan grows with the megapixels instead. Two runs on 1024 px photos predict a
  12 MP photo's upscale too short.
- **The cost of a second size.** The cost line says a bundle's whole size, also when the VAE
  and the conditioning file are already there from another size: 0.3 GB too much.
- **The fold.** The photo list grows by one 30 px row, seven rows in all. At 1024 × 700
  `Backgr.` is further under the edge of the scrolling body.
- **A long row.** `Reflections`, `Labs` and `WindowSeat · 10.2 GB` fill the row at 340 px. At
  `interface_scale: 125` the value is cut with an ellipsis as long model names are; its
  `title` and the cost line hold all of it.
- **A long plan line.** `Dust & scratches → Reflections → Low light → Background → Noise →
  Upscale 4×` does not fit and is cut as long lines are today.
- **Every photo of a start pays.** A queue of 40 photos with the row ticked is 40 times two
  to three minutes on the measured card, also for the photos without glass.
- **`Reflections` may be read as mirrors and water.** The row's `title` and the tip name the
  glass; the row itself does not.

## Open questions

Each has a default the spec builds.

1. **The name.** `Reflections` (built), as the Fix list names problems; or `Remove
   reflections`, the research's name, which says what happens and is longer than every other
   row.
2. **The size on the tick.** Decided by the owner: the largest size already installed that
   fits, else Medium where it fits, else Small (built). Large stays a choice in the popover.
3. **Macs in 0.7.0.** Decided: the row follows the catalog's Mac numbers, which now exist
   (Small 16 GB, Medium 16 GB since the measurement of 2026-11-30, Large none).
4. **Photos above 2900 px.** Closed: the authors' tiling (squares of the short edge) is used,
   and the engine keeps full detail outside the reflections, so no copy says "softer".
5. **Windows.** Decided: no row in 0.7.0 (built).
6. **`Always update by itself`.** The patch then runs this step by itself too (built), as
   the setting says; or this step always waits for a click.
