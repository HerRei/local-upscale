# Low light

Build spec for LocalSR 0.7.0, on `w/070-lowlight` (from `rc/0.7.0`). It fills the place
`docs/design/enhance-panel.md` reserved for an `Exposure` row (lines 73 and 1036) and follows
that spec's layout, copy rules and components, and the format of
`docs/design/scan-and-background.md` and `docs/design/tools-wave.md`.
Line numbers refer to `cca761c1`; every reference also names its function or its text. Paths
are relative to `desktop/` unless they start with `docs/`, `src/localsr/`, `tests/` or
`scripts/`. Layout notation as in `enhance-panel.md`: 340 px, 16 px padding.

One tool: **`Low light`**, a Labs row in the Fix list of a photo. It brightens a photo taken in
too little light with HVI-CIDNet before the other fixes and the upscale. Its value is a
strength from 10 to 100 %, set with a slider in the row's popover.

The engine is built in parallel in this worktree and was not committed when this was written
(2026-11-29). The spec uses the names given for it and does not touch its files:

| | Name |
| --- | --- |
| Step id, plan stage kind | `lowlight` |
| Catalog model | `cidnet_lowlight` |
| Model task (the catalog `purposes` entry) | `lowlight` |
| Engine feature | `image_lowlight` |
| Parameter | `lowlight_strength`, a number from 0 to 1, default 0.5 |

Measured on 2026-11-29 (given to this spec, not run again for it), M1 Pro:

| | |
| --- | --- |
| Model | HVI-CIDNet, MIT, 7.9 MB |
| How it runs | once on a copy of about 1.9 MP; a guided filter carries brightness and colour to full size; no seams |
| A 12 MP photo | about 1.2 s on the M1 Pro's graphics; about 7 s on the CPU (DirectML, OpenVINO and NPU devices run it there) |
| Graphics memory | about 7.5 GB in all (the catalog estimate, `vram_estimate_mb` 7450, prints as 7.8 GB); the lighter analysis (1333 × 1000 pixels) saves little of it. A Mac with 16 GB runs it, an 8 GB Mac does not. The analysis size is a pixel count (1600 × 1200, 1.92 MP), so a square photo needs no more |
| 100 % | a night scene looks lit by day: mean brightness 46 to 190 |
| 50 % | night stays night: 46 to 99; a photo that is already lit gets about 13 % brighter |
| A new strength | about 0.2 s, the model does not run again |
| Boost above 100 % | needs a new analysis of about 1 s |

What exists and is not rebuilt: `step_stages` in the settings and the start request, a step's
plan row with its model in both planners (`stepStageRow`, `src/lib/plan.ts:380`;
`src-tauri/src/job_plan.rs:260`), download on Start (`pendingDownloads`, `plan.ts:623`), Start
waiting for a step's model (`stepStagesReady`, `plan.ts:258`), a step running alone at Same
size (`hasStepWork`, `src/App.svelte:1006`), a Fix row ticked by a step (`STEP_ROWS`,
`src/lib/fixRows.ts:78`), the Labs tag (`LABS_ROWS`, `fixRows.ts:151`), the row popover
(`src/Popover.svelte`), the slider (`.range-row`, `src/styles.css:2518-2535`, as JPEG quality
uses it in `src/OutputSheet.svelte:126-144`), the patch that mixes a strength again without
its model (`step_base`, `src-tauri/src/patch_preview.rs:306`; `_remix`,
`src/localsr/worker/patch_preview.py:627`), the patch's whole-picture pass for Colour
(`_colour_planes`, `patch_preview.py:746`), and a step's model under `Installed` in the library
(`isStepModel`, `plan.ts:664`; `src/ModelLibrary.svelte:187`).

## Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Name | `Low light`. | The Fix list names what is wrong with the picture (`Blur`, `Noise`, `Dust & scratches`), and the model is trained for pictures taken in too little light, not for exposure in general. `Exposure` on the board would promise darkening too. |
| Where | A Fix row on a photo, second in the list: after `Dust & scratches`, before `Blur`. | The list is in run order (`fixRowOrder`, `fixRows.ts:217`); see "Order". |
| Labs | The row carries the `Labs` tag, as `Stabilise` and `De-flicker` do. The catalog model is `support_tier: "labs"`, so the Plan sheet and the library say `Labs` as well. | One convention (`enhance-panel.md:1038`). It is new, measured on one machine, and needs more memory than any other fix. |
| Value **(deviation)** | The strength as a number, `50%`. Its popover holds a slider, 10 to 100 % in steps of 5. Blur, JPEG artifacts and Noise have three named stops. | The right amount depends on how dark the photo is: three stops cannot fit both a night street and a dim room. A new strength costs 0.2 s, so the preview can follow the slider. `tools-wave.md` already puts "a strength slider" in the same popover under "Later", and the row value already prints amounts as `55%` (`strengthLabel`, `fixRows.ts:57`). |
| Slider range | 10 to 100 %. No 0. | At 0 the step runs and changes nothing; unticking does that. |
| Default | Unticked. Ticking starts at 50 %. Unticking forgets the strength. | Nothing ticks itself (`size-decides.md:46`). At 50 % night stays night and a lit photo changes little, so a first tick cannot ruin a picture. Forgetting follows fix strength (`tools-wave.md`, "Unticking"). |
| Boost | Not offered in 0.7.0. | 100 % already turns night into day. Boost needs a new analysis for every change, so the slider could no longer be followed, and it raises noise further. See "Later". |
| Order | `Dust & scratches`, `Low light`, `Background`, then Blur, JPEG, Noise, Colour, the upscale, Faces. Registry: phase `cleanup`, order 4. | See "Order". |
| Model | HVI-CIDNet is the step's one model, chosen by the row. No `Change…`. | As BiRefNet and MI-GAN (`scan-and-background.md`, "Backgr. model"). |
| Download | With the first start that has the row ticked. Nothing downloads on the tick. The size is in the row's value, the cost line and the Start label. | The rule of every fix. |
| Video | No row. | The step's `media` is `image`. A video in the same queue ignores the tick (`active_step_stages`, `job_plan.rs:260`). |
| A device that cannot run it | The row stays, disabled and unticked, with the reason in its `title` and in the Fix tip. | Rows never move (`enhance-panel.md`, "Rows never move"). A hidden row would look like a missing feature; the reason tells the user that another device in the Plan sheet can run it. |
| The lighter analysis | Not shown anywhere. | The engine chooses it; it is no choice of the user and has no control. |
| Preview patch | A chip `Low light`. While the slider moves, the patch follows it once the photo has been analysed. | The measured 0.2 s. |
| Plan line | `Low light`; with another strength than 50 %, `Low light (80%)`. | Fix strength adds its amount only when it is not the default (`tools-wave.md`, "Strength in the plan line"). |
| File name | Alone at Same size, the result ends in `_brightened`. | `_cutout` and `_repaired` exist for the same case (`output_ending`, `src-tauri/src/commands.rs:6674`); `_denoised` would be wrong. |
| Recipes | Not saved. Applying a recipe or a workflow leaves the row as it is. | The existing rule: recipes save `fix_stages` with their strength and no `step_stages` (`scan-and-background.md`, "Recipes, workflows"; `tools-wave.md`, "Recipes"). `in_recipe_stages` stays false. |
| Workflow `Low-light phone photo` | Stays denoise only. Its card gains one grey line that points to the row. | See "Recipes and workflows". |
| Fixtures | The e2e `FEATURES` (`e2e/fixtures.ts:3`) stays. Two new scenarios list `image_lowlight`. | No existing screenshot changes. |

## Layout

### Photo, Low light ticked, model not downloaded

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
│ [✓] Low light                   Labs    50% · 8 MB ▾ │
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
│ Low light → Noise → Upscale 2×                     ▸ │
│ Output     JPEG 98 · Desktop                       ▸ │
│                                   8 MB to download ? │
└──────────────────────────────────────────────────────┘
 status bar, unchanged:      [ Download 8 MB, then upscale ]
```

The tag sits where `Stabilise` has it: after the name, before the value
(`src/FixList.svelte:267-269`). Once the model is installed the value reads `50%`.

### The popover

230 px, as every row popover. Head, slider, model, notes, link:

```
│ [✓] Low light                         Labs     50% ▾ │
│                     ┌──────────────────────────────┐ │
│ [ ] Blur            │ Low light                    │ │
│ [ ] JPEG artifacts  │ Strength                 50% │ │
│ [✓] Noise           │ ━━━━━━━━━━━━━●────────────── │ │
│ [ ] Colour          │ Model  HVI-CIDNet            │ │
├─────────────────────│ Labs                         │─┤
│ RESULT              │ At 100 % a night scene looks │ │
│ Size ?     [ Same ][│ lit by day. Grain in the     │ │
│ Quality ?  [● Quick │ dark parts gets a little     │ │
│            LocalSR P│ stronger: tick Noise if it   │ │
│ Backgr. ?  [● Keep  │ shows.                       │ │
│                     │         See it on this photo │ │
│                     └──────────────────────────────┘ │
```

The slider is the app's own: `.range-row` with `.range-head` (label left, value right) and a
native `<input type="range">` tinted by `accent-color: var(--control-accent)`. No tick marks,
no number field. At most one new CSS rule: the space between the slider and the `Model` line
inside a row popover.

### The preview patch

```
 analysed, all done      ⠿ [ Original ][ Low light ][ Noise ][● 2× ]
 while the slider moves  ⠿ [ Original ][● Low light ][ Noise ][ 2× ]
 model missing           ⠿ [ Original ][ ↓ Low light ][ Noise ][ 2× ]  [ Download 8 MB and preview ]
```

### The Plan sheet's row

```
│ Low light          HVI-CIDNet                        │
│                    50% · Labs                        │
```

No arrows, no `Change…`.

## When it shows, and its states

`features` is `snapshot.engine?.features`; `model` is the catalog model whose `purposes`
include `lowlight`; "stored" means the step is in `settings.step_stages`; `device` is the
device of the run (`activeDevice`, `App.svelte:1708`).

| | `Low light` |
| --- | --- |
| Shows when | the task is Upscale & restore on a photo (`task` is `upscale` or `denoise`), `features` has `image_lowlight` and the catalog has `model` |
| Also shows when | the step is stored, whatever the engine and the catalog list |
| Never | a video; Edit; no task chosen |
| Content `Illustration` | shown as for a photo |
| Several files | one strength for every photo of the start, each photo analysed by itself; a video in the same queue ignores it |

| State | Row | Foot, Start, patch |
| --- | --- | --- |
| Not ticked | checkbox, name, `Labs` | nothing about the model |
| Ticked, model not downloaded | value `50% · 8 MB`; row `title` ends ` · 8 MB download` | plan line starts `Low light`; cost line `8 MB to download`; Start `Download 8 MB, then upscale` (`then restore` at Same size); patch chip `↓ Low light` and the button `Download 8 MB and preview` |
| Downloading | value `50%` | the status bar's download line; a second Start is refused with `Wait for the download to finish.` |
| Ready | value `50%`; the popover opens | nothing; the patch chip fills in |
| Download failed or offline | value `50% · 8 MB` | the failure line of any download, with its retry; Start waits for the model |
| Model removed under `Installed` while ticked | as "not downloaded" | |
| Not available on this device, not ticked | checkbox disabled, row dimmed (`.fix-row.disabled`), row `title` `Not available on this device: Low light needs about 7.8 GB of graphics memory.` (on a Mac `Not available on this Mac: Low light needs 16 GB of memory.`, on the CPU `… needs about 10 GB of memory.`) | |
| Not available on this device, stored | the row stays ticked and can be unticked; the value reads the strength and does not open; the same `title` | Start is not blocked: the engine tries, and a job that runs out of memory ends with the engine's memory message, as any job does |
| Engine lacks the feature, stored | ticked, can be unticked; the value does not open; row `title` `This engine cannot brighten dark photos. Update LocalSR.` | the host refuses the start: `This engine cannot run Low light. Update LocalSR.` (`validate_step_stages_engine`, `commands.rs:5358`) |
| Locked (`settingsLocked`) | disabled with the body's `fieldset`; the value stays readable and does not open | |
| Running | | `Step 1 of 3 · Low light` in the viewer, the status bar and on the plan line |
| Same size, nothing else ticked | | plan line `Low light`; no `Nothing to run`; Start `Restore selected`; the file ends in `_brightened` |

"Not available on this device" is `lowLightFit(model, lowLightDevice(device, devices)) ===
'too_heavy'` (`fixRows.ts`). DirectML, OpenVINO and NPU devices run the model on the CPU, so
for them the CPU entry counts. On a GPU the catalog's `vram_estimate_mb` for `cidnet_lowlight`
(7450, the measured total need) is above the device's `total_memory` (`fitFor`, `plan.ts:133`);
on the CPU the system memory is below `LOWLIGHT_CPU_MEMORY`, about 10 GB (the CPU peak of about
3.67 GB per analysed megapixel at the lighter analysis, with the engine's half of the system
memory). A device without a memory reading counts as able. On a Mac the total is what the
engine reports for the Apple GPU, so a Mac with 16 GB has the row and an 8 GB Mac has it
disabled; a graphics card with 4 GB has it disabled, and so has a PC with 8 GB that runs it on
the CPU. The number in the `title` is `formatBytes(vram_estimate_mb × 1024²)`, `7.8 GB`, on a
GPU. The Plan sheet and the library mark the model only as too heavy, never as heavy: Safe
memory mode saves little of its need.

## Order

`Dust & scratches → Low light → Background → Blur, JPEG, Noise, Colour → Upscale → Faces`.

| Against | Low light runs | Reason |
| --- | --- | --- |
| Dust & scratches | after | The marks are painted on the picture as it is. A bright scratch on a dark photo would otherwise be part of what the model sees and of the edges the guided filter follows. |
| Backgr. | before | The subject of a dark photo is easier to find on the brightened picture, and Low light then needs no rule for a picture that already has transparency. Not measured; see "What may not work as drawn". |
| Blur, JPEG artifacts, Noise | before | Brightening raises noise slightly, and the Noise fix after it removes it (measured). The fixes then work on the picture the user will see. |
| Colour | before | DDColor guesses colours from a picture it can read. |
| Upscale, Faces | before | As every fix: at the original size. |

In the registry that is phase `cleanup`, order 4, between `repair` (3) and `remove_background`
(5) (`src/localsr/core/steps.py:392-420`). The window reads the place from `steps.json`
(`fixRowOrder`, `activeStepStages`, `plan.ts:204`), so list, plan line and patch follow the
registry without code of their own. Step rows have no arrows in the Plan sheet; the order is
fixed.

## Copy

| Where | String |
| --- | --- |
| Row | `Low light`, tag `Labs` |
| Row `title` | `Brightens photos taken in too little light. A photo that is already bright changes little.` and, while the model is missing, the final stop replaced by ` · 8 MB download` (as `rowTitle` does for Dust & scratches, `FixList.svelte:122-124`) |
| Row `title`, not available | `Not available on this device: Low light needs about 7.8 GB of graphics memory.`; on a Mac `Not available on this Mac: Low light needs 16 GB of memory.`; on the CPU `Not available on this device: Low light needs about 10 GB of memory.` |
| Row `title`, engine without the feature | `This engine cannot brighten dark photos. Update LocalSR.` |
| Row value | `50%` · `50% · 8 MB` while the model is missing (`formatBytes(model.size_bytes)`) |
| Value `title` | `50% · HVI-CIDNet`, and ` · 8 MB` while missing |
| Value, accessible name | `Low light options, 50%` (the popover's `label`, then the visible value, so the name holds the text on screen; the popover group is `Low light options`) |
| Popover head | `Low light` |
| Slider | label `Strength`, value `50%` at the right of the head |
| Popover, model line | `Model` `HVI-CIDNet` |
| Popover, first note | `Labs` |
| Popover, second note | `At 100 % a night scene looks lit by day. Grain in the dark parts gets a little stronger: tick Noise if it shows.` |
| Popover link | `See it on this photo`, when a photo is open and the preview patch is on offer |
| Fix tip, photo, row offered, added before the Dust & scratches sentence | ` Low light (Labs) brightens a photo taken in too little light before the other fixes work on it. At 50 % a night photo stays a night photo; a photo that is already bright changes little.` |
| Fix tip, added when not available | ` It is not available on this device: it needs about 7.8 GB of graphics memory.`; on a Mac ` It is not available on this Mac: it needs 16 GB of memory.`; on the CPU ` … it needs about 10 GB of memory.` |
| Plan line | `Low light` at 50 % · `Low light (80%)` |
| Plan line, accessible name | `Plan: Low light (80%), Noise, Upscale 2×` |
| Plan sheet row | stage `Low light`, name `HVI-CIDNet`, note line `50% · Labs` |
| Cost line | `8 MB to download` (the sum, when other models are missing too) |
| Start | `Download 8 MB, then upscale` · `Download 8 MB, then restore` at Same size |
| Step label while running | `Step 1 of 3 · Low light` |
| Step chip after a job | `Low light`, `title` `The picture after it was brightened` |
| Patch chip | `Low light`; done `title` `After Low light · 1.1 s`; missing `↓ Low light`, `title` `HVI-CIDNet is not downloaded.` |
| Patch button, model missing | `Download 8 MB and preview` |
| Library, `Installed` group | name `HVI-CIDNet`, role `Brightens dark photos in Low light`; the `Labs` pill in its details |
| Library details (the catalog's `description`) | `Brightens photos taken in too little light, for the Low light fix. It looks at a reduced copy of the whole photo and carries brightness and colour back to full size. Needs about 7.8 GB of graphics memory; on a Mac, 16 GB of memory or more.` |
| Library, under Remove while the row is ticked | `Low light uses this model. Removing it means downloading 8 MB again.` (the existing line, `ModelLibrary.svelte:2009-2013`) |
| Workflow card `Low-light phone photo`, new last line | `Too dark as well? Tick Low light (Labs) afterwards.` |
| File name, alone at Same size | `IMG_2041_brightened.jpg` |
| `CHANGELOG.md`, 0.7.0 | `**Brighten dark photos (Labs).** A photo gets a Low light row in the Fix list, after Dust & scratches. Tick it for a photo taken in too little light: it is brightened before the other fixes and the upscale, with HVI-CIDNet (8 MB, downloaded with the first start that uses it). The row's value is the strength, 50 % at first; click it for a slider from 10 to 100 %. At 50 % a night photo stays a night photo, at 100 % it looks lit by day, and a photo that is already bright changes little. The preview patch has a Low light chip and follows the slider. Brightening brings out some grain: tick Noise if it shows. It needs about 7.8 GB of graphics memory (a Mac with 16 GB) and is not offered on a device with less. Not for video, and not saved in recipes.` |

Amounts read `50%` as a value and `50 %` in a sentence, as fix strength has them (`55%`,
`40 % of the fix`). Sizes are what `formatBytes` prints for the catalog's bytes; 7.9 MB prints
`8 MB`.

## Behaviour

### The row (`src/lib/fixRows.ts`)

```ts
export const LOWLIGHT_STEP = 'lowlight';
export const LOWLIGHT_FEATURE = 'image_lowlight';
export const LOWLIGHT_PARAM = 'lowlight_strength';
export const LOWLIGHT_DEFAULT = 0.5;

/** A row whose value is an amount: its popover shows a slider. Percent on screen, 0..1 stored. */
export interface RowAmount {
  param: typeof LOWLIGHT_PARAM;
  name: 'Strength';
  min: 10;
  max: 100;
  step: 5;
  fallback: number;                       // LOWLIGHT_DEFAULT
}
export interface FixRow { /* … */ amount?: RowAmount }

/** The catalog model that serves the step (`servesStep`, plan.ts:226). */
export function lowLightModel(models: readonly CatalogModel[]): CatalogModel | undefined;
/** The entry's strength: `params.lowlight_strength` when that is a number from 0 to 1, else 0.5. */
export function lowLightStrength(entry: { params?: Record<string, unknown> } | undefined): number;
/** The entry to store; the model and the parameter are always written. */
export function lowLightStage(model: CatalogModel, strength: number): StepStageSelection;
/** `50%`. */
export function lowLightPercent(strength: number): string;
/** `Low light`, or `Low light (80%)` when the strength is more than 0.005 from 0.5. */
export function lowLightName(strength: number): string;
/** False only when the catalog's memory need is above the device's total (`fitFor`). */
export function lowLightFits(model: CatalogModel | undefined, device: DeviceInfo | undefined): boolean;
```

- `STEP_ROWS`, `LABS_ROWS` and `COMMON_ROWS` (`fixRows.ts:78`, `:151`, `:153`) gain
  `'lowlight'`. Being common, it never causes `More fixes`.
- `copyForRow` (`:160`) gets the case with the Copy table's label and `title`.
- `fixRows` (`:240`) gives the row `source: 'step_stage'`, `tag: 'Labs'` and `amount`. A step
  in `STEP_ROWS` that needs a model is offered only when `modelled` lists it or it is stored;
  `FixList` passes `LOWLIGHT_STEP` in `modelled` when `lowLightModel(models)` exists
  (`FixList.svelte:78-85`), and counts the step in `storedSteps` (`:74-76`).
- Ticking calls `updateSettings({ step_stages: withStepStage(settings.step_stages,
  'lowlight', lowLightStage(model, LOWLIGHT_DEFAULT)) })` in `toggleRow` (`:134-157`):
  `{ step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.5 } }`.
  Unticking passes `null`. Other entries keep their place.
- Nothing else is wired by hand: the plan row with its model, the cost line, the Start label,
  Start waiting for the model and the job at Same size come from the plan, as for Backgr.

### The row in `FixList.svelte`

- A third value branch beside the two at `:283` and `:324`: `ticked && row.source ===
  'step_stage' && row.amount`. Trigger: `fix-value`, the value of the Copy table, the chevron.
  `disabled` when `settingsLocked`, when the engine lacks the feature, or when
  `!lowLightFits(model, activeDevice)`.
- Popover content, in order: `.fix-pop-head`; a `.range-row` with `.range-head`
  (`<label for="lowlight-strength">Strength</label>`, `<b>` with the value) and
  `<input id="lowlight-strength" type="range" min="10" max="100" step="5">`;
  `.fix-pop-model`; two `.fix-pop-note` paragraphs; `.fix-pop-change` with the link.
- The slider's `value` is the draft while one exists, else `Math.round(lowLightStrength(entry) *
  100)`, held to 10..100.
- `on:input`: the draft becomes the slider's value; the row value and the head show it at
  once; `previewStepParams('lowlight', { lowlight_strength: value / 100 })`.
- `on:change` (release, and every key press): `updateSettings` with `lowLightStage(model,
  value / 100)`; the draft is cleared; `previewStepParams('lowlight', null)`. Closing the
  popover clears the draft the same way.
- `isRowDisabled` (`:108`) and `rowTitle` (`:112`): the "not available" and "engine lacks the
  feature" rows of the states table. An unticked row on a device that is too small is
  disabled; a stored one keeps an enabled checkbox.
- `fixTipFor` (`:190`) takes whether the row is offered and whether it fits, and adds the two
  sentences of the Copy table for a photo.
- The link calls `seeFixOnPhoto('lowlight')`; the action's argument widens to the patch's step
  key (`EnhancePanelActions`, `src/lib/enhancePanel.ts:250`; `App.svelte:4275`). It shows when
  `patchLink === 'photo'`, installed or not: with the model missing the patch itself offers
  `Download 8 MB and preview`. There is no `See an example`: a step's model has no example
  picture.

### Following the slider (`src/App.svelte`)

A new action `previewStepParams(step: string, params: Record<string, unknown> | null)` keeps a
draft for one step. It is a state of the window, not a setting: nothing is saved and the plan
is not asked again.

- `patchInput` (`App.svelte:3997-4005`) is built from the settings with the draft's parameters
  on that step.
- While a draft is set, the request carries `stageLimit`: the index of the `lowlight` stage in
  the patch plan plus one (`api.ts:590`; `patchRequestKey`, `src/lib/previewPatch.ts:233`).
  Only the brightening is mixed again; the fixes and the upscale after it wait.
- `syncPatch` (`App.svelte:4119`) sends such a request without the 400 ms wait, at most once
  every 100 ms, the last one always. It sends only when the slot already shows a finished
  `lowlight` step for this photo and position (`snapshot.runtime.patches`), that is, when the
  photo has been analysed. Before that the drag changes the numbers only. A request also waits
  until the one before it is answered (the stage is `done` again): the host takes a stage that
  is still running for one to run again and would hold the patch back as stale.
- The host treats the request as it treats a changed fix strength: the step is mixed from the
  engine's cache, counts 0 seconds and runs under `Automatic` and `Always update by itself`
  (`patch_preview.rs:419-458`). Under `Update when I click` the frame goes dashed and nothing
  follows, as that setting says.
- The patch shows the `Low light` chip during the drag without code of its own: the steps
  after it have no picture, and the newest finished step is shown (`shownStep`,
  `previewPatch.ts:221`).
- On release the setting is written, the draft goes, and the ordinary request for the whole
  plan follows after the usual 400 ms under the usual rule.
- A job that starts ends the draft with the patch.

### Names

`src/lib/planLine.ts` (`stageStepName`, `:48-97`): kind `lowlight` is
`lowLightName(lowLightStrength(entry))` with `amounts`, and `Low light` without (the patch's
chips, `patchPlanEntries`, `previewPatch.ts:149`). `src/lib/jobSteps.ts` (`stepName`, `:30`)
returns `Low light`; `resultStepChips` (`:146`) uses the Copy table's `title`.
`PlanStage['kind']` (`plan.ts:148-164`) gains `'lowlight'`. `src/PlanSheet.svelte`: the
row's name is the model's (the default branch, `:84-102`); its note line is
`lowLightPercent(…)` in front of the meta (`:104-146`), which already says `Labs` for a
`support_tier: 'labs'` model.

### Model library (`src/ModelLibrary.svelte`)

`isStepModel` (`plan.ts:664`) also answers true for a model with the purpose `lowlight`. That
keeps HVI-CIDNet out of every choosing group and count (`ModelLibrary.svelte:184`) and out of
Restore's and the fixes' candidates (`plan.ts:676-707`), and lists it under `Installed` once
it is on disk (`:187`, `:398`), where its licence and source can be read and it can be
removed. Its details are the generic pane of a step model: the description, `Download`
`8 MB`, licence `MIT` with author and source from the catalog, `File`, integrity, and the
`Labs` pill (`:1835-1837`). No `Scale`, `Speed`, `Memory while running` or `Architecture` line, no
`Use for this job`, no example picture. The warning under Remove is the existing one
(`selectedStep`, `:440-446`); it reads the registry's `label`, which must be `Low light`.

## Preview patch

- The chip sits where the step runs: after `Original` and `Dust & scratches`, before
  `Background` and the fixes. Nothing is added to `VIDEO_ONLY_KINDS` (`previewPatch.ts:135`).
- The square must show what the job will make there. The model therefore looks at the whole
  photo, reduced as the job reduces it, and the result is applied to the padded square, as
  Colour's planes are (`previews-and-recipes.md`, "Engine and host", "Colour"). The analysis
  is kept per file, model and analysis size, so moving the square does not run the model
  again.
- A new strength mixes again from that analysis and is announced with `cached: true`, so its
  time is not recorded as the model's (`patch_preview.rs:647-667`). Steps after it run again:
  their input changed.
- First use on a photo: the model's time is unknown, counts 0 and runs by itself under
  `Automatic`; after that the measured seconds decide, as for every step.
- Model missing: chip `↓ Low light`, later chips without a picture, the button
  `Download 8 MB and preview`. These follow from the plan stage (`patchChips`,
  `previewPatch.ts:184`).
- Two models (`Try on this photo`): both sides get the same Low light step and follow the
  slider together.

## Recipes and workflows

- **Recipes.** Low light and its strength are not saved, set or compared. `buildRecipe`
  (`App.svelte:4541`), `recipeSettingsPatch` and `recipeMatches` (`src/lib/recipes.ts`) are
  not touched. A recipe keeps its ✓ whatever the row says, and `Update “<name>”` is not
  offered for a change of the row alone. This is the rule of Stabilise, Dust & scratches,
  Scan and Backgr.; Low light joins them when recipes save `step_stages` ("Later").
- **`Low-light phone photo`** (`src-tauri/resources/workflows.json`) keeps `fixes: ["noise"]`
  at Same size. It does not tick Low light:
  1. A workflow sets Content, the fix ticks, Size and Quality (`workflowSettings`,
     `src/lib/workflows.ts:47-88`); no workflow or recipe writes a step row, and `Duplicate to
     My recipes` could not keep one.
  2. `Recommended` holds what was run on test pictures and held (`previews-and-recipes.md`,
     "The four", W0). A Labs step does not belong there yet.
  3. It would make the workflow fail to apply fully on a device that cannot run the step, and
     raise its download and its memory need for everyone else.
- The workflow's name now sits beside a row called `Low light`, so its card says where
  brightening is: `"detail_extra": "Too dark as well? Tick Low light (Labs) afterwards."`,
  the field Old scan uses for Colour (`src/RecipesLibrary.svelte:638-640`). `for`, `note`,
  `fixes`, `example` and the menu name (`src-tauri/src/native_menu.rs:627`) stay.

## Keyboard and accessibility

- Tab order in the Fix list: the `Low light` checkbox, then its value (a button, accessible
  name `Low light options`, `aria-expanded`), then the next row. The tag is text.
- Opened from the keyboard, the popover puts focus on the slider, its first control
  (`Popover.svelte:108-110`).
  Left and Down take 5 % off, Right and Up add 5 %, Home is 10 %, End is 100 %; Page Up and
  Page Down move by the platform's larger step. Tab goes to `See it on this photo`. Escape
  closes and returns focus to the value.
- The slider is a native range with a `<label>`; it gets `aria-valuetext="55 %"` so the unit
  is spoken. The value is also text in the head and in the row.
- Every key press writes the setting, so the plan line, the row value and the patch follow
  key presses as they follow a drag.
- The disabled row's reason is in its `title` and, for keyboard and screen-reader users, in
  the Fix tip, which is reached by Tab. The download is said in text on the cost line and on
  Start; the row's ` · 8 MB` and the chip's `↓` repeat it and are never its only place.
- Nothing is told by colour alone, and nothing animates.

## Engine and host contract

What the window relies on. The engine task owns these files; check the list when it merges.

| Item | Needed |
| --- | --- |
| Registry (`src/localsr/core/steps.py`, exported to `src-tauri/resources/steps.json`) | `id="lowlight"`, `media=("image",)`, `phase="cleanup"`, `order=4`, `needs_model=True`, `in_image_pipeline=True`, `label="Low light"`, `required_feature="image_lowlight"`, `model_task="lowlight"`, parameter `lowlight_strength` (`number`, default 0.5, 0 to 1). Not `in_recipe_stages`, not `dev_only` when it ships. |
| Catalog (`src-tauri/resources/model-catalog.json`) | `cidnet_lowlight`: `display_name` `HVI-CIDNet`, `purposes: ["lowlight"]`, `stage: "lowlight"`, `native_scale: 1`, `fixes: []`, `preset_eligible: false`, `support_tier: "labs"`, `automated_download_allowed: true`, MIT with author and source, `role` and `description` of the Copy table, `vram_estimate_mb`: the lighter analysis's measured need |
| Stage sent | `{"kind": "lowlight", "step": "lowlight", "model_path": …, "params": {"lowlight_strength": 0.5}}` among the stages before the fixes (`image_pipeline_stages`, `commands.rs:6419`), after `repair`, before `remove_background` |
| Strength | 0 is the input, 1 the model's whole result, in between brighter with every step up; absent is 0.5 |
| The picture | same size, bit depth, colour profile and metadata; a picture with transparency keeps it |
| The analysis size | chosen by the engine from the device's memory; the window sends nothing for it |
| Memory | a job that does not fit ends with the engine's memory message; the engine does not crash |
| Patch | the square equals the job's picture there; the analysis is cached per file and a new strength answers with `cached: true`; the model's working memory is given back after the analysis and on `patch_release` |
| Batches | a job with this stage runs one photo at a time (`image_batch_key`, `src-tauri/src/worker.rs:776`: it has parameters) |

Host, generic and unchanged: `validate_step_stages` (`commands.rs:5303`) checks the parameter
against the registry; the feature gate (`:5358`); the plan row of a step that needs a model.

Host, to change:

| Place | Change |
| --- | --- |
| `validate_model_for_task` (`commands.rs:6089`) | a model with the purpose `lowlight` is refused as a primary model: `the Low light model cannot be used as the primary model` |
| `step_base` (`patch_preview.rs:306`) | also leaves `lowlight_strength` out, so a new strength is a mix, costs 0 s and is cut as fix strength is |
| `work_profile` (`src-tauri/src/queue_timing.rs:5`, beside `mask_path` at `:103`) | leaves `lowlight_strength` out of the key: the time does not depend on it. Otherwise each of the 19 slider positions starts without a time on the cost line. |
| `output_ending` (`commands.rs:6674`) | `_brightened` for a restore job with no model and no fix whose steps include `lowlight`, after the `_cutout` and `_repaired` cases |

## Components and files

| File | Change |
| --- | --- |
| `src/lib/fixRows.ts` | `RowAmount`, the `lowLight…` helpers, the three sets, `copyForRow`, the `modelled` rule in `fixRows` |
| `src/lib/plan.ts` | `PlanStage['kind']`; `isStepModel` |
| `src/lib/planLine.ts`, `src/lib/jobSteps.ts` | the names; the chip's `title` |
| `src/lib/enhancePanel.ts` | `previewStepParams`; `seeFixOnPhoto` takes a step key |
| `src/FixList.svelte` | the row's value, popover and slider; disabled and `title` rules; the tip |
| `src/EnhancePanel.svelte:692-712` | passes `previewStepParams` to `FixList` |
| `src/PlanSheet.svelte` | the note line of the `lowlight` row |
| `src/App.svelte` | the draft; `patchInput`; `syncPatch`; `seeFixOnPhoto` |
| `src/ModelLibrary.svelte` | nothing beyond `isStepModel`, if the generic step pane holds |
| `src/styles.css` | at most one rule: the space under the slider in a row popover |
| `src-tauri/src/commands.rs`, `patch_preview.rs`, `queue_timing.rs` | the four host changes |
| `src-tauri/resources/workflows.json` | `detail_extra` on `workflow.low-light` |
| `e2e/fake-host.ts` | `patchSteps` (`:243-270`) orders `lowlight` after `repair` and before `remove_background` |
| `e2e/fixtures.ts` | scenarios `dim` and `dimSmall` |
| Docs | `CHANGELOG.md` under 0.7.0; `KNOWN_LIMITATIONS.md` (Labs, memory, grain, photos only); `docs/architecture/steps.md`; `docs/model-licenses.md`; `THIRD_PARTY_NOTICES.md` (HVI-CIDNet, MIT); `docs/design/enhance-panel.md:73`, `:1036` point here; `docs/design/previews-and-recipes.md`, "The four", notes the card's new line |

Engine files (the parallel task, not edited for this spec): `src/localsr/core/steps.py`,
`steps.json`, `src/localsr/core/model_catalog.py`, `model-catalog.json`,
`src/localsr/worker/server.py`, `image_job.py`, `patch_preview.py`, their tests.

Not touched: `src/lib/stepRows.ts`, `src/lib/recipes.ts`, `src/lib/workflows.ts`,
`src/lib/fixStages.ts`, `src/lib/previewPatch.ts`, `src/Popover.svelte`,
`src/PreviewPatch.svelte`, both planners (`job_plan.rs`, `resolvePlan`).

## Implementation checklist

### Tasks

Each ends with `./local-ci.sh frontend` green, and `rust` or `pytest` where it touches them.

| # | Task | Touches | Done when |
| --- | --- | --- | --- |
| LL0 | Engine (parallel): the step, the catalog entry, the feature, the job stage, the patch's analysis cache and mix. Check it against "Engine and host contract". | the engine files above | The pytest cases below pass; `scripts/export_desktop_steps.py --check` passes. |
| LL1 | Host: the primary-model refusal, `step_base`, `work_profile` (failing test first), `_brightened`; the parity fixture | `commands.rs`, `patch_preview.rs`, `queue_timing.rs`, their tests | The host cases below pass. |
| LL2 | Window, pure: the row, the helpers, the names, `isStepModel`, the kind | `lib/fixRows.ts`, `plan.ts`, `planLine.ts`, `jobSteps.ts`, their tests | vitest cases "low light" pass. |
| LL3 | Window: the row, popover and slider in `FixList`; the states; the tip; the Plan sheet note | `FixList.svelte`, `EnhancePanel.svelte`, `PlanSheet.svelte`, `lib/enhancePanel.ts`, `App.test.ts` | App.test block "Low light" passes. |
| LL4 | Window: the draft and the patch that follows the slider | `App.svelte`, `App.test.ts` | App.test cases "follows the slider" pass. By hand in `npm run tauri dev` on a night photo: after the first preview, dragging the slider changes the `Low light` chip's picture while the pointer moves, and no model loads again. |
| LL5 | Library and workflow | `ModelLibrary.test.ts`, `workflows.json`, `lib/workflows.test.ts` | The cases below pass. |
| LL6 | e2e, the two shots, docs | `e2e/fake-host.ts`, `e2e/fixtures.ts`, `enhance-panel.e2e.ts`, `preview-patch.e2e.ts`, `screens.e2e.ts`, docs | e2e green on Chromium and WebKit at both sizes; no existing baseline differs. By hand: a 12 MP night photo at 50 % and at 100 %, with Noise ticked and 2×, gives the result the patch showed; the first Start downloads 8 MB and then runs. |

### pytest (LL0, in the engine task)

| Test | Expected |
| --- | --- |
| `test_steps_registry.py::test_lowlight_is_a_photo_cleanup_step` | phase `cleanup`, order between `repair` and `remove_background`, `needs_model`, `model_task` `lowlight`, the parameter with its bounds, not in recipes, not dev-only |
| `test_lowlight.py::test_feature_is_listed` | `_engine_features([])` has `image_lowlight` |
| `::test_strength_runs_from_the_input_to_the_whole_result` | 0 returns the input; the mean brightness rises with 0.25, 0.5, 1 |
| `::test_size_depth_and_alpha_are_kept` | an RGBA 16-bit picture comes back with its size, depth and alpha |
| `::test_it_runs_after_repair_and_before_the_fixes` | with `repair`, `lowlight` and a noise fix in one job, the fix receives the brightened picture and the model the repaired one |
| `test_patch_preview.py::test_the_lowlight_square_equals_the_job` | the patch's pixels equal the job's picture at that region, within two levels |
| `::test_a_new_lowlight_strength_runs_no_model` | a second request that differs only in `lowlight_strength` loads no model and answers `cached: true` |
| `::test_moving_the_square_keeps_the_analysis` | another region of the same file runs no model |

### Host (`cargo test`)

| Test | Expected |
| --- | --- |
| `job_plan.rs::lowlight_follows_repair_and_precedes_the_background` | real registry and catalog: kind `lowlight`, role `step`, `model_id` `cidnet_lowlight`, its `size_bytes` while missing; absent for a video task |
| parity fixture (`UPDATE_JOB_PLAN_FIXTURE=1`, `lib/jobPlanParity.test.ts`) | new cases: photo with `lowlight` missing and installed; with `repair`, `lowlight` and `remove_background`; alone at Same size; stored on a video task |
| `commands/tests.rs::the_low_light_model_is_no_primary_model` | the refusal text |
| `commands/tests.rs::low_light_alone_is_named_brightened` | `_brightened.jpg`; with a fix `_denoised`; with an upscale `_upscaled_2x`; with a painted repair `_repaired` |
| `commands/tests.rs::a_lowlight_strength_outside_0_to_1_is_refused` | `{ "lowlight_strength": 2 }` fails `validate_step_stages` |
| `patch_preview` tests, `a_new_lowlight_strength_is_a_mix` | a request that differs from the shown one only in `lowlight_strength` estimates 0 s and runs under `auto` |
| `queue_timing` tests, `lowlight_strength_is_not_part_of_the_work_key` (written first, fails on `cca761c1` once the step exists) | two finished runs at 50 % give a start at 80 % a time |

### vitest

`lib/fixRows.test.ts`

| Case | Expected |
| --- | --- |
| photo, feature and model | rows `repair`, `lowlight`, `blur`, `jpeg`, `noise`, `colour`; `lowlight` is `step_stage`, `Labs`, `common`, has `amount` 10, 100, 5, 0.5 |
| video; no feature; no catalog model | no `lowlight` row |
| no feature, step stored | the row is there |
| `lowLightStrength` | 0.5 for no params, a string, -1, 2; 0.8 for 0.8 |
| `lowLightStage` | `{ step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.8 } }` |
| `lowLightPercent`, `lowLightName` | `50%`, `Low light`; `80%`, `Low light (80%)`; 0.503 is still `Low light` |
| `lowLightFits` | false for a 4 GiB device, true for 8 GiB, for no device, for `total_memory` 0 and for `vram_estimate_mb` 0 |
| `splitFixRows` with the row | no `More fixes` |

`lib/plan.test.ts`: `isStepModel` is true for `cidnet_lowlight`; `resolvePlan` puts the stage
after `repair` and before `remove_background`, with the model, `installed` false and its
bytes; `pendingDownloads` counts them; `stepStagesReady` is false until installed; the model
is in no fix's and no Restore candidate list. `lib/planLine.test.ts`: `Low light`,
`Low light (80%)`, and `Low light` with `amounts: false`. `lib/jobSteps.test.ts`: `stepName`
and the chip's `title`. `lib/previewPatch.test.ts`: the entry `Low light` with `modelName`
`HVI-CIDNet`; a `missing` step gives `↓ Low light`; `patchRequestKey` differs for two
strengths and for a `stageLimit`. `lib/workflows.test.ts`: `WORKFLOWS[1].detail_extra` is the
Copy table's line; the table's row for `workflow.low-light` is unchanged (`Noise`, 30 MB), and
`workflowSettings` writes no `step_stages`.

`App.test.ts`, block "Low light"

| Case | Expected |
| --- | --- |
| photo, feature listed | checkbox `Low light` second in the group `Fix`, unticked, with `Labs`; `About Fix` holds the tip's sentence |
| video selected; feature not listed; Edit | no such checkbox |
| tick | `saveSettings` gets `step_stages: [{ step: 'lowlight', model_id: 'cidnet_lowlight', params: { lowlight_strength: 0.5 } }]`; value `50% · 8 MB`; plan line `Low light → Upscale 4×` |
| model missing | cost line `8 MB to download`; Start `Download 8 MB, then upscale`; the row's `title` ends ` · 8 MB download` |
| model installed | value `50%`; no cost line entry; the popover has the slider `Strength` at 50, `Model` `HVI-CIDNet`, `Labs` and the note |
| slider to 80 (`change`) | `params: { lowlight_strength: 0.8 }`; value `80%`; plan line `Low light (80%) → …`; the popover stays open |
| slider `input` without `change` | the value reads the draft; `saveSettings` is not called |
| untick, tick again | `step_stages: []`, then 0.5 again |
| a `repair` and a `remove_background` entry stored beside it | ticking and unticking leave them; plan line `Dust & scratches → Low light → Background → …` (the photo has marks) |
| Same size, nothing else | plan line `Low light`; no `Nothing to run`; Start enabled |
| a 4 GiB device | checkbox disabled, the `title` of the Copy table, the tip's added sentence |
| a 4 GiB device, step stored | ticked, enabled, the value does not open |
| feature not listed, step stored | ticked, the `title` `This engine cannot brighten dark photos. Update LocalSR.` |
| job running | checkbox disabled; the value does not open |
| Plan sheet | row `Low light`, name `HVI-CIDNet`, note `50% · Labs`; no arrows, no `Change…` |
| applying a recipe; `Use workflow` on `Low-light phone photo` | `step_stages` is not in the saved patch; the row keeps its tick |
| follows the slider: patch on, `lowlight` step done, `input` at 70 | `requestPatchPreview` is called within 100 ms with `lowlight_strength` 0.7 and `stageLimit` 1; `saveSettings` is not called |
| follows the slider: `lowlight` step not done yet | no request on `input` |
| follows the slider: `change` | the setting is saved; the next request has no `stageLimit` |
| `See it on this photo` | the patch is on with the `Low light` chip pressed |

`ModelLibrary.test.ts`, block "Step models": `cidnet_lowlight` installed is under `Installed`
with its role, in no other group and no count; its details show the `Labs` pill, no
`Scale` and no `Use for this job`; the warning line shows while the row is ticked. Not
installed, it is listed nowhere.

### e2e (Playwright)

Scenarios in `e2e/fixtures.ts`: `dim` (`ready` plus `image_lowlight`, `stage_params_and_masks`
and `patch_preview`, the model not installed, `output_directory` set) and `dimSmall` (`dim`
with `devices: 'cuda'` and `memoryGb: 4`).

`enhance-panel.e2e.ts`, new:

| Case | Expected |
| --- | --- |
| `Low light: ticking fills the plan and the cost and moves no other row` | scenario `dim`: plan line starts `Low light`, cost line `8 MB to download`, Start `Download 8 MB, then upscale`; the tops of the rows under it and of the Result block are where they were (± 0.5 px) |
| `Low light: the arrow keys change the strength by 5 and the value follows` | model installed: the popover opens with focus on the slider; Right gives `55%` in the head and the row; Home `10%`, End `100%`; Escape returns focus to the value |
| `Low light: nothing is cut at 1024 × 700` | `scrollWidth <= clientWidth` for the name, the tag and the value `50% · 8 MB` at both sizes; the popover is inside the window |
| `Low light: a device with too little memory has the row disabled with its reason` | scenario `dimSmall`: the checkbox is disabled and the row's `title` is the Copy table's |
| `Low light: a video has no row` | scenario `video` with the feature added |

`preview-patch.e2e.ts`, new: `Low light is a chip after Original, and a missing model offers
its download` (`dim`); `the patch follows the strength slider` (model installed: after the
first preview, an `input` on the slider gives the `Low light` chip a new picture and leaves
the later chips waiting).

`downloads.e2e.ts`, new: `Start with the Low light model missing` (one status line `…, then
upscale`; the job starts when the fake download ends).

### `@visual` baselines

- New in `screens.e2e.ts`: `panel-lowlight` (scenario `dim`, the row ticked, `50% · 8 MB`,
  `8 MB to download`) and `panel-lowlight-strength` (the model installed, the popover open at
  50 %). Eight files over the four projects (`chromium-1024`, `chromium-1440`, `webkit-1024`,
  `webkit-1440`).
- No existing baseline changes. The shared `FEATURES` does not list `image_lowlight`, so no
  list gets a new second row. The library shots show no step model that is not installed.
  `recipes-workflow-card` shows `Web image (JPEG)`, whose card has no new line.
- A differing old baseline is a bug: a changed panel shot means the row leaked past its
  "shows when" rule; a changed library shot or count means `isStepModel` misses the model.
- None is unavoidable.

## Later

| Part | Appears when | Where and how |
| --- | --- | --- |
| Boost above 100 % | someone has photos that 100 % leaves too dark | a `Boost` checkbox under the slider; each change is a new analysis, so the patch waits for it instead of following |
| The whole photo brightened in the viewer | the engine can send a viewer-size picture of one step before a job | in place of the square for this step; the 0.2 s make it possible |
| A hint `· looks dark` | a detector feature exists | right of the unticked row, as the board's hints (`enhance-panel.md:1039`) |
| Low light in recipes; the workflow ticks it | recipes save `step_stages`, and the row has left Labs | `in_recipe_stages`, `recipeSettingsPatch`, `recipeMatches`; `"steps": ["lowlight"]` in `workflows.json` |
| An example picture in the library | step models get the example pane | a before and after made with the model, as the fix models have |
| Video | the brightness is steady between frames | a row on a frame-by-frame video; not this tool |
| A second low-light model | the catalog has two with the purpose | a `Change…` line in the popover, as a fix has |

## What may not work as drawn

- **A bright square in a dark photo.** Brightness is judged on the whole picture; the patch
  shows 384 px of it. It shows grain and colour well and the overall look poorly. The step
  chips after a job show the whole picture.
- **The fold.** The photo list grows by one 30 px row. At 1024 × 700 `Backgr.` is further
  under the edge of the scrolling body.
- **A long plan line.** `Dust & scratches → Low light (80%) → Background → Noise (light) →
  Upscale 4×` does not fit 340 px and is cut as long lines are today; its `title` and the Plan
  sheet hold all of it.
- **Blocks before the JPEG fix.** Brightening also raises compression blocks in the dark
  parts, and the JPEG fix then sees them stronger than the file's quality suggests. Check one
  dark, strongly compressed phone photo by hand in LL6.
- **Backgr. after Low light** is reasoned, not measured, and the Backgr. tip still says the
  subject is found "on the original picture". Check BiRefNet on three dark photos with and
  without Low light before 0.7.0 ships; if the dark original gives the better outline, the
  step's order becomes 6 and nothing in the window changes.
- **The patch analyses the photo as decoded.** With Dust & scratches ticked, the job analyses
  the repaired photo. At 1.9 MP a hairline is gone either way; a wide bright stain can make
  the square differ a little from the job.
- **"Not available" is the window's estimate** from one catalog number against the device's
  total memory. Free memory is not looked at; a Mac with 16 GB and other apps open can still
  run out.
- **One strength for a queue.** Photos that are already bright change little by design, but
  each still costs its analysis, and a queue with Low light runs one photo at a time.
- **A drag that leaves the popover.** The pointer may be released outside it. The popover
  must stay open and the release must still write the setting. Built: WebKit reports the click
  on a common ancestor and the popover closed, so `FixList` keeps the first click after a
  slider drag from reaching it (`keepPopoverThroughDrag`); e2e `a release outside the popover`.
- **Drawings.** The row shows with Content `Illustration`; the model was not tried on them.
- **50 % is not named on the plan line.** A recipe or a screenshot of the plan line alone
  does not say which strength ran unless it differs from 50 %.

## Open questions

Each has a default the spec builds.

1. **Slider or stops.** A slider from 10 to 100 % (built); or three segments, `Light` 30 %,
   `Medium` 50 %, `Strong` 100 %, as Stabilise has them, which needs no draft and no live
   patch and uses `RowChoice` as it is.
2. **The name.** `Low light` (built); or `Too dark`, which says what is changed and cannot be
   taken for the noise of low light, which the workflow of that name removes.
3. **A device that is too small.** Disabled with the reason (built). If the engine can run
   the step on the CPU when the graphics card is too small, the row stays enabled there and
   `lowLightFits` compares against the system's memory; one function.
4. **The workflow.** Unchanged, with one line on its card (built); or it ticks Low light once
   the row has left Labs and workflows can set a step.
5. **The order against Backgr.** Before it (built), pending the check above.
6. **The smallest strength.** 10 % (built); or 0, so the slider can show the original without
   the `Original` chip.
