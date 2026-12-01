# GUI wave 2 for 0.7.0: the controls of the new engine features

Draft for review, 2026-12-01. Not yet reviewed by a second model and not run against the app.

Build spec for the features of the expanded 0.7.0 scope
(`Notes/070-work/scope-070-expanded.md`) whose engine is done and whose window part is missing
or a placeholder. It follows `gui-070-round.md` (the preview on the photo, Quality first, the
model list) and keeps its rules: explanations sit behind `?`, existing cards and rows stay as
they are unless a feature needs them changed, no new visible prose, LocalSR's own tokens and
components (`src/styles.css`, `FixList`, `EnhancePanel`, `Popover`, `ModelPicker`, `HelpTip`,
`PaintBar`, the library's size rows).

Line numbers refer to `2be13c64` on `w/070-wave2` (= `rc/0.7.0`). Every reference also names
its function, selector or text. Paths are relative to `desktop/` unless they start with
`docs/`, `src/localsr/` or `Notes/`.

Not in this spec: the autopilot window (`docs/design/autopilot.md` §4) and a prompt for
generative upscaling (decided: none).

## Inventory

"Engine" is the Python worker, "host" the Rust side, "window" the Svelte side.

| # | Feature | Engine and host | Window today | Missing |
| --- | --- | --- | --- | --- |
| 1 | Masks for any step | Engine: any stage may carry `mask_path` and is blended once (`_apply_stage_mask`), but the registry allows it only for `remove`, `repair`, `text` (as an edit of its detection) and `grain` (`steps.json`, `supports_mask`); a video stage refuses a mask. Host: paint is kept for two steps only (`PAINTED_STEPS = ["repair", "remove"]`, `src-tauri/src/repair_mask.rs:266`, own database columns each). | Painting for Dust & scratches only (`PaintBar.svelte`, `MaskPaint.svelte`, `paintRepair` in `App.svelte:4837`). | Host and engine work first (H1), then the window (W2.21). **Not "engine done".** |
| 2 | Video section preview | Engine: `start_frame`, `end_frame` on a video job (`video_pipeline.py:186`), results and queue timing already read them (`results.rs:261`, `queue_timing.rs:97`). Host: Start always sends `None` (`commands.rs:7368`, `:7464`). | The source video plays in the viewer with a transport (`VideoComparison`, `VideoTransport.svelte`). No in/out, no section run. | Host: a range on Start (H2). Window: everything (W2.22 to W2.24). |
| 3 | Automatic dust detection | Done: `find_marks`, `cancel_find_marks`, `clear_found_marks`, `get_found_marks`, `get_found_mask` (`found_marks.rs:349-400`), `repair_found` and `repair_rev` on the media item, `marks_per_megapixel` and `many` in the answer, default 0.35. | Only the type field `repair_found` (`lib/types.ts:262`). No call in `lib/api.ts`. | All of it (W2.17 to W2.20). |
| 4 | Target size | Done in all three languages (`lib/targetSize.ts`, `target_size.rs`, `target_size.py`); the plan line already says `Upscale ×3.2 to …` and `Resize to …` (`targetLabel`); the host refuses a pixel target the format cannot store when settings are saved (`validate_for_format`, `commands.rs:5920`). | No control writes `target_size`. `sizeResult` (`App.svelte:921`) ignores it. The window does not know the format limits. | The control, the format limit, the result size (W2.6 to W2.8). |
| 5 | DNG output | Done: `output_format: "dng"`, always 16-bit, a photo that is not a RAW is saved as a 16-bit TIFF (`input_for_photo`, `commands.rs:2065`), Compare refuses a DNG above 179 MP with its own sentence (`image_io.py:510`). | The Format list shows `DNG` when the engine announces it (`imageFormatChoices`). Nothing says what happens to a photo that is not a RAW. | States and copy (W2.9). |
| 6a | Temporal denoise (video) | Done: step `temporal_denoise`, `strength` 0 to 100, default 75, feature `video_temporal_denoise`, refused with HDR preservation, left out of the preview. | Nothing. The plan would list a stored step (`stepStageRow`, `lib/plan.ts:433`). | A Fix row (W2.4). |
| 6b | Film grain (photos, video) | Done: step `grain`, `strength` 0 to 100 (25), `size` 1 to 8 px, `colour`, `seed`, feature `film_grain`, refused with HDR preservation. | Nothing (the plan knows the kind `grain`). | A Finish row (W2.3). |
| 7a | 10-bit SDR export | Done: `video_bit_depth` 8 or 10; refused with H.264 and ProRes 422 (`commands.rs:5908`); De-flicker, added frames and Colour must be off; frame-by-frame only. | Types and label maps only (`lib/types.ts:500`). | An Output row and the lock rules (W2.10). No engine feature name was found for it (H3). |
| 7b | Image-sequence export | Done: container `sequence` with `png16` or `tiff16`, `.frames` folder, WAV beside it; results know sequence folders. | Labels only (`CONTAINER_LABELS.sequence`, `VIDEO_CODEC_NAMES.png16`); `containerChoices` never offers it. ProRes 422 HQ (`prores_hq`) likewise. | Output choices, the output line, the Outputs row (W2.11). |
| 7c | Image sequence as video input | Done: `import_image_sequence(first_frame)` opens its own dialog, `set_image_sequence_fps(media_id, fps)`; `image_sequence`, `sequence_fps` on the media item. | Nothing calls them. | Two File menu entries and a rate row (W2.14). |
| 8a | Video SDR to HDR | Done: step `sdr_to_hdr`, `format` `pq` or `hlg`, `strength` 0 to 1 (0.5), feature `video_sdr_to_hdr`; needs a 10-bit format; refused with ProRes 422 HQ and sequences. | Nothing (the plan knows the kind). | An Output choice (W2.12). |
| 8b | Film and scan modes | Done: `deinterlace` modes `film` (inverse telecine, only at 29.97 or 30 fps) and `detect`, feature `video_inverse_telecine`, command `scan_check(media_id)`. | The Scan row offers `frame` and `field` only (`ScanChoice`, `lib/stepRows.ts:49`). `scan_check` is not called. | Two options (W2.13). |
| 9 | Text | Done: step `text` after the main model (phase `grade`, order 1), feature `image_text`, fetches a 4.7 MB detector at the first job, does nothing without a main model. No `text_detect` command, so the detection cannot be shown or edited yet. | Nothing. | A Finish row (W2.5). The mask editor is Later (H5). |
| 10a | Dehalo, Natural sharpen | Done: steps `dehalo` (strength 1) and `sharpen` (0.5), photos and frame-by-frame video, features `image_dehalo`, `image_sharpen`, refused with HDR preservation. | Nothing. | Finish rows (W2.1, W2.2). |
| 10b | Face recovery | Done below the window: `w/070-faces` is merged, step `faces` is in `steps.json` (phase `grade`, order 2, after Text), `strength` (`ui_default` 0.7), feature `image_faces`, catalog model `localsr_faces_x1` (the pilot as a stand-in until the trained model is hosted), the detectors in the step's `downloads`; the legacy `face_restore` is gone from the host and the window. | The Faces row (W2.25); the legacy fields are gone (W2.26). | Built (W2.25, W2.26). |
| 10c | Object removal | Done: step `remove`, `get_step_strokes` and `set_step_strokes` with the step id, `remove_marks` on the media item, methods `auto`, `classic`, `gan`, `generative`. The preview does not show the step. | Nothing: no row, no paint, `lib/api.ts` has only the repair wrappers. | Row and paint (W2.15, W2.16). |
| 11 | Qwen Image Edit "Small" | Another lane. | The edit model's sizes are lines of `ModelSizes.svelte` in the library. | Nothing from this spec; see "What this spec leaves alone". |

Headline: of the eleven features, DNG is the only one with a (partial) control. Two are not
ready below the window (masks for any step, video section) and one is not merged (faces).

## Work below the window that this spec needs

None of it is designed here beyond the contract the window relies on. Tasks name which of
these they wait for; every other task is window-only.

| # | What | Contract the window uses | Blocks |
| --- | --- | --- | --- |
| H1 | Paint for any step that takes a mask. Engine: `supports_mask` for `noise`, `blur`, `jpeg`, `colour`, `lowlight`, `dehalo`, `sharpen`, `faces` (today Dehalo and Natural sharpen refuse one). Host: strokes per photo and step in one table instead of two column sets; the mask drawn with a soft edge; `mask_path` filled on Start and on the preview for `fix_stages` and `step_stages`. | `get_step_strokes` / `set_step_strokes` accept every step with `supports_mask`; the media item carries `step_areas: Record<string, number>` (stroke count per step); host feature `step_areas`. A photo without paint for a step runs it on the whole photo. | W2.21 |
| H2 | A frame range on Start. | `start_jobs` input gains `video_range: { start_frame, end_frame } | null` (end exclusive; the engine counts its end frame as part of the range, so the host sends it one lower) for a single video; the result row carries `section: true`. Where the file goes is open question 4. | W2.24 |
| H3 | Feature names for video delivery. `server.py` lists none for 10-bit SDR, sequence export or sequence import. | `video_high_depth_sdr`, `video_sequence_output`, `video_sequence_input` in `engine.features` (or the names the lane prefers; W2.10, W2.11 and W2.14 read them from one constant each). | gating of W2.10, W2.11, W2.14 |
| H4 | Merge `w/070-faces`; list the 3.8 MB face detector and the 4.7 MB text detector in a step's downloads. | Step `faces` in `steps.json` with `strength` (`ui_default` 0.7), feature `image_faces`, a catalog model with purpose `face_recovery`. | W2.25, W2.26 |
| H5 | `text_detect` command and the three-level edit mask. | Later. | the Text mask editor (Later) |
| H6 | Remove objects in the preview. | Later. | nothing here |

Small finding for whoever touches `found_marks.rs`: the doc comment of `find_marks` (`:346`)
says the default is 0.5; the constant is 0.35.

## Decisions

| # | Question | Decision |
| --- | --- | --- |
| D1 | Where do the steps go that run after the main model (Faces, Text, Dehalo, Natural sharpen, Film grain)? | A second list, **Finish**, in the Result block under the Upscaler row. Same rows as Fix. With nothing ticked it is one line. The Fix tip says "before the picture is enlarged", which is false for these. The sharpen lane asked for the same group (`docs/design/sharpen-and-dehalo.md` §"What the designer needs", 5). |
| D2 | Where does Temporal denoise go? | A row of the Fix list for videos: it runs before the fixes. |
| D3 | Where does SDR to HDR go? | The Output sheet's `Colour output` row, which today exists only for an HDR source. It decides what is written, like the HDR choice beside it. |
| D4 | How is a target size entered? | A fifth segment `Custom` in the Size row, with a popover. The Result head keeps showing the pixels. |
| D5 | One paint mode | Painting gets a target: Dust & scratches, Remove objects, or the area of a step. One bar, one overlay, one set of keys. Each target has its own strokes. |
| D6 | Where is Find marks? | Only in the paint bar of Dust & scratches: the result has to be looked at, and that is where it is seen. |
| D7 | What does a video range do? | It is for the preview only. Start always runs the whole video. |
| D8 | Film grain for photos | Shown (the scope note leaves it to this spec). It is the last Finish row. |
| D9 | Dehalo and Natural sharpen | The strength switch of the fixes and nothing else (owner: no halo width, no detail size). |
| D10 | Text | A tick and nothing else in 0.7.0. Its mask editor needs H5. |
| D11 | Image sequences | Opened from the File menu, not from a new button. |

## What other products do, and what is taken from them

Only interaction patterns are taken. Product behaviour is cited from memory of their manuals
and was not re-read for this draft; the builder does not depend on any of it.

| Control | Product and pattern | Taken | Not taken |
| --- | --- | --- | --- |
| Finish list | Topaz Photo AI: one list of enhancements in which Sharpen, Preserve text and Recover faces follow the upscale. Lightroom: Grain sits in Effects, after Detail. | A list in pipeline order, each entry on or off with its amount. | Autopilot adding entries by itself. |
| Dehalo, Natural sharpen | Topaz Photo AI Sharpen: a strength and nothing else in its default view. | Three stops. | Radius, masking and detail sliders (Lightroom Detail). |
| Film grain | Lightroom Effects › Grain (Amount, Size, Roughness); Topaz Video AI Grain (Amount, Size). | Amount and Size. | Roughness; a seed field. |
| Temporal denoise | DaVinci Resolve keeps Temporal NR and Spatial NR as separate controls. | Two rows, Noise and Temporal denoise, that can both be ticked. | Frame count and motion range fields. |
| Target size | Gigapixel: scale buttons plus a custom size in width, height or long edge with px, in, cm and PPI. Lightroom Export: `Resize to Fit` with a kind list and a Resolution field. | `Custom` beside the scales; kind list, number, PPI. | Crop to the print sheet. |
| Format limit | Lightroom Export warns before export that a size cannot be written. | The reason before Start, on the option and in the foot. | |
| DNG | DxO PureRAW and Lightroom Enhance: the result is a Linear DNG chosen as an output format. | A Format entry. | A separate "send to Lightroom" button. |
| Bit depth, sequences | Resolve Deliver page: format, codec and bit depth in one column; image sequences are a format. | A `Bit depth` row; `Image sequence` as a container. | Per-codec profile lists. |
| SDR to HDR | Resolve's output colour space on delivery; Topaz Video AI's SDR-to-HDR model with one strength. | A choice of the output colour and one amount. | Exposure, highlight and saturation sliders. |
| Scan | Topaz Video AI input type: Progressive, Interlaced, Telecine. | `Film` as a kind of source. | |
| Sequence input | Resolve's media pool shows numbered stills as one clip; After Effects `Interpret Footage › Assume this frame rate`. | One video row; a rate that can be set. | Automatic collapsing of numbered photos (plain import keeps them single). |
| Section preview | Resolve and Premiere: `I` and `O` mark in and out. Topaz Video AI: trim handles on the timeline and a Preview button that renders a few seconds and loops them. | The keys, the handles, a preview that loops. | The range limiting the export (D7). |
| Find marks | Lightroom `Visualize Spots` (a view that makes dust stand out, the user removes spots); scanner software (SilverFast SRDx) with a detection level and a marked overlay before removal. | A level with three stops, an overlay in its own colour, edit before the fill. | A threshold slider with a live black-and-white view. |
| Remove objects | Lightroom Remove panel and Photoshop Remove tool: brush over the object; the fill method is chosen in the tool. Pixelmator Pro Repair: paint, done. | Paint, with the method in the bar. | Three variations to pick from (Later). |
| Area of a step | Lightroom masks (brush Add, Subtract, Invert) and Topaz Photo AI's per-enhancement mask refine. Capture One layers. | Brush, erase, invert; the step's popover names its area. | Subject and sky detection, layers, feather and flow sliders. |
| Faces | Topaz Photo AI Recover faces: on or off with a strength. | The same. | Per-face toggles (needs a probe, see `Notes/070-work/faces/ui-needs.md` 5). |

## 1. The Finish list and the new Fix row

### Layout

1440 × 900, a photo, Natural sharpen ticked, the rest collapsed:

```
 Result                                              6000 × 4000
 Size ?        [ Same ][ 2× ][ 3× ][● 4× ][ Custom ]
 Upscaler ?    [ LocalSR Photo M                      ▾ ]
 Backgr. ?     [● Keep ][ Remove ]
 Finish ?                                            More (4)
 ☑ Natural sharpen                              [ Medium ▾ ]
```

Nothing ticked (the state of a new install): one line.

```
 Finish ?                                            More (5)
```

Opened:

```
 Finish ?                                            Fewer
 ☐ Faces  Labs
 ☐ Text  Labs
 ☑ Dehalo                                         [ Full ▾ ]
 ☑ Natural sharpen                              [ Medium ▾ ]
 ☑ Film grain                                      [ 25% ▾ ]
```

The head is a `.panel-row` whose key is `Finish` with its tip and whose value is the
`link-button` (`More (n)` / `Fewer`, the look of `.fix-more`). The rows use `.fix-list`,
`.fix-row`, `.fix-check`, `.fix-tag`, `.fix-value` unchanged. Order: the registry's
(`fixRowOrder`: phase `face`, then `grade` by `order`).

Popovers (width 230, the look of the Low light popover without its notes):

```
 ┌ Natural sharpen ───────────┐   ┌ Film grain ─────────────────┐   ┌ Faces ──────────────────────┐
 │ [ Light ][● Medium ][ Full ]│   │ Amount                  25% │   │ Strength                70% │
 │ See it on this photo        │   │ ──────o──────────────────── │   │ ───────────────o─────────── │
 └────────────────────────────┘   │ Size                   1 px │   │ Model   <the face model>    │
                                   │ o────────────────────────── │   │ See it on this photo        │
                                   │ ☐ Colour                    │   └─────────────────────────────┘
                                   │ See it on this photo        │
                                   └─────────────────────────────┘
```

Text has no value and no popover. A video's Fix list gains one row, behind `More fixes (n)`
until it is ticked:

```
 ☑ Temporal denoise                                  [ 75% ▾ ]
```

### Copy

| Where | String |
| --- | --- |
| Head | `Finish` |
| Link | `More (5)` · `Fewer` |
| Finish `?`, photo (label `Finish`) | `What is done to the finished picture, after the fixes and the enlargement, at its final size. Faces restores small or soft faces; a restored face can look different from the person, so check it. Text keeps lettering readable: it finds the lines of text and makes them again from the photo instead of letting the upscaler redraw them. It does nothing at Same size, and the first use downloads 4.7 MB. Dehalo removes the bright and dark rims beside edges that over-sharpened photos and some upscalers leave. Natural sharpen makes edges crisper without rims and leaves noise alone; an upscaler already sharpens, so use less after one. Film grain adds grain, which hides the smooth look of a strong noise fix. None of them is saved in a recipe.` |
| Finish `?`, video | The Dehalo, Natural sharpen and Film grain sentences, `picture` read as `video`, then: `Grain makes the file larger: at strength 30 about four times.` and `They are not available while HDR is preserved.` Faces' sentence only when the row is offered. |
| Rows | `Faces` · `Text` · `Dehalo` · `Natural sharpen` · `Film grain`; tag `Labs` on Faces and Text |
| Row `title` | Faces: `Restores small or soft faces.` · Text: `Keeps lettering readable when the photo is enlarged.` · Dehalo: `Removes the bright and dark rims beside edges.` · Natural sharpen: `Crisper edges without rims.` · Film grain: `Adds grain to the finished picture.` (`… finished video.`) |
| Strength stops, Dehalo | `Light` 0.4 · `Medium` 0.7 · `Full` 1 (the fixes' `STRENGTH_STOPS`, default Full) |
| Strength stops, Natural sharpen | `Light` 0.25 · `Medium` 0.5 · `Full` 1, default Medium; titles `25 % of the effect`, `50 % of the effect`, `The whole effect` |
| Row value | Dehalo, Natural sharpen: the stop, or `55%` for a stored amount off the stops (`strengthLabel`) · Film grain: `25%` · Faces: `70%`, and ` · 85 MB` while its model is not downloaded (as Low light) |
| Film grain popover | `Amount` (5 to 100, step 5) · `Size` (1 to 8 px, step 0.5; value `1 px`, `2.5 px`) · check `Colour`, `title` `Grain in each colour channel instead of grey grain` |
| Faces popover | `Strength` (10 to 100, step 5) · `Model` and the catalog name |
| Popover link | `See it on this photo` / `See it on this frame` (existing; where the preview is offered) |
| Fix row | `Temporal denoise`; `title` `Takes out noise that changes from frame to frame by comparing each frame with its neighbours.` |
| Temporal denoise popover | `Strength` (5 to 100, step 5), default 75 |
| Fix `?`, video, added sentence | ` Temporal denoise compares each frame with the frames around it and runs before the other fixes; cuts and motion are followed. It can be ticked together with Noise.` |
| Preview chip of Temporal denoise | struck through (the existing "cannot be shown" chip), `title` `Needs the frames around this one, so it is not shown on one frame.` |

### State rules

| Row | Shown | Disabled, with this `title` |
| --- | --- | --- |
| Whole Finish list | Tasks Upscale and Restore, photo or video; not in Edit; not with a temporal video model (`usingTemporalVideo`); at least one of its rows is offered. | |
| Dehalo, Natural sharpen, Film grain | The engine lists `image_dehalo` / `image_sharpen` / `film_grain`, or the step is stored. | Video with HDR preserved: `Not available while HDR is preserved.` (the row reads unticked, as De-flicker does, `isRowTicked`). Engine without the feature and the step stored: `This engine cannot do this. Update LocalSR.` |
| Text | Photos; the engine lists `image_text`, or stored. | No enlargement (`restoring`, or a target that only resizes): `Needs an enlargement: at Same size the text is not redrawn.` Ticked and disabled it stays ticked and can be unticked. |
| Faces | The engine lists `image_faces` and the catalog has a `face_recovery` model, or stored. | Video with an HDR source: `Not for HDR video.` Model too heavy: the Low light wording (`Not available on this Mac: Faces needs …`). |
| Temporal denoise | Video, frame-by-frame, the engine lists `video_temporal_denoise`, or stored. | HDR preserved: `Not available while HDR is preserved.` |
| Every row | | A job runs (`settingsLocked`): locked like the Fix rows, no own title. |

A tick writes `settings.step_stages` (`withStepStage`): `{ step, params }` with the default
(`dehalo` `strength: 1`, `sharpen` `strength: 0.5`, `grain` `strength: 25, size: 1, colour:
false`, `temporal_denoise` `strength: 75`, `faces` `strength: 0.7` and its `model_id`, `text`
no params). Unticking removes the entry. The seed is never written (the engine's 0).

Sliders behave like Low light's: the number follows the pointer, nothing is saved until
release, `previewStepParams` remixes the preview while dragging (Film grain and Faces; not
Temporal denoise, which the preview leaves out). Keyboard: the stops are a radiogroup
(`radioGroupKeydown`), sliders take the arrow keys, Esc closes the popover and returns focus to
the row's value.

A ticked collapsed list never hides a ticked row (`splitFixRows` with no common rows). The
plan line, the plan sheet and the preview chips need no change: `stepStageRow`
(`lib/plan.ts:433`) names every stored step by its registry label. `PlanStage['kind']`
(`:150`) gains `'dehalo' | 'sharpen' | 'text' | 'temporal_denoise' | 'faces'`.

## 2. Target size, formats and video delivery

### Target size

```
 Size ?        [ Same ][ 2× ][ 3× ][ 4× ][● Custom ]
                                    ┌ Size ────────────────────────────┐
                                    │ [ Long edge    ▾ ] [   3000 ] px │
                                    │ PPI                [        ]    │
                                    │ 3000 × 2000 px · ×3.2            │
                                    └──────────────────────────────────┘
```

Print size:

```
 │ [ Print size   ▾ ] [ 20 ] × [ 30 ] [ cm ▾ ] │
 │ PPI                [ 300 ]                  │
 │ 3543 × 2362 px · ×3.7                       │
```

| Where | String |
| --- | --- |
| Segment | `Custom`; `title` `An exact size in pixels, or a print size` |
| Popover head | `Size` |
| Kind list | `Long edge` · `Width` · `Height` · `Print size` |
| Units | `px`; print: `cm` · `in` |
| PPI field | label `PPI`; empty for a pixel size means none is written; `aria-label` `Pixels per inch` |
| Status line, one photo open | `3000 × 2000 px · ×3.2` · `1500 × 1000 px · resize only` |
| Status line, no photo or several | pixel kinds: none · print: `3543 × 2362 px sheet` |
| Errors (the status line in `.inline-warning` colours) | the strings of `targetBox` and `planTarget` (`lib/targetSize.ts`) as they are, and `A WebP image holds at most 16383 pixels on a side. Choose a smaller size or another format.` (`JPEG`, `65500`) |
| Result head (`sizeResult`) | one photo: `3000 × 2000`; otherwise `describeTarget`: `3000 px`, `3000 px wide`, `20 × 30 cm at 300 PPI` |
| Size `?`, added to the photo texts | ` Custom asks for an exact size: a long edge, a width or a height in pixels, or a print size at a PPI. The model works at its own scale and the result is resized to the exact pixels. A size less than 5 % above the photo's only resizes it, and no model runs. The photo is never cropped: a print size is a sheet the photo is fitted into. The PPI is written into the file.` |

Rules:

- `Custom` is offered for photos in the Upscale task only (`target_size` is sent only there,
  `lib/startInput.ts:116`). Not for a video, not in Restore, not in Edit.
- Pressing `Custom` for the first time writes a long edge equal to what the Result head shows
  now (the open photo's long edge times `output_scale`; `4000` with no photo), no PPI, and
  opens the popover with focus in the number field. Pressing it again opens the popover.
- Pressing `Same`, `2×`, `3×` or `4×` writes `target_size: null`; `output_scale` was kept.
- A field is taken on Enter or on leaving it, not per key. A value that makes no valid box, or
  that the chosen format cannot store, is not saved: the field keeps the text, gets
  `aria-invalid`, and the status line gives the reason. Esc restores the saved value.
- Changing the kind keeps the number between the three pixel kinds; to and from `Print size`
  it writes the default `20 × 30 cm` at `300` or the last pixel value of this session.
- A size above the model's scale is no error (the result is resized up). Above 16 times the
  photo it is (`planTarget`'s sentence).

### Format limits

`lib/targetSize.ts` gains `formatMaxEdge(format)` (WebP 16383, JPEG 65500, else 65535, the
mirror of `format_max_edge` in `target_size.rs:75`) and the fixture
`tests/fixtures/target-size-cases.json` is the place for its cases if the host's are there.

- **In the Size popover**: a pixel kind above the limit of the chosen format is refused as
  above.
- **In the Output sheet**: a Format option that cannot store the current size is disabled and
  reads `WebP · up to 16383 px` (the pattern of ` · no transparency`,
  `OutputSheet.svelte:117`). "The current size" is the pixel target, or for a print size or a
  factor the open photo's result.
- **In the foot**, as an `.inline-warning` beside the existing ones (`EnhancePanel.svelte:1409`
  onward), when the open photo's result is above the limit through a factor or a print size:
  `4× makes this photo 24000 px wide. A WebP image holds at most 16383 pixels on a side.`
  Start stays enabled: other photos of a batch may fit, and the engine refuses an oversized
  photo before any model runs with the same reason.

### DNG

| Where | String |
| --- | --- |
| Format option, a RAW photo is in the queue | `DNG` |
| Format option, no RAW photo in the queue | `DNG · RAW photos only`, disabled unless it is the stored choice |
| Format option, engine without DNG and stored | enabled as today; `title` `This engine cannot save DNG files. Update LocalSR or choose another format.` |
| Format `?`, added | ` DNG is for camera RAW photos: the result is a Linear DNG that Lightroom, Capture One or darktable keep editing as a RAW file. It is always 16-bit. A photo that is not a RAW is saved as a 16-bit TIFF instead.` |
| Output line, DNG chosen, the open photo is not a RAW | `TIFF 16-bit`; `title` adds `This photo is not a camera RAW, so it is saved as a 16-bit TIFF.` |
| Compare tab, a DNG result above 179 MP | the engine's sentence as it comes, in the existing `.comparison-error`; no new control |

`lib/outputFormats.ts` gains `isRawName(name)` with the host's list (`RAW_EXTENSIONS`,
`commands.rs:39`: dng, cr2, cr3, nef, nrw, arw, srf, sr2, raf, orf, rw2, pef, srw, 3fr, iiq,
erf, rwl, mrw, mef, mos, dcr, kdc). The metadata check and the quality slider behave as they
do for TIFF. With the background removed the existing rule wins (PNG, the existing note).

### Video output

The video half of the Output sheet, new parts marked `+`:

```
 Container ?       [ MP4                            ▾ ]     + Image sequence
 Video format ?    [ Automatic · AV1                ▾ ]     + Apple ProRes 422 HQ · PNG 16-bit · TIFF 16-bit
+Bit depth ?       [● 8-bit ][ 10-bit ]
 Video quality · CRF ?  ───────o──────  18
 Colour output ?   [ SDR                            ▾ ]     + shown for SDR sources too
+HDR strength ?    ─────────o────────  50                   only with an HDR choice
 ☐ Clean up audio ?
```

| Where | String |
| --- | --- |
| Container option | `Image sequence` |
| Video formats of `Image sequence` | `PNG 16-bit` · `TIFF 16-bit` |
| Video format in MOV | `Apple ProRes 422 HQ · 10-bit · via macOS` (or `via FFmpeg`, `needs your FFmpeg`, as the suffix of the other system codecs) |
| Row | `Bit depth`, segments `8-bit` · `10-bit` |
| Bit depth `?` | `10-bit keeps smoother gradients in skies and shadows and is what an editing program expects from an intermediate. The video is worked on in full precision, which takes more memory and time. It needs AV1, VP9, FFV1 or HEVC. De-flicker, added frames and Colour work on 8-bit pictures and are off with it.` |
| Container `?`, added | ` Image sequence writes one 16-bit picture per frame into a folder, with the sound beside it as WAV, for editing programs.` |
| Colour output, SDR source | `SDR` · `HDR10 (PQ) · 10-bit · Labs` · `HLG · 10-bit · Labs` |
| Colour output `?`, SDR source | `SDR writes the video as it is. HDR10 and HLG stretch the highlights for an HDR screen: shadows, mid-tones and skin keep their brightness. HDR strength sets how bright white becomes, from about 330 to 1000 nits. The video is written in 10-bit.` |
| Row | `HDR strength` (0 to 100, step 5, default 50); `?`: `How bright full white becomes on an HDR screen: 0 is about 330 nits, 100 is 1000.` |
| Output line | `Image sequence · PNG 16-bit · <folder>`; with 10-bit SDR ` · 10-bit` after the format; with SDR to HDR ` · HDR10` or ` · HLG` |
| Outputs row of a sequence | the folder's name; actions `Open folder` · `Show in Finder` (the platform's existing word) |
| Viewer, a sequence result | its first frame, and in the existing `.comparison-note`: `An image sequence is shown by its first frame.` |

Bit depth states:

| Situation | The row |
| --- | --- |
| Not offered: a temporal video model, HDR preserved, an engine without the feature (H3) | hidden |
| H.264 or Apple ProRes 422 | `10-bit` disabled, `title` `H.264 is written in 8-bit here. Choose HEVC, AV1, VP9 or FFV1.` (`Apple ProRes 422 …; choose ProRes 422 HQ.`) |
| Apple ProRes 422 HQ | `10-bit` pressed, `8-bit` disabled, `title` `ProRes 422 HQ is always 10-bit.` |
| `Image sequence` | hidden (the format's name says 16-bit); the CRF row is hidden too |
| SDR to HDR chosen | `10-bit` pressed, `8-bit` disabled, `title` `HDR video is always 10-bit.` |
| De-flicker, added frames (`Frames` not at the source rate) or the Colour fix is on | `10-bit` disabled, `title` `Turn off De-flicker, added frames and Colour first: they work on 8-bit pictures.` naming only the ones that are on |
| `10-bit` is on | the De-flicker and Colour rows and the `Frames` choices that add frames are disabled, `title` `Not available with 10-bit output.` |

The builder reads the engine's own list for the last two rows (`_run_video_job`'s high-depth
guard in `src/localsr/core/video_pipeline.py`, and `validate_settings`,
`commands.rs:5880-5915`) and adds Temporal denoise or Film grain to both sentences if the
engine refuses them there; the docs name only De-flicker, added frames and Colour.

Colour output states: the HDR choices are offered when the engine lists `video_sdr_to_hdr`,
the source is SDR and the model is frame-by-frame. Choosing one writes the step
(`{ step: 'sdr_to_hdr', params: { format: 'pq' | 'hlg', strength } }`) and, in the same
update, moves a format that cannot hold it (H.264, ProRes 422, ProRes 422 HQ, a sequence) to
`Automatic` in MP4; while it is chosen those formats and `Image sequence` are disabled with
` · SDR only`. `SDR` removes the step. For an HDR source the row is what it is today.

### Scan: Film

The Scan list (`scanOptions`, `lib/stepRows.ts:122`) gains two entries before
`Field order by hand`:

| Option | Stored | Offered |
| --- | --- | --- |
| `Film · 23.976 fps` | `{ mode: 'film', parity: 'auto' }` | the engine lists `video_inverse_telecine` and the video runs at 29.97 or 30 fps; otherwise absent |
| `Find out when it starts` | `{ mode: 'detect', parity: 'auto' }` | the engine lists `video_inverse_telecine` |

Scan `?`, added: ` Film is for cinema material that was put on video: it carries each film
frame in three and two halves, which shows as stripes on two frames out of five. Film puts
the frames back together, and the video runs at 23.976 fps again. Find out when it starts
looks at the first frames and chooses.` The Result head's rate follows (`scanRate`: Film is
four fifths of the source rate), and the plan line names the step `Inverse telecine`
(`deinterlaceName`; `Deinterlace` for the other choices, as today). The row's visibility rule (`scanRowShown`) is unchanged, and
an image sequence never shows the row. `scan_check` is not called in this round.

### Image sequence as a video

File menu, after `Add Folder…` (`native_menu.rs:190`):

```
 Open Image Sequence Folder…
 Open Image Sequence from First Frame…
```

Each calls `import_image_sequence(first_frame)`, which opens the host's own dialog. The
sequence is one video row in the queue. Its panel head (`Your video`) gains one row:

```
 Source rate ?   [ From the sequence · 24 fps        ▾ ]
```

| Where | String |
| --- | --- |
| Row | `Source rate` |
| Options | `From the sequence · 24 fps` (no override; the rate the probe reports) · `23.976` · `24` · `25` · `29.97` · `30` · `50` · `59.94` · `60` (each ` fps`) |
| `?` | `How fast the numbered pictures follow each other. LocalSR takes the rate from the sequence's own sequence.json, or 24 fps without one. Choose another when you know the rate the pictures were made at.` |
| A probe that failed (gaps, duplicates, sizes) | the host's message in the queue row, as for any file that cannot be opened |

Choosing a rate calls `set_image_sequence_fps(media_id, fps | null)`. A stored rate that is
not in the list is listed as itself. The row is shown only for a media item with
`image_sequence`; disabled while a job runs.

## 3. Painting: objects, found marks, areas

### One paint mode

`paintRepair`, `loadPaint`, `savePaint` and `endPainting` (`App.svelte:4837-4905`) take a
target instead of assuming Dust & scratches:

```ts
type PaintTarget =
  | { kind: 'repair' }
  | { kind: 'remove' }
  | { kind: 'area'; step: string; label: string };   // label: the row's name
```

Strokes are read and written with `get_step_strokes` / `set_step_strokes` and the target's
step id (`repair`, `remove`, or the area's step). One target is painted at a time; choosing
another saves and ends the first. Everything else is as today: the bar docks at the top of the
viewer, `B`, `E`, `[`, `]`, `M`, Undo, Esc and `Done`, each photo keeps its own paint, another
photo keeps painting on with its own strokes (`followPaintedPhoto`), painting closes the
preview on the photo.

The bar by target (the first is today's bar plus `Find…`):

```
 Dust & scratches   [● Paint ][ Erase ] ──o── 24 px  Undo  Clear  [ Find…         ▾ ]  ?  [ Done ]
 Remove objects     [● Paint ][ Erase ] ──o── 60 px  Undo  Clear  [ Automatic     ▾ ]  ?  [ Done ]
 Area of a step     [● Paint ][ Erase ] ──o── 120 px Undo  Clear  Invert               ?  [ Done ]
```

The bar's accessible name is the target's: `Dust & scratches`, `Remove objects`,
`Noise: area`. At 1024 px the bar may wrap; `?` and `Done` stay at the right end of the first
row (the rule of the preview bar).

### Remove objects

A row of the Fix list for photos, before Dust & scratches (registry order), behind
`More fixes (n)` until ticked:

```
 ☑ Remove objects                                   [ Paint… ]
 ☑ Remove objects                                   [ 2 areas ]
```

| Where | String |
| --- | --- |
| Row | `Remove objects`; `title` `Takes out what you paint over, such as a person, a sign or a cable, and fills the place from its surroundings.` |
| Value | `Paint…` · `1 area` · `3 areas` (from `remove_marks`) |
| Value `title` | `Paint over what should go` · `3 areas on this photo. Click to change them.`, with the queue sentence of `marksTitle` for several photos |
| Fill list (bar), `aria-label` and `title` `How the place is filled` | `Automatic` · `Classic` · `MI-GAN` · `Generative` |
| Fill option titles | `Thin objects from the photo itself, thicker ones with a model` · `From the photo itself, at full resolution. Best for cables and small things on even ground.` · `A small model continues the surroundings into the gap.` · `A large model redraws the place. Slow; the result can differ each time.` |
| Fill option disabled | MI-GAN without `image_remove_objects_model` or its catalog model: `Not available in this engine.` · Generative without `image_remove_objects_generative`: the same; without an installed fill model: `Needs a fill model from the library.` |
| Bar `?` (label `Remove objects`) | `Paint over everything that should go, a little beyond its edge and including its shadow. When you start, LocalSR fills each painted place from what is around it, before the other fixes and the upscale. Automatic fills thin things such as cables from the photo itself and thicker ones with a model. A large object in front of a detailed background can come out blurred or invented: look at the result. Zoom in with the wheel; hold Space and drag to move the picture. B paints, E erases, [ and ] change the brush, and holding M hides the paint. Each photo keeps its own paint, and a photo without paint is left as it is.` plus ` The first start downloads <size>.` while MI-GAN is missing |

Rules: the row is offered when the engine lists `image_remove_objects`, or the step is stored.
A tick writes `{ step: 'remove', params: { remove_method: 'auto' } }` and opens painting on an
open photo without paint, as Dust & scratches does (`toggleRow`, `FixList.svelte:297`). The
Fill list writes `remove_method`; `remove_seed` and `remove_variations` are never written.
The value button is disabled like Dust & scratches' (`paintTitle`). The plan lists the step
only for a photo with paint: `masked_steps` (`lib/jobPlanClient.ts:139`) gets `remove` when
`remove_marks > 0`, as it gets `repair`. The step is not in the preview on the photo (H6):
no chip, no note. The default brush is the paint limits' middle, as today.

### Find marks

The `Find…` control is a `Popover` whose trigger sits in the bar.

```
 before a search     [ Find…        ▾ ]
 after               [ 312 found    ▾ ]
 many                [ 312 found    ▾ ]   in --warning-text, with a hidden ", many"

 ┌ Find marks                        ? ┐      ┌ Find marks                        ? ┐
 │ [ Careful ][● Normal ][ Thorough ]  │      │ [ Careful ][● Normal ][ Thorough ]  │
 │ [ Find marks ]                      │      │ ◐ Looking for marks…      [ Stop ]  │
 └─────────────────────────────────────┘      └─────────────────────────────────────┘

 ┌ Find marks                        ? ┐
 │ [ Careful ][● Normal ][ Thorough ]  │
 │ [ Find again ]                      │
 │ 312 found · 3 painted by you        │
 │ Many marks. Check them first.       │      (.inline-warning; only when the answer says many)
 │ Remove found marks                  │
 └─────────────────────────────────────┘
```

| Where | String |
| --- | --- |
| Trigger | `Find…` · `312 found` · `1 found`; `title` `Looks for dust and scratches by itself` |
| Popover head | `Find marks` |
| Stops, `aria-label` `Sensitivity` | `Careful` 0.15 · `Normal` 0.35 · `Thorough` 0.6; titles `Only clear marks` · `The usual setting` · `Fainter marks too; check fine detail` |
| Button | `Find marks`; after a search `Find again` |
| Busy | `Looking for marks…` and `Stop` |
| Count | `312 found · 3 painted by you` · `312 found` · `None found` |
| Many | `Many marks. Check them first.` |
| Link | `Remove found marks` |
| Refused or failed | the host's text as it is, in `.inline-warning` (for example `Marks can be changed when the queue is done.`) |
| `?` (label `Find marks`) | `LocalSR looks for specks, hairs and scratches and marks them in their own colour. Nothing is filled until you start: paint adds marks, Erase takes marks off, also found ones. Careful finds only clear marks. Thorough finds fainter ones too and can mark fine detail such as eyelashes, eye highlights, thin branches or stars. On fine texture such as foliage, fabric or rough water it finds few, and marks wider than about 20 px are left to your brush. Searching again replaces what was found and keeps your paint. Many marks for the size of the photo usually means that stars, sand, glints or small text were taken for dust: look at them before you start.` |

Rules:

- Offered when the engine lists `dust_find`; otherwise the bar is today's.
- The sensitivity is window state for the session, `Normal` at launch. Choosing a stop does
  not search; the button does.
- A search calls `find_marks(media_id, sensitivity)`. While it runs the stops and the button
  are replaced by the busy line, the bar's `Done` and the brush stay usable, and painting is
  not sent to the host until the answer is in (the strokes made meanwhile are saved after it).
  `Stop` calls `cancel_find_marks`; the search then answers as failed with `Stopped.`, which
  shows nothing and returns to the state before. Esc with the popover open closes the popover;
  the search goes on and the trigger shows `Looking…` until it answers.
- Another photo selected while a search runs: the answer belongs to its own photo
  (`repair_found` of that item); the popover shows the selected photo's numbers.
- `found` is `repair_found`; `painted by you` is the number of paint strokes in the window's
  history (not `repair_marks - repair_found`, which counts erased places wrongly); it is left
  out at 0.
- `many` is kept per photo for the session from the last answer; a photo whose marks were
  found in an earlier session shows the count without the warning.
- `Remove found marks` calls `clear_found_marks`; the paint stays. `Clear` in the bar keeps
  its meaning (the paint), with the `title` `Take your paint off this photo`.
- The Dust & scratches row needs no change: `repair_marks` already counts found marks, so the
  value reads `312 marks` and the step is in the plan.

The overlay. Found marks are drawn in `--warning` at the opacity of the paint tint, the paint
in today's tint, in the same `<svg>` (`MaskPaint.svelte`): a second tinted rectangle whose
mask is the picture from `get_found_mask` (a data URL, fetched when `repair_rev` changes and a
photo has `repair_found > 0`) with every erase stroke drawn over it in black. An erased found
mark so disappears at once. `M` hides both. The two tints must differ by more than hue: the
found layer also gets a 1 px outline in `--warning-text` at zooms of 100 % and above (an SVG
`feMorphology` on the mask, or a second stroke; the builder picks what stays fast at 5000
marks), and `themes.e2e.ts` checks both tints against the photo in the colour-blind themes.

Next mark (W2.20, can be dropped): with the popover closed and marks found, `N` centres the
view on the next found mark at 100 % (from `get_found_marks`, top to bottom) and `Shift+N` on
the one before; the trigger's `title` gains `· N shows the next one`.

### The area of a step (needs H1)

In the popover of a ticked row whose step takes a mask (`supports_mask` and neither
`requires_mask` nor `mask_edits_detection` in `steps.json`), above the foot links:

```
 Area     Whole photo                          Paint…
 Area     Painted                     Change · Whole photo
```

and the row's value carries a mark before its text (the place and size of `.pick-mark`, drawn
as a ring, not a filled dot) with the hidden text `, on a painted area`.

| Where | String |
| --- | --- |
| Line | `Area`, value `Whole photo` · `Painted`; links `Paint…` · `Change` · `Whole photo` |
| Link titles | `Paint where this step should work` · `Change the painted area` · `Remove the area: the step works on the whole photo again` |
| Bar | `Invert`, `title` `Swap painted and unpainted` |
| Bar `?` (label `<Row>: area`) | `Paint where <Row> should work. Everywhere else the photo stays as it was before this step, and the edge of the paint is soft. Each photo keeps its own area; a photo without paint gets the step everywhere. B paints, E erases, [ and ] change the brush, and holding M hides the paint.` |
| No photo open | the `Paint…` link is disabled, `title` `Open a photo first.` |

Rules: photos only (a video stage refuses a mask). The line is absent without the host
feature `step_areas`, so the task can merge before H1 and shows nothing until then. `Paint…`
closes the popover and starts painting with the target `{ kind: 'area', step, label }`;
`Whole photo` writes an empty stroke list. `Invert` replaces the strokes by one paint stroke
covering the photo followed by the old strokes with paint and erase swapped (so Undo takes it
back as one step). `Painted` is `step_areas[step] > 0` for the open photo. The preview on the
photo shows the step inside its area only, because the host names the mask on the preview
request as it does for Dust & scratches; nothing in the window draws it.

## 4. Preview of a section of a video (needs H2)

### Layout

The viewer head gets the button the photo has, under another name. Pressed, a bar docks at the
top of the viewer (the look and place of the preview bar, `PatchBar.svelte`) and the transport
shows the range.

```
┌ Holiday 1998.avi  720 × 576 · 25 fps                          [ Preview section ] ┐
│      ┌────────────────────────────────────────────────────────────────────┐       │
│      │ Section 0:12.4 – 0:17.4 · 5.0 s      [ Preview · about 40 s ]   ?  ✕ │       │
│      └────────────────────────────────────────────────────────────────────┘       │
│                                 the video                                         │
│  ▶ |◀ ▶|  0:14.1 ├──────────[▓▓▓▓▓▓▓]──────────────────────────┤ 2:31   1×  [ ] │
└───────────────────────────────────────────────────────────────────────────────────┘
```

`[▓▓▓]` is the range on the timeline: the track between in and out in `--accent`, with a
handle at each end. `[ ]` are two small buttons at the transport's right end, shown only while
the bar is on.

Bar states, between `Section …` and `?`:

```
 ready               [ Preview · about 40 s ]
 running             ◐ Frame 34 of 125 · 20 s left     [ Stop ]
 done                Showing [ Original ][● Split ][ Result ]
 done, settings changed   Showing [ Original ][● Split ][ Result ]   Out of date [ Preview again ]
 failed              Preview failed.  Try again
 nothing to run      the panel's own line (nothingToRunReason)
```

### Copy

| Where | String |
| --- | --- |
| Head button | `Preview section`; `aria-pressed` |
| Head button `title` | off: `Runs the plan on a few seconds of this video (P)` · on: `Close the preview (P or Esc)` · a job runs or waits: `Available when the job finishes.` · nothing to run: `Tick a fix or choose a larger size first.` |
| Bar, accessible name | `Preview section` (`role="group"`) |
| Range | `Section 0:12.4 – 0:17.4 · 5.0 s` (`formatMediaTime` with tenths) |
| Run | `Preview`, with ` · about 40 s` when a time is known; later `Preview again` |
| Running | `Frame 34 of 125`, ` · 20 s left` when known; button `Stop` |
| Chips | `Original` · `Split` · `Result`; group label `Showing` |
| Stale | `Out of date` |
| Failed | `Preview failed.` and the link `Try again`; the message as `title` |
| Transport buttons | `[` `title` `Start the section here (I)`, `aria-label` `Set section start`; `]` `title` `End the section here (O)`, `aria-label` `Set section end` |
| Handles | `role="slider"`, `aria-label` `Section start` / `Section end`, `aria-valuetext` the time |
| Close | `✕`, `aria-label` `Close preview`, `title` `Close (Esc)` |
| `?` (label `Preview section`) | `Runs everything the panel is set to on a short part of the video, so you can judge it before the whole job. Move to a frame and press I for the start and O for the end, or drag the ends of the marked part of the timeline. The result plays beside the original and loops. Out of date means it was made with earlier settings. Start always processes the whole video. The preview closes when you start the job, open another file or press Esc.` |

### Behaviour

- **Offered** for a video in Upscale or Restore with any video model, when the host accepts a
  range (H2) and no job runs or waits. Not for a photo (it has `Preview on photo`), not in
  Edit.
- **Opening** (`Preview section`, `P`): remembers the player's time and rate, pauses, and sets
  the range to 5 seconds from the current frame (pulled back so it ends inside the video; the
  whole video if it is shorter than 5 seconds). The range is kept per file for the session.
- **The range**: at least 1 second (or the whole video), at most 60 seconds, on frame
  boundaries (`fps` known) or hundredths of a second. `I` and `O` set an end at the current
  frame; an end set past the other moves the other to keep 1 second. Dragging a handle scrubs
  the picture to that frame. With focus on a handle the arrow keys move it by one frame, with
  Shift by one second. `Shift+I` and `Shift+O` jump to the ends. The keys act only while the
  bar is on and no text field has focus.
- **Preview** starts one job for this video with `video_range` (H2):
  `start_frame = round(in × fps)`, `end_frame = round(out × fps)`. The settings lock as for any
  job; the bar shows the job's own progress events. `Stop` cancels it (`cancel_jobs_for_media`).
- **Done**: the viewer plays the section result against the same part of the original with the
  existing comparison player, looping, starting on `Split`. The head's own view switch stays
  hidden while the bar is on (the rule of the preview on the photo).
- **Out of date**: any change of the plan or of the range after the run. The old result stays
  on show until `Preview again` finishes.
- **Closing by the user** (`✕`, Esc, `P`, the head button): the player returns to the time and
  rate it had; the range stays remembered. **Closing by itself**: Start or a queued job,
  another file, the task becomes Edit.
- **Start** ignores the range (D7). Its `title` says nothing new.
- **The estimate**: the time of the whole job from `estimate_start`, times the section's share
  of the frames; absent when no estimate exists.
- A model that needs more frames than the section holds fails in the engine; the failed state
  shows its sentence.

## What this spec leaves alone

- **The Edit task** and its model. The Qwen Image Edit "Small" size (feature 11) is a second
  line under `Sizes of this model` in the library (`ModelSizes.svelte`, `lib/families.ts`) and
  a candidate of `recommendAnyEditModel` (`lib/editing.ts:277`). No task here touches
  `ModelSizes.svelte`, `ModelLibrary.svelte`'s size rows, `lib/editing.ts`, `lib/families.ts`
  or the Edit half of `EnhancePanel.svelte`. The word `Small` is already the name of a size
  (Reflections), so it adds no new vocabulary.
- Quality, picks and recipes: none of the new steps is a preset slot or saved in a recipe
  (`in_recipe_stages` is false for all of them).
- The Fix rows that exist, the Low light and Reflections popovers with their notes, the Plan
  sheet, the preview on the photo.
- Settings. No new setting.

## Build split

Each task is one commit that leaves every test green, under an hour of building. Tasks within
a slice are in order; the slices are independent of each other except where a task says so.
"Baselines" are the Playwright screenshots under `e2e/__screenshots__` (four projects each).
New features are switched on in the fake host's default engine (`e2e/fake-host.ts`, the
scenario `features`) in the task that first needs them; that is when existing baselines change.

### Slice A: the Finish list and Temporal denoise

**W2.1 Finish rows as a pure module.** 35 min.
- Files: `src/lib/finishRows.ts` (new), `src/lib/finishRows.test.ts` (new), `src/lib/plan.ts`
  (the `kind` union, `:150`).
- Does: `FINISH_STEPS` (`faces`, `text`, `dehalo`, `sharpen`, `grain`); `finishRows(media,
  features, stored, modelled)` in `fixRowOrder`; `SHARPEN_STOPS`; `finishDefault(step, model?)`
  (the entry a tick stores); `finishValue(row, entry)` (`Medium`, `55%`, `25%`); `finishBlock(row,
  { preservingHdr, enlarges, hdrSource })` (the disabled reason or `''`); `splitFinishRows`
  (ticked rows always shown).
- vitest: `rows come in registry order and only for listed features`; `a stored step keeps its
  row without the feature`; `the default entry of each step`; `Natural sharpen at 0.5 reads
  Medium and at 0.6 reads 60%`; `Text is blocked without an enlargement and the others are
  not`; `HDR preservation blocks Dehalo, Natural sharpen and Film grain on a video only`.
- Baselines: none. Manual check: none.

**W2.2 The Finish list with Dehalo and Natural sharpen.** 55 min.
- Files: `src/FinishList.svelte` (new), `src/FinishList.test.ts` (new),
  `src/EnhancePanel.svelte` (after the Backgr. row, `:1160-1193`), `src/lib/enhancePanel.ts`
  (nothing new if `updateSettings` and `seeFixOnPhoto` are passed on), `src/App.test.ts`,
  `e2e/enhance-panel.e2e.ts`, `e2e/fake-host.ts`.
- Does: the head row with its tip and `More (n)` / `Fewer`; rows with the strength switch;
  the disabled states; `See it on this photo`.
- vitest: `with nothing ticked the list is one row that reads More (2)`; `ticking Dehalo stores
  strength 1 and shows Full`; `Natural sharpen starts on Medium`; `a ticked row stays when the
  list is closed`; `the rows are disabled with their reason while HDR is preserved`; `the list
  is absent in Edit and with a temporal video model`; `arrow keys move between the stops`.
- Playwright: `Finish is the last row of the Result block for a photo and a video`; `the plan
  line names Natural sharpen after the upscale`; `the popover is inside the window at
  interface_scale 1 and 1.25`.
- Baselines: every baseline that shows the Result block (`panel-photo`, `panel-video`,
  `panel-fixes`, `panel-background`, `panel-kandinsky`, the theme and `forced-colors` ones,
  and the dimmed panel behind dialogs) gains one row; new `panel-finish` (opened, two ticked).
- Manual check: both sizes, `interface_scale` 1.25: the head row fits on one line.

**W2.3 Film grain.** 50 min.
- Files: `src/AmountSlider.svelte` (new: label, value text, range input, drag and release
  callbacks, the `keepPopoverThroughDrag` guard copied from `FixList.svelte:182`),
  `src/FinishList.svelte`, tests, `e2e/enhance-panel.e2e.ts`.
- vitest: `ticking stores strength 25, size 1 and no colour`; `the value follows the drag and
  is saved on release`; `Colour writes colour: true`; `Size reads 2.5 px`; `a drag calls
  previewStepParams and its end clears it`.
- Playwright: `Film grain shows its chip in the preview on the photo`.
- Baselines: new `panel-finish-grain`. Manual check: drag Amount with the preview open.

**W2.4 Temporal denoise.** 45 min.
- Files: `src/lib/fixRows.ts` (`STEP_ROWS`, `copyForRow`, a second `amount` with its own
  `param`), `src/lib/fixRows.test.ts`, `src/FixList.svelte` (the row with `AmountSlider`,
  `isRowDisabled`, `rowTitle`, `storedSteps`, `fixTipFor`), `src/FixList.test.ts`,
  `src/lib/previewPatch.ts` (`VIDEO_ONLY_KINDS` gets `temporal_denoise`, or the struck chip),
  `e2e/video-restore.e2e.ts`.
- Does: the row for a video; Low light's own code is not refactored (its `RowAmount` type
  widens from the literal `min: 10` to numbers).
- vitest: `the row is offered for a video with the feature and never for a photo`; `ticking
  stores strength 75`; `it is disabled and reads unticked while HDR is preserved`; `the Fix tip
  names it for a video`; `the preview's chips leave it out` (or `strike it through`, whichever
  the existing chip code does for a step that cannot be shown).
- Baselines: `panel-video` only if the row is not behind `More fixes`. New `panel-temporal`.
- Manual check: a real noisy clip in the test app, 75 against 25.

**W2.5 Text.** 30 min.
- Files: `src/FinishList.svelte`, tests, `e2e/enhance-panel.e2e.ts`.
- vitest: `Text is a tick without a value`; `it is disabled at Same size with its reason and
  can still be unticked`; `it is absent for a video`; `it carries Labs`.
- Playwright: `the plan line names Text right after the upscale`.
- Baselines: `panel-finish`. Manual check: a photo of a sign at 4×, with and without the tick.

**End of slice A.** Every finishing step and Temporal denoise can be switched on, set and
previewed.

### Slice B: size, formats, video delivery

**W2.6 Size helpers.** 30 min.
- Files: `src/lib/targetSize.ts` (`formatMaxEdge`, `targetProblem(setting, format)`,
  `resultEdge(settings, width, height)` for a factor, `parseTargetField`),
  `src/lib/targetSize.test.ts`.
- vitest: `WebP 16383, JPEG 65500, PNG 65535`; `a long edge of 20000 is a problem for WebP and
  none for PNG`; `a print size is never a format problem without a photo`; `4× of 6000 × 4000
  is 24000`; `the field accepts 3000 and 20.5 and refuses 0, 1e9 and text`.
- Baselines: none.

**W2.7 The Custom size.** 55 min.
- Files: `src/TargetSize.svelte` (new: the popover's content), `src/TargetSize.test.ts` (new),
  `src/EnhancePanel.svelte` (the Size row, `:955-975`, and the tip), `src/App.svelte`
  (`sizeResult`, `:921`; `setSize` clears the target), `src/App.test.ts`, `e2e/size.e2e.ts`.
- vitest: `Custom is offered for a photo in Upscale and not for a video, Restore or Edit`;
  `the first press stores the long edge the head shows`; `2× afterwards clears the target and
  keeps the scale`; `Enter stores, Esc restores`; `an invalid number is not stored and says
  why`; `Print size stores width, height, unit and PPI`; `the head reads 3000 × 2000 for one
  photo and 3000 px for none`; `the status line says resize only under 5 %`.
- Playwright: `the plan line reads Upscale ×3.2 to 3000 × 2000 px`; `the popover is inside the
  window at both scales`; `five segments fit in the Size row at 1024 and interface_scale 1.25`.
- Baselines: every baseline with the Size row for a photo (the fifth segment); new
  `panel-size-custom`, `panel-size-print`.
- Manual check: the five segments at `interface_scale` 1.25. If `Custom` does not fit, the
  segment reads `px` with the same `title`, and the review decides.

**W2.8 Format limits.** 40 min.
- Files: `src/TargetSize.svelte`, `src/OutputSheet.svelte` (`:104-121`),
  `src/EnhancePanel.svelte` (the foot), tests, `e2e/refusals.e2e.ts`.
- vitest: `20000 px with WebP chosen is refused in the popover`; `WebP is disabled in the
  Format list and reads up to 16383 px`; `4× of a 6000 px photo with WebP shows the foot line`;
  `Start stays enabled`.
- Baselines: none expected; new `panel-size-limit`.

**W2.9 DNG.** 40 min.
- Files: `src/lib/outputFormats.ts` (`isRawName`, `imageFormatChoices` takes whether a RAW is
  queued), `src/lib/outputFormats.test.ts`, `src/lib/enhancePanel.ts` (`outputSummary`,
  `outputTitle` take the open photo's name), `src/OutputSheet.svelte`, `OutputSheet.test.ts`,
  `OutputHelpTips.test.ts`.
- vitest: `every extension of the host's list is a RAW name, in any case`; `DNG is enabled with
  a RAW in the queue and reads RAW photos only without one`; `a stored DNG stays chosen`; `the
  output line reads TIFF 16-bit for a JPEG and DNG for a .CR3`; `no quality slider for DNG`.
- Playwright (`e2e/edit-compare.e2e.ts` or the Compare file in use): `a refused DNG shows the
  engine's sentence in the Compare tab`.
- Baselines: none. Manual check: a real RAW to DNG, opened in a RAW editor.

**W2.10 Bit depth.** 50 min. Gated on the feature of H3; until it exists the row keys off the
engine's version constant the task adds in one place.
- Files: `src/lib/outputFormats.ts` (`bitDepthState(settings, context)` returning shown,
  value, the disabled segment and its reason; `highDepthBlocks(settings)`), its test,
  `src/OutputSheet.svelte`, `src/FixList.svelte` and `src/EnhancePanel.svelte` (the three
  disabled rows), `src/lib/enhancePanel.ts` (`outputSummary`), tests,
  `e2e/video-engines.e2e.ts`.
- vitest: one test per row of the Bit depth table; `10-bit writes video_bit_depth 10`;
  `choosing H.264 afterwards writes 8 in the same update`; `the output line adds 10-bit`.
- Baselines: `panel-output-sheet-video`.
- Manual check: a 10-bit HEVC export on the Mac, checked with `ffprobe`.

**W2.11 Sequences and ProRes 422 HQ as output.** 50 min.
- Files: `src/lib/outputFormats.ts` (`containerChoices`, `codecsForContainer`,
  `containerPatch`, `codecPatch`), its test, `src/OutputSheet.svelte` (`codecLabel`, the CRF
  row), `src/lib/enhancePanel.ts`, `src/OutputsList.svelte`, `src/PreviewPane.svelte` (the
  note), tests.
- vitest: `Image sequence lists PNG 16-bit and TIFF 16-bit and nothing else`; `choosing it
  moves the format to PNG 16-bit in one update, and leaving it to Automatic`; `ProRes 422 HQ is
  listed in MOV when the system codecs or an FFmpeg offer it`; `no CRF row for a sequence or
  ProRes`; `the output line reads Image sequence · PNG 16-bit`; `a sequence result offers Open
  folder`.
- Baselines: `panel-output-sheet-video` if the lists show. Manual check: a 2-second clip to a
  PNG sequence, the folder opened from the Outputs row.

**W2.12 SDR to HDR.** 50 min.
- Files: `src/lib/outputFormats.ts` (`colourOutputChoices`, `hdrPatch`), its test,
  `src/OutputSheet.svelte` (`:261-286`), `src/lib/enhancePanel.ts`, tests.
- vitest: `an SDR video with the feature lists SDR, HDR10 and HLG`; `HDR10 stores the step with
  format pq and strength 0.5`; `it moves H.264 to Automatic in the same update`; `SDR removes
  the step`; `HDR strength 80 stores 0.8`; `an HDR source keeps today's two options`; `Bit depth
  shows 10-bit, fixed`; `the plan line ends with SDR to HDR`.
- Baselines: `panel-output-sheet-video`; new `panel-output-hdr`.
- Manual check: an SDR clip to HDR10 on an HDR screen.

**W2.13 Scan: Film.** 35 min.
- Files: `src/lib/stepRows.ts` (`ScanChoice`, `SCAN_CHOICES`, `scanChoice`, `scanStage`,
  `scanRate`, `scanOptions`, `deinterlaceName`), `src/lib/stepRows.test.ts`,
  `src/EnhancePanel.svelte` (the tip, `:853`), `e2e/video-restore.e2e.ts`.
- vitest: `Film is listed at 29.97 fps with the feature and not at 25`; `it stores mode film`;
  `the rate after Film is 23.976`; `Find out when it starts stores mode detect`; `a stored film
  choice stays listed without the feature`; `the plan line reads Inverse telecine`.
- Baselines: `panel-scan`. Manual check: a telecined NTSC clip.

**W2.14 Image sequence as input.** 55 min. The only task of this slice with Rust in it.
- Files: `src-tauri/src/native_menu.rs` (two entries, `file.open-sequence-folder`,
  `file.open-sequence-frame`, after `:190`), its test, `src/App.svelte` (the menu switch,
  `:5646`), `src/lib/api.ts` (`importImageSequence`, `setImageSequenceFps`),
  `src/EnhancePanel.svelte` (the row in `Your video`), `src/lib/stepRows.ts`
  (`sequenceRateOptions`), tests, `e2e/fake-host.ts`.
- vitest: `the row is shown only for an image sequence`; `From the sequence sends null`; `25
  sends 25`; `a stored 18 fps is listed`; `the menu entries call the command with false and
  true`.
- cargo: the menu layout test lists both entries.
- Baselines: new `panel-sequence`. Manual check: a folder of 48 PNGs, 25 fps, through a job.

**End of slice B.** A photo can be asked for an exact size, a RAW can come back as a DNG, and
a video can leave as 10-bit, as a sequence or as HDR.

### Slice C: painting

**W2.15 Paint targets.** 50 min.
- Files: `src/lib/maskPaint.ts` (`PaintTarget`, `targetStep`, `targetName`), its test,
  `src/lib/api.ts` (`getStepStrokes`, `setStepStrokes`; the repair wrappers call them),
  `src/App.svelte` (`paintRepair` becomes `paint(target)`, `loadPaint`, `savePaint`,
  `endPainting`, `followPaintedPhoto`), `src/PreviewPane.svelte` (`:180-189`, a `paintTarget`
  prop), `src/PaintBar.svelte` (name and tip from props, a slot before `?`), tests.
- Does: no visible change.
- vitest: `painting Dust & scratches reads and writes the repair strokes as before`; `a second
  target saves the first and loads its own strokes`; `the bar's name is the target's`.
- Baselines: none. Manual check: Dust & scratches paints, undoes and keeps its marks.

**W2.16 Remove objects.** 55 min. Needs W2.15.
- Files: `src/lib/fixRows.ts` (`STEP_ROWS`, `copyForRow`, `paints`, `areasValue`,
  `MediaFacts` per target), its test, `src/FixList.svelte`, `src/RemoveFill.svelte` (new: the
  list in the bar), `src/App.svelte` (`mediaFacts` for `remove`, `masked_steps`), tests,
  `e2e/steps.e2e.ts`, `e2e/fake-host.ts`.
- vitest: `the row is offered for a photo with the feature`; `ticking stores remove_method auto
  and opens painting`; `the value reads Paint…, 1 area, 3 areas`; `the Fill list writes the
  method`; `Generative is disabled without a fill model, with its reason`; `the plan has the
  step only for a photo with paint`; `Dust & scratches' marks are untouched by its strokes`.
- Playwright: `painting an object and pressing Done shows 1 area and Remove objects in the plan
  line`.
- Baselines: new `panel-remove`, `paint-remove`. Manual check: remove a person and a cable.

**W2.17 Found marks as a pure module.** 35 min.
- Files: `src/lib/foundMarks.ts` (new), `src/lib/foundMarks.test.ts` (new), `src/lib/api.ts`
  (`findMarks`, `cancelFindMarks`, `clearFoundMarks`, `getFoundMarks`, `getFoundMask`),
  `src/lib/types.ts` (`FoundSummary`).
- Does: `SENSITIVITY_STOPS`; a reducer over `idle | searching | failed` per photo with
  `start`, `answer`, `fail`, `stopped`; `triggerText`, `countText(found, painted)`;
  `nextMark(marks, from, direction)`.
- vitest: `the stops are 0.15, 0.35 and 0.6 and Normal is the default`; `Stopped. returns to
  idle without an error`; `another failure keeps its message`; `312 found · 3 painted by you`,
  `1 found`, `None found`; `many is kept per photo`; `an answer for another photo does not
  change the selected one`.
- Baselines: none.

**W2.18 Find marks in the bar.** 55 min. Needs W2.15, W2.17.
- Files: `src/FindMarks.svelte` (new), `src/FindMarks.test.ts` (new), `src/PaintBar.svelte`,
  `src/App.svelte`, `e2e/fake-host.ts`, `e2e/steps.e2e.ts`.
- vitest: `Find… is absent without dust_find`; `Find marks calls the command with 0.35`;
  `Thorough then Find again sends 0.6`; `the busy line replaces the button and Stop cancels`;
  `the trigger reads 312 found`; `many shows the warning line and the hidden text`; `Remove
  found marks calls clear and keeps the paint`; `a refusal shows the host's text`; `strokes
  made during a search are saved after the answer`.
- Playwright: `after a search the Dust & scratches row reads 312 marks`; `the popover is inside
  the window at 1024`; `the bar wraps with ? and Done on the first row at 1024`.
- Baselines: `panel-dust` is unchanged; new `paint-find`, `paint-find-many`.
- Manual check: a dusty scan and a night sky in the test app.

**W2.19 The found overlay.** 45 min. Needs W2.18.
- Files: `src/MaskPaint.svelte`, `src/PreviewPane.svelte` (the found mask as a prop),
  `src/App.svelte` (fetch on `repair_rev`), `src/styles.css` (one rule for the found tint),
  tests, `e2e/themes.e2e.ts`.
- vitest: `the found layer is drawn only with a found mask`; `an erase stroke is in the found
  layer's mask`; `M hides both layers`; `a new repair_rev fetches the mask again and an
  unchanged one does not`.
- Playwright: `found marks and paint differ in the dark, light and colour-blind themes`
  (two sampled pixels, a contrast of at least 3 between them).
- Baselines: `paint-find`. Manual check: erase a found mark; it goes at once.

**W2.20 Next mark** (can be dropped). 40 min. Needs W2.19.
- Files: `src/PreviewPane.svelte` (the key, the view), `src/App.svelte`, tests,
  `e2e/keyboard.e2e.ts`.
- vitest: `N centres on the first mark at 100 %, then the next`; `Shift+N goes back`; `N does
  nothing in a text field, with the popover open, or without marks`.
- Baselines: none.

**W2.21 The area of a step.** 55 min. Needs W2.15; shows nothing until H1.
- Files: `src/lib/maskPaint.ts` (`inverted(strokes, media)`, `takesArea(step)`), its test,
  `src/StepArea.svelte` (new: the line in a popover), `src/FixList.svelte`,
  `src/FinishList.svelte`, `src/PaintBar.svelte` (`Invert`), `src/lib/types.ts`
  (`step_areas`), tests, `e2e/fake-host.ts` (a scenario with the host feature).
- vitest: `the line is absent without step_areas and for a step that takes no mask`; `it is
  absent for a video`; `Paint… starts painting with the row's name`; `Whole photo writes an
  empty list`; `Invert is one undo step and inverting twice paints the same pixels`; `the row
  carries the mark and its hidden text`.
- Playwright: `painting an area for Noise shows Painted in its popover`.
- Baselines: new `panel-area`, `paint-area`.
- Manual check, after H1: Noise on a sky only; the edge is soft; the preview shows it.

**End of slice C.** Objects can be removed, dust is found and corrected, and (with H1) a step
can be limited to a part of a photo.

### Slice D: the section of a video

**W2.22 Section as a pure module.** 30 min.
- Files: `src/lib/videoSection.ts` (new), `src/lib/videoSection.test.ts` (new).
- Does: `openingRange(time, duration)`; `setIn`, `setOut`, `moveHandle` with the 1 s and 60 s
  limits and frame snapping; `frameRange(range, fps)`; `sectionLabel`; `sectionEstimate(whole,
  range, duration)`.
- vitest: `five seconds from the playhead, pulled back at the end`; `a 3-second video is one
  range`; `O before I moves I`; `the range never exceeds 60 s`; `frames are whole and the end
  is exclusive`; `Section 0:12.4 – 0:17.4 · 5.0 s`; `the estimate is the whole job's share`.
- Baselines: none.

**W2.23 The range on the transport.** 55 min. Needs W2.22.
- Files: `src/VideoTransport.svelte` (optional `section` prop, the two handles and buttons),
  `src/VideoComparison.svelte` (passes it on, loops inside it), `src/PreviewPane.svelte` (the
  head button, the keys beside `P`, `:1571`), `src/styles.css`, tests,
  `e2e/video-run-browse.e2e.ts`, `e2e/keyboard.e2e.ts`.
- Does: the button, the range and its keys, with a bar that holds only the range, `?` and `✕`
  (no run yet). Shippable: it marks a range and loops the original.
- vitest: `the head button is absent for a photo and in Edit`; `I and O set the ends at the
  current frame`; `a handle is a slider that the arrow keys move by a frame`; `Esc closes and
  the player is back at its time`; `the keys do nothing while the bar is off`.
- Playwright: `the range is drawn on the timeline and loops`; `the bar does not cover the
  transport at 1024`.
- Baselines: new `section-range`.

**W2.24 Run, stop, result.** 55 min. Needs W2.23 and H2.
- Files: `src/SectionBar.svelte` (new), `src/SectionBar.test.ts` (new), `src/App.svelte`
  (`startSection`, the job's events, closing rules), `src/lib/startInput.ts` (`video_range`),
  `src/lib/types.ts`, `e2e/fake-host.ts`, `e2e/video-run-browse.e2e.ts`.
- vitest: one test per bar state; `Preview sends the frame range of the bar`; `Start sends
  none`; `a plan change after the run shows Out of date and keeps the result`; `Stop cancels
  this video's job`; `Start closes the preview`.
- Playwright: `a section runs and the result plays in Split`; `closing returns the player to
  its time`.
- Baselines: new `section-ready`, `section-done`.
- Manual check in the test app with a real clip, which the browser tests cannot stand in for.

### Slice E: faces (after H4)

**W2.25 The Faces row.** 50 min. Needs W2.1, W2.3.
- Files: `src/lib/finishRows.ts` (`faceModel`, the fit as `lowLightFit` does it), its test,
  `src/FinishList.svelte`, tests (with `lib/faceTestModel.ts` as the placeholder model),
  `e2e/enhance-panel.e2e.ts`.
- vitest: `the row needs the feature and a face_recovery model`; `ticking stores strength 0.7
  and the model`; `the value adds the download while the model is missing`; `it is disabled for
  an HDR video with Not for HDR video.`; `the popover names the model`.
- Baselines: `panel-finish`; new `panel-finish-faces`.
- Manual check: when the trained model exists, a group photo at 70 % and 100 %.

**W2.26 The legacy face step leaves the window.** 40 min. Needs the host clean-up of H4.
- Files: every use of `enable_face_model`, `face_fidelity` and `face_restore` in `src/`
  (`App.svelte`, `EnhancePanel.svelte:320`, `ModelLibrary.svelte:1770`, `lib/types.ts`,
  `lib/plan.ts`, `lib/planLine.ts`, `lib/jobSteps.ts`, `lib/recipes.ts`, `lib/recipeList.ts`,
  `lib/workflows.ts`, `lib/startInput.ts`, `lib/modelTrials.ts`, `lib/demo.ts`), their tests.
- vitest: the existing suites, with the legacy cases removed; `a recipe saved with the old face
  step still loads and runs without it`.
- Baselines: none expected.

## Estimates

| Slice | Tasks | Time |
| --- | --- | --- |
| A Finish and Temporal denoise | W2.1 to W2.5 | 3 h 35 |
| B Size, formats, delivery | W2.6 to W2.14 | 6 h 45 |
| C Painting | W2.15 to W2.21 | 5 h 35 |
| D Section of a video | W2.22 to W2.24 | 2 h 20 |
| E Faces | W2.25, W2.26 | 1 h 30 |
| | 26 tasks | about 19 h 45 |

Waiting on other work: W2.24 needs H2; W2.25 and W2.26 need H4; W2.10, W2.11 and W2.14 want
the feature names of H3; W2.21 can be built now and shows nothing before H1. The 20 tasks
that wait for nothing are about 15 hours.

## Screenshots for the review

One per project (1440 and 1024, Chromium and WebKit) unless noted; the task's own diff shows
the changed baselines.

1. `panel-finish`: the list opened, Dehalo and Natural sharpen ticked (W2.2).
2. `panel-finish-grain`: the Film grain popover (W2.3).
3. `panel-temporal`: a video's Fix list with Temporal denoise ticked and its popover (W2.4).
4. `panel-size-custom` and `panel-size-print`: the two popovers (W2.7).
5. `panel-size-limit`: WebP refused, the foot line (W2.8).
6. `panel-output-sheet-video`: with Bit depth; `panel-output-hdr`: HDR10 chosen (W2.10, W2.12).
7. `panel-scan`: the list open with Film (W2.13).
8. `panel-sequence`: the Source rate row (W2.14).
9. `panel-remove` and `paint-remove`: the row, and the bar with the Fill list open (W2.16).
10. `paint-find`: after a search, the popover open; `paint-find-many` (W2.18, W2.19).
11. `panel-area` and `paint-area` (W2.21).
12. `section-range`, `section-ready`, `section-done` (W2.23, W2.24).
13. `panel-finish-faces` (W2.25).
14. By hand, not a baseline: the Size row and the Finish head at `interface_scale` 1.25 in the
    light and the high-contrast theme; the paint bar of Dust & scratches at 1024.

## Later

- The Text mask: show the found lines and add or take out text (H5).
- Faces: a toggle per face; `Restored 3 of 4 faces` on the Outputs row.
- Remove objects: three variations to choose from, a seed, the step in the preview (H6).
- Find marks on every photo of the queue at once; a click on a found mark to take it out.
- `scan_check` behind a `Check this video` action that names what it found.
- A bit depth choice for photos (`output_bit_depth` 8 or 16 has no control today, outside DNG).
- Playing a sequence result in the comparison player.
- A range that limits the export itself.
- AV1 film-grain synthesis instead of baked grain.

## What may not work as drawn

- **Five segments in the Size row.** The panel is 340 px wide. If `Custom` does not fit at
  125 %, the fallback in W2.7 applies; a sixth control would need a second line.
- **The Finish tip is long.** It covers five steps in one text, as the Fix tip does for nine.
  If that reads badly, each popover gets its own `?` beside its head and the list's tip
  shrinks to its first sentence.
- **Two noise rows for a video.** `Noise` and `Temporal denoise` are both honest names, and
  users may tick the wrong one. If that shows in testing, the rows become `Noise · each frame`
  and `Noise · over time`.
- **The found overlay at 5000 marks** on a 100 MP scan: a photo-sized mask picture in an SVG
  mask may be slow to zoom. If so the overlay is drawn from the mark boxes of
  `get_found_marks` (rectangles) below 100 % zoom and from the picture above it.
- **Strokes during a search.** The spec queues them in the window. If the host's revision
  (`rev`) then disagrees with the window's, the window reloads the strokes after the answer
  and replays the queued ones.
- **10-bit locks.** The lists of what 10-bit refuses are taken from the docs; the engine's
  guard decides. A row the window leaves enabled and the host refuses shows the host's
  sentence at Start, which is correct but late.
- **`Find out when it starts`** stores a choice whose result is known only from the job's
  note. If that is too blind, `scan_check` moves from Later into this round.
- **A section of a temporal model** may need more frames than 1 second holds; the minimum then
  has to come from the model (`temporal_window`), not from this spec.
- **Area masks on Faces and Low light** depend on what H1 allows; the window shows the line
  for whatever the registry marks.

## Open questions

Only the owner can decide these. Each has the answer this spec is built on.

1. **A Finish list, or everything in Fix?** Built as: Finish, in the Result block, one line
   when unused (D1). The alternative is five more rows behind `More fixes (n)` and a Fix tip
   that no longer says "before the picture is enlarged".
2. **Which new rows carry `Labs`?** Built as: Faces and Text (new models or detectors, results
   to be checked) and the two HDR choices. Not Remove objects, Temporal denoise, Dehalo,
   Natural sharpen, Film grain. Remove objects is the doubtful one: its Generative fill
   invents content.
3. **Masks for any step in 0.7.0 at all?** It is not window work alone (H1: engine flags, a new
   host table, a soft mask). Recommended: yes, but only for the fixes with a strength (Noise,
   Blur, JPEG), Low light, Dehalo, Natural sharpen and Film grain; not Colour, Reflections or
   the upscale. If time is short it is the first thing to move to 0.7.1, and W2.21 stays
   merged and invisible.
4. **Where does a section preview go?** Recommended: into LocalSR's cache, never into the
   output folder, shown only in the viewer while the preview is open and deleted with the
   cache. The alternative is an ordinary result named `…_section` in the output folder, which
   is less host work (results already understand a frame range) and leaves files behind.
5. **The detectors' first download** (4.7 MB for Text, 3.8 MB for Faces) is fetched by the
   engine at the first job and is not in the foot's download total until the host lists it
   (H4). Recommended: ship the rows now with the sentence in the Finish tip, and add the size
   to the total when the host does; do not hold the rows back for it.
