# GUI wave 3 for 0.7.0: removal in the preview, the Text mask, the suggestion's preview

Draft for review, 2026-12-01. Not yet reviewed by a second model and not run against the app.

Build spec for three leftovers: the two items `gui-wave2.md` lists under "Later" as H6 and H5,
and the parts of `autopilot.md` 4.1 to 4.3 the Suggestions rows do not have yet. It keeps the
rules of `gui-wave2.md`: explanations sit behind `?`, existing rows stay, no new visible prose,
LocalSR's own tokens and components (`src/styles.css`, `FixList`, `FinishList`, `PaintBar`,
`MaskPaint`, `PreviewPane`, `PreviewPatch`, `PatchBar`, `SuggestionRows`, `HelpTip`, `Popover`).

References are to `b3d2c0f6` on `rc/0.7.0` and name the function, constant or text. Paths are
relative to `desktop/` unless they start with `docs/` or `src/localsr/`. "Engine" is the Python
worker, "host" the Rust side, "window" the Svelte side.

## Inventory

| # | Item | Engine and host today | Window today | Missing |
| --- | --- | --- | --- | --- |
| A | Remove objects in the preview | Engine: `PatchRunner._skip_reason` (`src/localsr/worker/patch_preview.py:911`) skips step `remove` with `REMOVE_NOTE`, because a fill reads a window around the whole object (`plan_windows`, `CONTEXT` 2, `core/remove_objects.py`) and the 384 px square does not hold it. The step is the first of the photo pipeline (phase `cleanup`, order 2), so its input is the photo itself. Cancel hooks exist (`check_cancelled` per window and inside `classic_fill`), and a progress callback (`report(runs, total)`). Host: `patch_plan` already draws the photo's Remove mask (`input_for_photo(…, true)`, `commands.rs:7711`) but does not resolve the fill model for a patch (`selection.mask_path = None` for `REMOVE_STEP`, `:7718`). The media item carries `remove_marks` and `remove_rev`. | The chip `Remove objects` is struck through with the engine's note as its `title` (`patchChips`, `lib/previewPatch.ts:285`). `patchRequestKey` knows `repairRev` only. The paint bar has no way to the preview. | Engine and host work (H6), then W3.1 and W3.2. |
| B | The Text mask | Engine: step `text` takes `mask_path` as an edit of its detection (`mask_edits_detection`): one channel, the photo's size, 0.5 leaves the detection alone, above adds text, below takes it out (`merge_edit`, `core/text_recovery.py:400`); the edit wins over the detection. Parameters `text_strength` (1), `text_sensitivity` (0.5), `text_grow` (2 px). The job finds the lines on the picture after the fixes (`ImageJobRunner.text_mask`, `image_job.py:1622`) and keeps only their count. No message returns boxes. Host: paint is refused for the step (`takes_paint` is `supports_mask && !mask_edits_detection`, `steps.rs:182`); strokes have two modes. The patch skips the step (`TEXT_NOTE`). | A tick in the Finish list, no value (`FinishList.svelte`). `PaintTarget` has `repair`, `remove`, `area` (`lib/maskPaint.ts:14`); `takesArea` leaves Text out. | Engine and host work (H5), then W3.3 to W3.7. |
| C | Suggestions: Preview, the Plan row, Use B, Keep A, "not complete" | Host: done. `request_patch_preview` takes `alternative: Option<String>` (a `plan_id`, slot `b` only, never with `replace`; `patch_preview.rs:144`, `:493`); `apply_alternative` (`autopilot.rs:1441`) builds slot b from slot a's input and the plan's change, for a plan in state `suggest` or `matches`, and refuses with `CHANGED` otherwise. `use_suggestion(plan_id)` and `undo_suggestion` exist. The plan carries `regions` (`x`, `y`, `size`, `noise`, `jpeg`). A side that meets a missing model stops there and reports the step as `missing`. | `SuggestionRows.svelte` draws `Found` and `Suggested` with `Use` and `Undo`; no `Preview`. `api.requestPatchPreview` does not send `alternative`. The bar's second row exists for two models (`PatchBarCompare`, `patch-bar-compare` in `PatchBar.svelte`), with `bReady: true` fixed (`PreviewPatch.svelte:244`) and `Use B` calling `useCandidate`, which saves a pin. | Window only (W3.8 to W3.12). |

## Work below the window that this spec needs

Only the contract the window relies on is fixed here. How the engine and host meet it is the
lane's design.

| # | What | Contract the window uses | Blocks |
| --- | --- | --- | --- |
| H6a | Engine: the patch runs Remove objects. | Feature `patch_remove` in `engine.features`. The step's picture equals the job's pixels on the square (a test like `the patch equals the same pixels of a job`): the engine fills every object whose fill reaches the padded square, each whole, in the job's own windows on the photo (the way Reflections runs whole tiles), and cuts the square out. Fills are kept per file, mask file, method and object, so a square moved inside filled objects runs nothing and answers `cached: true`. The fill is the one the job would use for that object: `classic`, `gan`, or for `auto` the job's choice (`choose_method`). | W3.1, W3.2 |
| H6b | Engine: what a patch step may say. | `patch_stage` `running` may carry `done` and `total` (fill windows finished and in all; from `report`). `patch_stage` `done` may carry `note`; the engine sends `No paint in this square.` when no fill reaches the square (the picture is then the step before's). `skipped` with the note `The Generative fill shows in the result, not in the preview.` for `remove_method: generative` (and for `auto` when it would pick the generative bundle). | W3.1 |
| H6c | Engine and host: time. | Under `auto` (the setting Automatic) a fill expected to take more than 5 s (`AUTO_SECONDS`) does not run by itself: the slot reads `stale` with `estimate_seconds` (0 when unknown), as Reflections does with `may_run_tiles` and `stale: true`. A fill never timed on this device waits for its first click (the Kandinsky rule). `Update preview` (`force`) runs it with no upper limit; `cancel_request` stops it within about a second (between windows, and inside the classic fill). Timings are kept apart per method (`remove:classic`, `remove:gan`). | W3.1 |
| H6d | Host: the fill model and the mask. | `patch_plan` resolves the fill model as Start does (the `REMOVE_STEP` exception goes): Classic names none; MI-GAN, and Automatic, need MI-GAN installed, else the step is `missing` and the bar's existing `Download … and preview` fetches it. The mask file of the request is the one for `remove_rev`, so new paint is a new request. `PatchStep` passes `note`, `done`, `total` on. | W3.1 |
| H5a | Engine: `text_detect`. | Feature `text_detect` (only with ONNX Runtime, as `image_text`). `text_detect_request { request_id, image_path, sensitivity }` answers `text_detected { request_id, width, height, lines: [[x0, y0, x1, y1, x2, y2, x3, y3], …] }` (the four corners of each line in the photo's pixels, top to bottom) or `text_detect_failed { request_id, message }`; `cancel_request` stops it. It fetches the 4.7 MB detector at first use (at most `DOWNLOAD_SECONDS`, 120 s) and runs beside the main loop the way `dust_find_request` does. The lines are those of the photo as it is; the job finds them again after the fixes. | W3.3, W3.6 |
| H5b | Host: `text_detect` and paint for Text. | Commands `text_detect(media_id, sensitivity?) -> { lines: number[][], width, height }` and `cancel_text_detect()`; a stopped search fails with `Stopped.` (as `find_marks`). Host feature `text_mask` (announced where `step_areas` is). `get_step_strokes` / `set_step_strokes` take step `text`, and for it a third stroke mode `exclude` beside `paint` and `erase` (refused for every other step). The media item's `step_areas.text` is the stroke count. Refused while a job runs or waits, with the host's sentence (the pattern of `Marks can be changed when the queue is done.`). | W3.3 to W3.7 |
| H5c | Host: the edit mask. | On Start the host draws the photo's Text strokes into one grey picture of the photo's size and names it as the `text` stage's `mask_path` (`input_for_photo`), only when the photo has strokes: ground 128, `paint` 255, `exclude` 0, `erase` back to 128, in stroke order, with the soft edge of an area mask (`draw_area_mask`). 128 must read as "leave alone" in the engine (`merge_edit` treats 0.502 as a lift to 0.004, below `MASK_FLOOR`; the lane confirms this with a test: a mask of all 128 gives the job's own detection). | W3.4 (shows nothing in the job until then) |
| HC | Suggestions | Nothing is missing for the window. Outside this spec: the engine tests of `autopilot.md` 4.2 (the patch agrees with the job for each plan a suggestion can name, on the GPU route too). `e2e/fake-host.ts` learns `alternative` in W3.9. | nothing |

## Decisions

| # | Question | Decision |
| --- | --- | --- |
| D1 | Which fill runs in a preview? | The job's own, for the objects that reach the square, so the square is the job's picture. Not a quick stand-in: a preview that shows another fill than the job is worse than none. Generative stays out (minutes, the editing runtime, another picture per seed). |
| D2 | How does the user get from paint to the preview? | A `Preview` button in the paint bar of Remove objects. Painting and the preview stay two modes; the button ends one and opens the other on the painted place. |
| D3 | Where is the Text mask edited? | In the paint mode, as a fourth target `text`. The Text row gets a value button like Remove objects'. This replaces wave 2's D10 ("a tick and nothing else"). |
| D4 | How many levels? | Three, as the engine takes them: `Text` (in), `Not text` (out), and unpainted (what LocalSR finds). Erase returns a place to unpainted. |
| D5 | What shows the detection? | Outlines of the found lines in the found-marks colour (`--warning`), never a fill: the lettering under them must stay readable. |
| D6 | Is the detection stored? | No. The lines are a view for the session; the strokes are what is kept. The job finds the lines again. |
| D7 | What is slot b for a suggestion? | The whole suggested plan (`alternative`), under `Plan  [ A  As set ][ B  Suggested ]`. One slot b at a time: `Try on this photo` and a suggestion's `Preview` replace each other. |
| D8 | What does `Use B` do here? | The suggestion's `Use` (`use_suggestion`). The comparison row goes and the preview stays open on the plan now set. No pin is written. |

## What other products do, and what is taken from them

Only interaction patterns are taken. Product behaviour is cited from memory of their manuals
and was not re-read for this draft; the builder does not depend on any of it.

| Control | Product and pattern | Taken | Not taken |
| --- | --- | --- | --- |
| Removal in the preview | Photoshop Remove tool with `Remove after each stroke` off: paint several strokes, then apply. Lightroom Remove: the fill appears in place after the stroke, with a progress mark on the spot. | Paint first, then one press shows the fill; the running step shows its progress. | A fill after every stroke (a job-exact fill is too slow for that); `Refresh` for another variation. |
| Text mask | Topaz Photo AI `Preserve text`: the found text is shown as an overlay and refined with an add and a subtract brush. Lightroom masking brush: hold Alt/Option to paint the opposite. | An overlay of what was found, two brushes and an eraser, Alt for the opposite brush. | A detection that is edited as boxes with handles. |
| Sensitivity | Scanner software and LocalSR's own Find marks: three stops and a search. | The same three words. | A threshold slider. |
| Suggestion preview | Topaz Photo AI: Autopilot's settings against the original in a split. Lightroom `Y|Y` before and after; Capture One variants: two whole settings of one photo compared and one kept. | Two whole plans on one region, flipped with one key, one of them kept. | A split line inside the square (the square is small; a flip compares better). |
| "not complete" | Resolve's render cache marks on the timeline (red until cached, blue when done): the state sits on the thing itself. | The mark on the segment. | Colour as the only sign. |

## A. Remove objects in the preview (needs H6)

### Layout

The paint bar of Remove objects gains one button before `?`:

```
 Remove objects  [● Paint ][ Erase ] ──o── 60 px  Undo  Clear  [ Automatic ▾ ]  Preview  ?  [ Done ]
```

The preview bar while the fill runs, then done (first row only; nothing else changes):

```
 Showing [ Original ][◐ Remove objects ][ Noise ][ 4× ]   ◐ Remove objects 2/5 · 4 s   Show square  ?  ✕
 Showing [ Original ][● Remove objects ][ Noise ][ 4× ]                                Show square  ?  ✕
 Showing [ Original ][  Remove objects ][ Noise ][ 4× ]   Update preview · about 0:20  Show square  ?  ✕
 Showing [ Original ][ ↓ Remove objects ][ Noise ][ 4× ]  Download 30 MB and preview   Show square  ?  ✕
```

While the step runs the square keeps showing `Original` (the newest step with a picture, as
for every step); no tint and no spinner is drawn on the photo. The bar's running text is the
progress.

### Copy

| Where | String |
| --- | --- |
| Bar button | `Preview`; `title` `Ends painting and shows the fill on the photo` |
| Bar button, disabled | no paint: `Paint over something first.` · a job runs or waits: `Available when the job finishes.` |
| Running text | `Remove objects · 4 s` · with `done` and `total` above 1: `Remove objects 2/5 · 4 s` |
| Chip `title`, done | `After Remove objects · 4.2 s` (existing) |
| Chip `title`, done with a note | the note: `No paint in this square.` (the chip is enabled and shows the unchanged picture) |
| Chip, Generative | struck through; `title` `The Generative fill shows in the result, not in the preview.` |
| Chip, engine without `patch_remove` | as today: struck through with the engine's note |
| Remove bar `?`, one sentence added before `Zoom in with the wheel` | `Preview ends painting and shows the fill on a square of the photo.` (only when the button is offered) |
| Preview bar `?` | unchanged (`A step with a line through it cannot be shown on a part of a photo.` still holds for Text and Faces) |

### State rules

| Situation | What happens |
| --- | --- |
| `Preview` is offered | The engine lists `patch_remove` and `patch_preview`, the target is `remove`. Otherwise the bar is today's. |
| `Preview` pressed | The strokes are saved (`savePaint`), painting ends (`endPainting`), the preview opens (`showPatch`) with the square centred on the last paint stroke (the middle of its bounding box, through `placeRegion`), and the chip `Remove objects` is picked (`showPatchStep('remove')`). Focus goes to `Show square`. |
| Preview already on before painting | Painting closed it (existing rule). `Done` does not reopen it; only `Preview` does. |
| New paint for the photo | `remove_rev` is part of `patchRequestKey`: the request is sent again and the picture reads `Out of date` meanwhile (existing). |
| The method is changed in the Fill list | The settings change, so the request is sent again (existing path). |
| The fill is expected above 5 s, or never timed | Slot state `stale`: `Update preview`, with `· about 0:20` when the host has a time. |
| MI-GAN is not downloaded (Automatic or MI-GAN) | Step `missing`: the chip reads `↓ Remove objects`, the bar `Download 30 MB and preview` (existing). Classic never needs it. |
| No paint reaches the square | The chip is a normal done chip with the note as `title`; the steps after it run on the photo as it is. |
| The photo has no paint | No chip (the host leaves the step out; existing). |
| A job runs or waits | The preview is hidden (existing); `Preview` in the bar is disabled with its reason. |
| A run is stopped | Any change, another photo, or closing the preview cancels it (existing `cancel_patch_preview`). There is no Stop button: the bar has none for any step. |
| Refused by the host | The bar's `Preview failed.` `Try again`, with the host's sentence as `title` (existing). |

Keyboard: `Preview` is a button in the bar's tab order between the Fill list and `?`; no key
of its own (`P` already toggles the preview from the viewer and stays as it is).

## B. The Text mask (needs H5)

### Layout

The Text row with the host feature `text_mask`, before and after an edit:

```
 ☑ Text  Labs                                       [ Check… ]
 ☑ Text  Labs                                       [ Edited ]
```

The paint bar for the target `text` (W3.7 adds the list; without it the slot holds the count as
plain text):

```
 Text  [● Text ][ Not text ][ Erase ] ──o── 40 px  Undo  Clear  ◐ Finding text…          ?  [ Done ]
 Text  [● Text ][ Not text ][ Erase ] ──o── 40 px  Undo  Clear  [ 12 lines     ▾ ]       ?  [ Done ]

                                        ┌ Find text ──────────────────────────┐
                                        │ [ Careful ][● Normal ][ Thorough ]  │
                                        └─────────────────────────────────────┘
```

On the photo, in one `<svg>` (`MaskPaint.svelte`):

- **Found lines**: each line's four corners as a closed outline, stroke `--warning`, no fill,
  1.5 screen px (`vector-effect: non-scaling-stroke`), the class of the found tint's outline.
- **`Text` paint**: today's paint tint (`.mask-tint`).
- **`Not text` paint**: a second tinted rectangle with its own mask, filled with a diagonal
  hatch (an SVG `<pattern>`, lines in `--text` at the tint's opacity, 6 screen px apart), so it
  differs from the paint tint by pattern and not only by hue.
- `M` hides all three. Erase strokes are black in both masks, as today.

### Copy

| Where | String |
| --- | --- |
| Row value | `Check…` (no strokes on the open photo) · `Edited` (`step_areas.text > 0`) |
| Value `title` | `See the text LocalSR finds on this photo, and correct it` · `You corrected the text on this photo. Click to change it.`; several photos selected: the queue sentence of `marksTitle` |
| Value, disabled | no photo open: `Open a photo first.` · the row's own reason at Same size (`Needs an enlargement: at Same size the text is not redrawn.`) · a job runs: locked like the row |
| Bar name (accessible) | `Text` |
| Brush modes, `aria-label` `Brush` | `Text` · `Not text` · `Erase`; titles `Mark lettering that was missed (B)` · `Mark a place that is no lettering (hold Alt while painting)` · `Take your paint off again (E)`; on a Mac `Option` for `Alt` |
| `Clear` `title` | `Take your paint off this photo` |
| Status, searching | `Finding text…` |
| Status, found | `12 lines` · `1 line` · `No text found` |
| Status, failed | `Could not find the text.` `Try again` (a `link-button`; the engine's or host's sentence as `title`, for example `The text detector could not be installed: … Connect once to fetch it, or turn Text off.`) |
| Popover head (W3.7) | `Find text` |
| Stops (W3.7), `aria-label` `Sensitivity` | `Careful` 0.25 · `Normal` 0.5 · `Thorough` 0.75; titles `Only clear lettering` · `The usual setting` · `Fainter lettering too; patterns can be taken for text` |
| Bar `?` (label `Text`) | `The outlined lines are the text LocalSR finds on this photo. When you start, each one is made again from the photo instead of being redrawn by the upscaler. Paint Text over lettering that was missed. Paint Not text over an outline that is no lettering, such as a fence or a pattern. Erase takes your paint off again, and your paint always wins over what is found. The lines are found again when the job runs, after the fixes, so an outline can sit a little differently. B paints Text, holding Alt paints Not text, E erases, [ and ] change the brush, and holding M hides the paint and the outlines. Each photo keeps its own paint.` (`Option` on a Mac) |
| Bar `?`, added with W3.7 | ` Careful, Normal and Thorough set how readily lettering is found, for every photo.` |
| Finish `?`, added after the Text sentences | ` Its value shows the lines found on the open photo and lets you add or take out text.` (only with `text_mask`) |

### State rules

| Situation | What happens |
| --- | --- |
| The value is offered | Host feature `text_mask` and engine feature `text_detect`, Text ticked, photos only. Without them the row is today's tick. |
| The value is pressed | Painting starts with the target `{ kind: 'text' }` (`paint(target)` in `App.svelte`), brush mode `Text`, brush size the paint limits' `first` times 4 held to the limits (a line is wider than a speck). The preview on the photo closes (existing rule). |
| Entering the target | The window asks `text_detect(media_id, sensitivity)` once per photo and sensitivity per session; a kept answer is drawn at once. Painting does not wait for it. |
| While searching | The status reads `Finding text…`; brush, Undo and `Done` work. `Done` or another target leaves the search running and drops its answer for the bar (it is still kept for the session). |
| Another photo selected while painting | Painting goes on with that photo's strokes (`followPaintedPhoto`) and its own lines (asked if not kept). An answer belongs to its photo. |
| Failed | The status line with `Try again`. Painting still works without outlines. `Stopped.` shows nothing. |
| Refused by the host (a job runs or waits) | The host's sentence in the status place, `role="status"`, no link. |
| Brush modes | A radiogroup of three (`radioGroupKeydown`). `B` picks `Text`, `E` picks `Erase`; holding `Alt` while a stroke begins paints the opposite of the pressed mode for that stroke (`Text` ↔ `Not text`; no effect on `Erase`). `[`, `]`, `M`, Undo, Esc and `Done` as today. |
| Strokes | `Text` writes mode `paint`, `Not text` writes `exclude`, `Erase` writes `erase`. Saved with `set_step_strokes('text', …)`. `Clear` writes an empty list. `Invert` and `Find…` are not offered. |
| A stroke for another target | `exclude` is never produced outside the `text` target; `inverted` is not called for it. |
| `Edited` | `step_areas.text > 0` for the open photo. A photo without strokes runs Text on what the job finds. |
| Sensitivity (W3.7) | Choosing a stop writes `text_sensitivity` into the stored `text` entry (`withStepStage`), which applies to every photo, and asks `text_detect` again; the strokes stay. `Normal` writes no parameter (the engine's default). The trigger shows the count for the chosen stop. |
| The preview on the photo | Unchanged: the chip `Text` stays struck through with the engine's note. The outlines are the feedback. |
| Text unticked | The strokes stay with the photo (as an area's do); ticking again shows `Edited`. |

## C. The suggestion's preview

### Layout

The `Suggested` block (unchanged but for the button):

```
 Suggested    Tick Noise · NAFNet SIDD Width64 · Full
              adds about 3 min · 464 MB download
                                  [ Preview ] [ Use ]
```

The preview bar with a suggestion in slot b:

```
 Showing [ Original ][ Noise ][● 4× ]                                   Show square  ?  ✕
 Plan    [ A  As set ][● B  Suggested ]                              [ Use B ][ Keep A ]
```

A side that is not at its last step:

```
 Showing [ Original ][ ↓ Noise ][ 4× ]        Download 464 MB and preview   Show square  ?  ✕
 Plan    [ A  As set ][● B  Suggested · not complete ]               [ Use B ][ Keep A ]
                                                                       (Use B disabled)
```

The second row is the existing `.patch-bar-compare` with other words; `· not complete` is part
of the segment's text in `--secondary` (the look of `.patch-bar-note`), so it is read by
screen readers and does not rely on colour.

### Copy

| Where | String |
| --- | --- |
| Button | `Preview` (`button compact`, left of `Use`); `title` `Shows the photo with and without the suggested fix, side by side in the preview` |
| Button, disabled | a job runs or waits: `Available when the job finishes.` |
| Button while its comparison is open | `aria-pressed="true"`; a press brings the square into view (`showPatch`) |
| Second row label | `Plan` |
| Segments | `A  As set` · `B  Suggested`; group `aria-label` `Compare plans`, `title` `Press X to flip` |
| Mark | ` · not complete` after the segment's name |
| Segment `title` when marked | a model is missing: `{model} is not downloaded.` · waits for a click: `Waits for Update preview.` · out of date: `Made with earlier settings.` · failed: `The preview failed.` |
| `Use B` | `title` `Uses the suggestion: {the Suggested line's change}` |
| `Use B`, disabled | `Available when both sides show their last step.` |
| `Keep A` | `title` `Closes the comparison and changes nothing` |
| `Use B` failed (not the refusal) | in the row's state place: `Could not use the suggestion.` `Try again` (`patch-link`), the message as `title` |
| `Found` `?`, sentence added after `Nothing else changes.` | ` Preview shows a square of the photo with and without it.` (state `suggest`, preview offered) |
| Preview bar `?`, with a suggestion in slot b, added | ` Plan flips between your settings and the suggested ones; X flips too.` |

### State rules

| Situation | What happens |
| --- | --- |
| `Preview` is offered | The suggestion is in state `suggest` and the preview on the photo is offered for the open photo (`patchLinkOffer === 'photo'`). Otherwise the block is today's. |
| `Preview` pressed | The window keeps `{ planId, mediaId, change }`, sets side `b`, switches to the Viewer page at 1024 px, and opens the preview. If the preview was off for this photo the square is placed on the checked place with the strongest finding of the suggested fix (`regions`, the highest `noise` or `jpeg`; its centre through `placeRegion`); if it was on, the square stays. Slot b is asked with `alternative: planId`, slot a as always. |
| A model of the suggestion is not downloaded | `Preview` still opens. Side B stops at that step (`↓ Noise`), is marked, and the bar offers the existing `Download 464 MB and preview`. Nothing downloads without that press. |
| Chips of side B | `Original`, then the host's steps for slot b in their order, each named like side A's chip with the same key, and the suggested fix by its row label (`Noise`, `JPEG artifacts`). Until the host has reported, the fix is placed where `apply_fix` puts it (before the first fix whose registry `order` is higher, else after the last fix). A picked chip that the other side lacks falls back to that side's newest step (`shownStep`). |
| "Complete" | A side is complete when its slot state is `ready` for this photo and square, every step is `done` or `skipped`, and no newer request is pending (`patchPending`). |
| The mark | Shown on a side that has settled and is not complete: a step `missing`, slot `stale`, `failed`, or pending after a settings change. Not shown while the side runs (the bar's running text says so) and not for `busy` (the preview is hidden then). |
| `Use B` | Enabled only when both sides are complete. Calls `use_suggestion(planId)` through the same path as the panel's `Use`. On success the comparison ends (slot b cancelled, side `a`), the preview stays open, and `Suggested` reads `In use for this photo` · `Undo`. |
| `Use B` refused with `CHANGED` | The comparison ends and the panel shows `Not used: the photo or the settings changed.` under `Suggested` (the existing line). |
| `Keep A` | The comparison ends; nothing is written; the preview stays open on side A. |
| The plan changes while comparing | A new `plan_id` for the same photo in state `suggest` with the same change (fix, model, strength within 0.005) carries on with the new id (slot b is asked again). Anything else ends the comparison: another photo, another state, another change, Suggestions switched off. |
| Closing the preview (`✕`, Esc, Start, another file) | Ends the comparison (as it ends a model candidate). |
| `Try on this photo` in the library | Replaces the suggestion in slot b, and `Preview` replaces a model candidate: the window never sends `replace` and `alternative` together. |
| Queue locked (`locked`) | `Preview` is disabled with its reason; a running comparison is hidden with the preview. |

Keyboard: `X` flips the sides (the existing key handler, `PreviewPatch.svelte:249`). `Use B` and `Keep A` follow the
segments in the tab order. After `Use B` or `Keep A` focus goes to `Show square`, because the
row they sat in is gone.

## What this spec leaves alone

- The fills themselves, the Fill list, variations and seeds.
- The Text step in the preview on the photo (still struck through), `text_strength`, `text_grow`.
- The `Found` and `Suggested` states of `autopilot-window-copy.md`, `Undo`, the Labs switch.
- The model comparison (`Try on this photo`): its row, names and `Use B` keep their behaviour.
- Settings: no new setting.

## Build split

Each task is one commit that leaves every test green, under an hour of building. "Baselines"
are the Playwright screenshots under `e2e/__screenshots__` (four projects each). A task that
needs host work is built against `e2e/fake-host.ts` and shows nothing in the app until the
feature is listed.

### Slice A: removal in the preview

**W3.1 The Remove objects chip.** 40 min. Shows nothing new until H6.
- Files: `src/lib/previewPatch.ts` (`patchRequestKey` gains `removeRev`; `patchChips` gives a
  done step's `note` as `title`; `runningText(step, name, seconds)`), its test,
  `src/lib/types.ts` (`PatchStep.done`, `.total` optional), `src/App.svelte` (`removeRev` on
  both `syncPatch` calls; the running text), `e2e/fake-host.ts` (the patch scenario runs
  `remove` with `patch_remove`), `e2e/preview-patch.e2e.ts`.
- vitest: `new Remove paint is a new request key`; `a done step with a note has the note as
  title and stays enabled`; `the running text reads Remove objects 2/5 · 4 s and drops the
  count at one window`; `a skipped Remove objects chip keeps the engine's note`.
- Playwright: `with patch_remove the chip is not struck through and shows its picture`;
  `without it the chip is struck through as before`; `a fill that waits offers Update
  preview`.
- Baselines: new `patch-remove`. Manual check after H6: a cable and a person in the test app.

**W3.2 Preview from the paint bar.** 50 min. Needs W3.1.
- Files: `src/lib/maskPaint.ts` (`lastPaintCentre(strokes)`; `removeTip(missingSize,
  preview)`), its test, `src/PaintBar.svelte` (an optional `onPreview` with `previewBlocked`),
  `src/PaintBar.test.ts`, `src/App.svelte` (`previewRemoval`: save, end, place, open, pick),
  `src/PreviewPane.svelte` (place the square before `showPatchStep` when given a point),
  `e2e/steps.e2e.ts`.
- vitest: `the button is absent without patch_remove and for other targets`; `it is disabled
  without paint, with its reason`; `the centre is the middle of the last paint stroke and
  ignores erase strokes`; `pressing it saves the strokes before painting ends`; `the tip names
  Preview only when offered`.
- Playwright: `Preview ends painting and opens the square on the paint with Remove objects
  picked`; `the bar keeps ? and Done on its first row at 1024`.
- Baselines: `paint-remove` (one more button). Manual check: the square lands on the object.

### Slice B: the Text mask

**W3.3 Text lines as a pure module.** 35 min.
- Files: `src/lib/textLines.ts` (new), `src/lib/textLines.test.ts` (new), `src/lib/api.ts`
  (`textDetect`, `cancelTextDetect`), `src/lib/types.ts` (`TextLines`).
- Does: `TEXT_SENSITIVITY_STOPS`; a store of answers keyed by photo and sensitivity; a reducer
  over `idle | searching | found | failed` with `start`, `answer`, `fail`; `linesText(count)`;
  `linePath(corners)` (the `d` of one outline).
- vitest: `12 lines, 1 line, No text found`; `Stopped. returns to idle without an error`;
  `an answer for another photo does not change the selected one`; `a kept answer is found
  without a new request`; `the outline closes on its first corner`.
- Baselines: none.

**W3.4 The paint target `text`.** 55 min. Needs W2.15 (built). Saves nothing useful before H5b.
- Files: `src/lib/maskPaint.ts` (`PaintTarget` gains `{ kind: 'text' }`; `RepairStroke.mode`
  gains `'exclude'`; `targetStep`, `targetName`, `textTip(mac, stops)`; `brushModes(target)`;
  `strokeMode(pressed, alt)`), its test, `src/PaintBar.svelte` (the modes come from a prop;
  three for `text`), `src/MaskPaint.svelte` (the hatch layer for `exclude` strokes),
  `src/styles.css` (one rule and the pattern's colours), `src/App.svelte` (`paint(target)`,
  `B`/`E`, Alt), tests.
- vitest: `the text target reads and writes strokes under text`; `the bar offers Text, Not
  text and Erase for it and Paint and Erase for the others`; `Not text writes exclude`; `Alt
  paints the opposite for one stroke and leaves Erase alone`; `an erase stroke is black in both
  masks`; `M hides both layers`; `Invert and the Fill list are absent`.
- Playwright (`themes.e2e.ts`): `Text paint and Not text paint differ in the dark, light and
  colour-blind themes` (two sampled pixels, a contrast of at least 3, as for found marks).
- Baselines: new `paint-text`. Manual check: none before H5.

**W3.5 The Text row's value.** 45 min. Needs W3.4.
- Files: `src/lib/finishRows.ts` (`textValue(strokes)`, `textValueTitle`), its test,
  `src/FinishList.svelte` (the value button, the tip sentence), `src/FinishList.test.ts`,
  `src/EnhancePanel.svelte` and `src/App.svelte` (pass `paintText`, the facts), `e2e/fake-host.ts`
  (`text_mask`), `e2e/enhance-panel.e2e.ts`.
- vitest: `the value is absent without text_mask or text_detect`; `it reads Check… without
  strokes and Edited with them`; `it is disabled with no photo open, with its reason`; `it is
  disabled with the row at Same size`; `pressing it starts painting with the text target`;
  `the Finish tip gains its sentence only with the feature`.
- Baselines: `panel-finish` (in the scenario with the feature); new `panel-finish-text`.

**W3.6 The found lines.** 55 min. Needs W3.3, W3.4.
- Files: `src/TextFind.svelte` (new: the status in the bar's slot), `src/TextFind.test.ts`
  (new), `src/MaskPaint.svelte` (the outlines as a prop), `src/PreviewPane.svelte` (passes
  them), `src/App.svelte` (ask on entering the target and on another photo), `src/styles.css`
  (the outline rule), `e2e/fake-host.ts` (`text_detect`), `e2e/steps.e2e.ts`.
- vitest: `entering the target asks once per photo and sensitivity`; `the status reads
  Finding text…, then 12 lines`; `a failure shows Could not find the text. with Try again and
  the message as title`; `a host refusal shows the host's sentence`; `the outlines are drawn
  only for the open photo's answer`; `M hides them`; `painting works while the search runs`.
- Playwright: `Check… shows the outlines and the count`; `painting Not text over a line and
  Done shows Edited`; `the bar wraps with ? and Done on the first row at 1024`.
- Baselines: `paint-text` (with outlines); new `paint-text-failed`.
- Manual check after H5: a street sign, a page of a book, a brick wall.

**W3.7 Sensitivity** (can be dropped). 40 min. Needs W3.6.
- Files: `src/TextFind.svelte` (the `Popover` with the stops), its test, `src/App.svelte`
  (writes `text_sensitivity`), `src/lib/maskPaint.ts` (the tip's sentence), `e2e/steps.e2e.ts`.
- vitest: `Thorough writes text_sensitivity 0.75 and asks again`; `Normal removes the
  parameter`; `the strokes stay`; `arrow keys move between the stops`; `the trigger shows the
  count of the chosen stop`.
- Playwright: `the popover is inside the window at 1024`.
- Baselines: new `paint-text-find`.

### Slice C: the suggestion's preview

**W3.8 The comparison as a pure module.** 45 min.
- Files: `src/lib/autopilot.ts` (`strongestPlace(regions, fix)`; `sameChange(a, b)`;
  `carriesOn(previewed, plan)`; `suggestedEntries(entriesA, stepsB, change)`),
  `src/lib/previewPatch.ts` (`sideComplete(state, mediaId, region, pending)`;
  `sideMark(state, pending, modelName)` giving `''` or the segment's `title`;
  `patchRequestKey` gains `alternative`), their tests, `src/lib/api.ts`
  (`requestPatchPreview` sends `alternative`).
- vitest: `the strongest place is the highest noise for a Noise suggestion and the highest
  jpeg for a JPEG one`; `no regions gives no place`; `a new plan id with the same change
  carries on and another strength does not`; `B's chips add Noise before JPEG artifacts by
  registry order and follow the host's steps once reported`; `a changed model keeps the chip
  count`; `a side with a missing step is not complete and its mark names the model`; `a
  running side has no mark and is not complete`; `stale reads Waits for Update preview.`.
- Baselines: none.

**W3.9 Preview in the Suggested block.** 55 min. Needs W3.8.
- Files: `src/SuggestionRows.svelte` (the button, `previewing`, the tip sentence),
  `src/SuggestionRows.test.ts`, `src/EnhancePanel.svelte` (passes `previewSuggestion`),
  `src/App.svelte` (`suggestionPick`, the slot b request with `alternative`, the placing, the
  ending rules, replacing `patchBPick` and being replaced by it), `e2e/fake-host.ts` (slot b
  from `alternative`; `CHANGED` for an unknown id), `e2e/autopilot.e2e.ts`.
- vitest: `Preview is drawn only for a suggestion and only where the preview is offered`; `it
  is disabled while the queue is locked, with its reason`; `pressing it asks slot b with the
  plan id and no replace`; `the square opens on the strongest place when the preview was off
  and stays when it was on`; `another photo ends the comparison`; `Try on this photo replaces
  it`; `the button is pressed while its comparison is open`.
- Playwright: `Preview opens the square with side B shown`; `at 1024 it switches to the
  Viewer page`.
- Baselines: the autopilot review screenshots that show `Suggested` gain one button.

**W3.10 The Plan row.** 45 min. Needs W3.9.
- Files: `src/PreviewPatch.svelte` (`compare` gains `kind: 'plan'` and `bEntries`; the shown
  entries per side), `src/PatchBar.svelte` (`PatchBarCompare` gains optional `groupLabel`,
  `tip`), `src/PatchBar.test.ts`, `src/App.svelte` (`patchCompare` for a suggestion),
  `src/PreviewPane.test.ts`, `e2e/autopilot.e2e.ts`.
- vitest: `the row reads Plan, A As set, B Suggested`; `side B shows the Noise chip and side A
  does not`; `X flips and a picked chip the other side lacks falls back to its newest step`;
  `the model comparison's row is unchanged`; `the bar's tip gains the Plan sentence only for a
  suggestion`.
- Playwright: `flipping shows the two pictures of the same square`; `the row does not cover
  the first row at 1024`.
- Baselines: new `patch-suggestion`; `patch-two-models` unchanged.

**W3.11 "not complete".** 45 min. Needs W3.10.
- Files: `src/PreviewPatch.svelte` (`bReady` from `sideComplete` of both sides, for both kinds
  of comparison; the marks), `src/PatchBar.svelte` (`aMark`, `bMark`, the disabled `title`),
  tests, `e2e/autopilot.e2e.ts`, `e2e/preview-patch.e2e.ts`.
- Does: for the model comparison too, `Use B` now waits for B's last step (its `bReady` was
  fixed to true); A's mark is drawn for both kinds.
- vitest: `B with a missing model reads B Suggested · not complete and names the model in its
  title`; `Use B is disabled with its reason until both sides are complete`; `a running side
  has no mark`; `an out-of-date side A is marked`; `Keep A is never disabled`.
- Playwright: `a suggestion whose model is missing offers the download and marks B`; `after
  the download and the run the mark goes and Use B is enabled`.
- Baselines: new `patch-suggestion-incomplete`.

**W3.12 Use B and Keep A.** 45 min. Needs W3.11.
- Files: `src/lib/autopilot.ts` (`runUse`: the one path of both buttons, with the outcome the
  panel shows), `src/SuggestionRows.svelte` (uses it), `src/App.svelte` (`useSuggestedB`,
  `keepA`, focus), `src/PreviewPane.svelte` (the callbacks by kind), tests,
  `e2e/autopilot.e2e.ts`.
- vitest: `Use B calls use_suggestion with the previewed plan id and never useCandidate`; `on
  success the comparison ends and the preview stays open`; `a refusal ends the comparison and
  the panel reads Not used: the photo or the settings changed.`; `another failure shows Could
  not use the suggestion. with Try again in the row`; `Keep A writes nothing`; `focus goes to
  Show square`.
- Playwright: `Use B ticks Noise and Suggested reads In use for this photo`; `Keep A leaves
  the Fix list as it was`.
- Baselines: none new. Manual check in the test app: a noisy phone photo, Best, 4×.

## Estimates

| Slice | Tasks | Time |
| --- | --- | --- |
| A Removal in the preview | W3.1, W3.2 | 1 h 30 |
| B The Text mask | W3.3 to W3.7 | 3 h 50 |
| C The suggestion's preview | W3.8 to W3.12 | 3 h 55 |
| | 12 tasks | about 9 h 15 |

Slice C waits for nothing. Slice A is built against the fake host and shows nothing before
H6. Slice B can be built before H5 and shows nothing before H5b; the job honours the paint only
with H5c.

## Screenshots for the review

One per project (1440 and 1024, Chromium and WebKit); the task's own diff shows changed baselines.

1. `patch-remove`: the chip done, the fill in the square (W3.1).
2. `paint-remove`: the bar with `Preview` (W3.2).
3. `panel-finish-text`: the Text row with `Check…` (W3.5).
4. `paint-text`: outlines, `Text` paint, `Not text` hatch (W3.4, W3.6); `paint-text-failed`.
5. `paint-text-find`: the stops (W3.7).
6. `patch-suggestion`: the Plan row, side B (W3.10).
7. `patch-suggestion-incomplete`: the mark and the disabled `Use B` (W3.11).
8. By hand, not a baseline: the Text bar at 1024 and at `interface_scale` 1.25; the hatch in
   the high-contrast and colour-blind themes.

## Later

- Text in the preview on the photo, from the kept lines.
- A click on an outline to take the line out; `N` for the next line.
- Removal variations to choose from in the preview.
- A result row that says its plan was suggested (`ResultUi.suggested`, `autopilot.md` 4.3).

## What may not work as drawn

- **A job-exact fill may be slow.** A large object with the classic fill can take long; the
  rule (above 5 s it waits for a click) keeps the preview honest but may make `Update preview`
  the usual case. No time was measured for this draft. If nearly every fill waits, the bar
  button could read `Preview · about 0:20` from the host's estimate.
- **Chained objects.** A fill reads pixels another object's fill wrote when their windows
  overlap. If H6 cannot match the job there, the lane says so in the step's `note` and the
  chip shows it as `title`.
- **128 as "leave alone".** An 8-bit mask has no exact one half. If the engine's test shows a
  difference, the host writes 16-bit or the engine treats 127 to 128 as none.
- **Lines found twice.** The window shows the lines of the photo as it is; the job finds them
  after the fixes. After a strong Noise or Low light fix they can differ. The tip says so; if
  it confuses in testing, `text_detect` takes the plan's fixes (slow) or the tip is all there is.
- **The sensitivity stops** 0.25 and 0.75 move the detector's thresholds by 0.05; whether that
  is a visible difference was not measured. W3.7 is dropped if it is not.
- **Alt while painting** may be taken by the platform (window drag on some Linux desktops).
  The `Not text` segment always works; the builder drops the Alt rule there.
- **Side B's chip order** is predicted until the host reports. A wrong guess shows for a
  moment as a waiting chip in the wrong place, then corrects itself.
- **Three segments and a list in the Text bar** wrap at 1024; `?` and `Done` stay on the first
  row (the rule of the bar).

## Open questions

Only the owner can decide these. Each has the answer this spec is built on.

1. **May a removal fill run by itself in the preview?** Built as: only when it is expected to
   take 5 s or less; otherwise `Update preview`, and the Generative fill never. The alternative
   is a quick stand-in fill for the preview, which would not be the job's picture.
2. **Does Text get a sensitivity control?** Built as: yes, three stops in the paint bar
   (W3.7), written as `text_sensitivity` for every photo. It is the cheap correction before
   painting. It is the first thing to drop: W3.3 to W3.6 stand without it.
3. **May `Preview` offer the suggested model's download?** Built as: yes, through the bar's
   existing `Download 464 MB and preview`, never by itself; `Use` still never downloads. The
   alternative is `Preview` disabled until the model is there, which hides the comparison from
   exactly the photos that need a new model.
