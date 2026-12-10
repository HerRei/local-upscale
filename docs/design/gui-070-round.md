# GUI round for 0.7.0: preview on the photo, Quality first, model picker

Final, 2026-11-30. Revised after two independent reviews of the draft (section "Council").

Build spec for LocalSR 0.7.0. It follows `previews-and-recipes.md` (section 3, the preview
patch), `enhance-panel.md`, `size-decides.md` and `library-examples-and-ratings.md`, and changes
what Hermes said on 2026-11-30 after a first look at the 0.7.0 test app:

- "the preview with the lupe the Ui sucks and its hard to use and has so many bugs around
  getting it away and such"
- "the quality preset should probably be on top and just preselct a model for all these tasks
  to give a rough guidance on if speed or quality is prefered"
- "the model per task swithch should be a bit clearer and also be able to help you select it a
  bit"
- "orient urself with solutions that worked for similar things and products either for topaz
  or other image editing software things. i would like to keep a design language for localSR"

Line numbers refer to `1e1ace04` on `rc/0.7.0`. Every reference also names its function,
selector or text. Paths are relative to `desktop/` unless they start with `docs/`, `src/localsr/`
or `tests/`. Slices 1 and 2 change only the window (`desktop/src`, `desktop/e2e`). The settings
file format, the host and the engine stay as they are; one optional task of slice 3 rewords
three note strings in the engine.

The build is cut into three slices, and it can stop after either of the first two:

1. **Slice 1, the preview on the photo:** one lifecycle, a fixed close control, the view put
   back on closing, click to place, honest states.
2. **Slice 2, Quality first:** Quick / Best directly under Task, every ticked row names its
   model, and a short model list under each row.
3. **Slice 3, optional:** a correct two-model comparison and its second entry point, the
   preview for videos, three engine notes, the library's picture labels.

## Decisions

Taken with the council's findings. Hermes can still change any of them.

| # | Question | Decision |
| --- | --- | --- |
| D1 | When does the preview go away by itself? | When a job starts or is queued, when another file is selected, when painting starts, when the user chooses a result view or the Compare tab. It is never restored at launch. The head button is pressed exactly while the preview's bar is on screen. |
| D2 | Where are its controls? | In a bar docked at the top of the viewer, where the paint bar of Dust & scratches sits, with the close control at its right end in every state. The square is only a frame. |
| D3 | How is it moved? | A click anywhere on the photo puts the square there, also inside the square. A drag always pans. `Show square` in the bar brings it into view and owns the arrow keys. No press-and-hold on the square. |
| D4 | The Settings row | Two values, `Automatic` and `When I click`. A stored `off` becomes `manual` (nothing runs by itself), a stored `live` becomes `auto`. |
| D5 | Where is Quality? | The second row of the panel, directly under Task, in Upscale & restore and in Edit. |
| D6 | What does a ticked fix row show? | Its model's name, and the strength after it only when it is not Full. No download size on the row. |
| D7 | A model chosen in a row's list | Changes this job's plan, for this session. Nothing is saved. Quick or Best stays pressed, the row gets a mark, the Quality row says `1 changed by you` with `Reset`. Pressing Quick or Best applies that preset's own models again. Saved defaults stay behind the library's explicit buttons, unchanged. |
| D8 | Where is the model chosen? | In a short list under the row: at most four models, the name first, what it is good at below it. The library is one click away (`All 11 models…`). |
| D9 | Times on Quick and Best | Not in 0.7.0 (see Later). |
| D10 | Opening zoom | The preview opens at a zoom at which the whole square is in view, never above 1:1. Zooming to the result's pixels is a button. |

## Decide on Friday

These are Hermes's. None of them is in the build split.

| Item | My pick | The alternative |
| --- | --- | --- |
| **4a. First edit model on a 36 GB or 48 GB Mac.** Today it depends on Quality: with Quick a 36 GB Mac starts on FLUX.2 klein Q8_0 and with Best on Qwen Q3_K_S; a 48 GB Mac on Qwen Q3_K_S and Q4_K_M (`recommendAnyEditModel`, `src/lib/editing.ts:277-310`). | The first model does not depend on Quality: check the 35 % share against the model's own peak, so 36 GB starts on Qwen Q3_K_S and 48 GB on Qwen Q4_K_M, which is what `docs/image-editing.md` says. With Quick's add-on these peak at 36.7 % and 36 % of memory. | FLUX.2 klein Q8_0 on both, for both qualities. No 36 GB or 48 GB Mac has been measured, and both reviewers ask for a measurement before the default changes. |
| **4b. Credit note before a download.** Two ids are named in `App.svelte:937-942` (`licenseReviewModel`); for them the foot shows `CC BY 4.0 · Philip Hofmann · used unchanged · Source ↗ Terms ↗`. Nine models are `rights_status: attribution`, among them both of Quick's defaults. | None in the panel: the foot's blocks are for what the user has to do, the plan sheet already says "Licenses live in the model library; only exceptions show here", and the library and the notices file keep the credits. | The rule from the catalog (`redistribution_allowed && attribution_required`, the files LocalSR hands out itself, the same two models today) as one muted line under the plan line. Either way the notice needed for redistributed files has to be confirmed first. |
| **D4, `Off`.** The Settings value that removed the preview's button. | Gone from the list; a stored `off` behaves as `When I click`. The preview no longer appears unasked, so closing it is the off switch. | Keep `Off` as a third value. |
| **Video preview.** Today it starts engine work and shows nothing (G8). | Slice 1 takes its entry points away; slice 3 brings it back as `Preview first frame` with the player's position kept. | Leave it out of 0.7.0. |

**4c, Mage-Flow on a PC without a supported graphics card,** is separate host work and not in
this round: the host has to accept the CPU as the editing device for a `cpu_only` bundle
before the window can offer it (`editingDevices`, `src/lib/editing.ts:120-125`;
`editBlockReason`, `App.svelte:820-835`).

## What other products do, and what is taken from them

Sources were read on 2026-11-30. Only interaction patterns are taken. Colours, type, cards, the
`?` HelpTip and the copy style stay LocalSR's (`src/styles.css` tokens, IBM Plex Sans, sentence
case, explanations behind `?`).

| Product | What it does | Source | Taken | Not taken |
| --- | --- | --- | --- | --- |
| Topaz Photo, Super Focus | "Generate a quick Preview" by clicking an area of the picture; not offered on small images. | docs.topazlabs.com/topaz-photo/enhancements/super-focus | A click on the photo puts the preview there (D3). | Sizes Small, Medium, Large of the box. |
| Topaz Gigapixel | A navigation box "to manually select a specific area you want to see in the preview". Single view has a visible control for the original. The model is changed from a menu at the model's name. Auto mode marks one model `RECOMMENDED`. Compare shows up to four models; `Apply model` takes one. | docs.topazlabs.com/topaz-gigapixel/user-guide, /quick-start, /functions/compare | The list opens at the model's name (D8). The `Quick` and `Best` pills in it are LocalSR's `RECOMMENDED`. The original is a visible chip, not a hidden gesture. A comparison ends with an explicit choice (`Use B`, `Keep A`). | Four panes: the engine has two slots. Hover menus. The navigator box (Later). |
| Topaz Gigapixel, generative models | The Small, Medium and Large region previews were removed, because a cropped preview "didn't represent a true Render of the whole image and was causing a lot of confusion". | community.topazlabs.com/t/education-generative-cropped-previews-removed/102495 | The tip does not promise identical pixels for Kandinsky ImageSR (see Copy). | |
| Topaz Photo AI, Autopilot | Autopilot "will now automatically pre-select your preferred model for upscaling, sharpening, and denoising". | community.topazlabs.com/t/topaz-photo-ai-v3-2-0/76692 | One switch preselects the model of each step, and each step shows what was chosen. | Choosing from an analysis of the picture: LocalSR has no detector. Quick and Best are named as preset choices, not as what is best for this picture. |
| DxO PureRAW | Preference `Instant Preview`. Without it an `Update` label sits at the bottom of the image; a green dot says the preview is up to date. | userguides.dxo.com/en/pureraw/interface | Two Settings values (D4). The preview's state sits in one fixed place, as words (`Out of date`), not as a dot. | Updating again after every zoom and pan. |
| Adobe Camera Raw and Lightroom, Enhance | A dialog with a preview and an estimated time; it ends with Enhance or Cancel. Hold on the preview shows the original. | helpx.adobe.com/camera-raw/desktop/edit-and-enhance-images/sharpening-and-noise/enhance.html, helpx.adobe.com/lightroom/desktop/edit-photos/enhance-details.html | The preview is opened and left, it is not a state of the viewer (D1). | A modal dialog. The hold gesture: on LocalSR's canvas a press already starts a pan. |
| Capture One | Before/After with a key and a split line; the mode ends when a tool that cannot work in it is used. | support.captureone.com/hc/en-us/articles/360008828758 | The preview closes by itself when painting or a job starts (D1). | |
| Photoshop Neural Filters | A preview toggle in the panel and a Reset per filter. | helpx.adobe.com/photoshop/using/neural-filters.html | `Reset` beside the preset (D7). | |
| Upscayl, OpenModelDB | A short list of models, each with a use; models carry a Purpose. | github.com/upscayl/upscayl, openmodeldb.info | Each model is listed with what it is good at, from the catalog's `role` line (D8). | A split slider inside the square. |
| Topaz Video AI | `Render Preview` for some seconds of video. | docs.topazlabs.com/video-ai/reference-guide/importing-previewing-and-exporting | Nothing: LocalSR previews one frame. | |

The legacy Topaz Photo AI interface page (the Space shortcut) returned 404 and is not relied on.
Pixelmator Pro has one model and nothing to choose.

## 1. The preview on the photo

### What is wrong today

Found by reading the code and by running the window against the e2e fake host (Chromium,
1440 × 900 and 1024 × 700). "Run" means reproduced there; screenshots are under Evidence.

| # | Problem | How it shows | Where |
| --- | --- | --- | --- |
| G1 | The square has no close control. The only switch is `Preview` in the viewer head, far from the square, with a 6 px dot as its "on" sign. The viewer also has a tab called `Preview` when a comparison is picked. | Run. | `patchButton`, `src/PreviewPane.svelte:1585-1598`; `App.svelte:5904` |
| G2 | Esc does nothing. | Run. | no handler in `src/PreviewPatch.svelte` |
| G3 | After a job the button lies. The result opens in Split, the square is hidden, the button reads pressed. The first click switches it off and nothing changes on screen; the second switches it on, changes Split to Original and zooms. | Run: click 1 `aria-pressed=false`, no square; click 2 the square and `Original`. | `togglePatch`, `:556-559`; `patchVisible`, `:462-476`; `resetView`, `:1441` |
| G4 | It is on for ever: `preview_patch_shown` is saved, so the square is on every photo opened later and after a restart, and the engine starts working for a photo nobody asked about. | Run: second photo, a second request went out. | `App.svelte:4135`; `PreviewPane.svelte:478-484` |
| G5 | On a photo opened later the view is fitted, so the square is small (184 px for a 1600 px photo, about 50 px for 24 MP) and its tab as wide as the square. | Run. | `showPatch`, `:520-548`, is not called for a remembered "on" |
| G6 | While the button is disabled (a job, an empty plan) it is still pressed and cannot switch the preview off. | Run. | `:1592` |
| G7 | Switching it on moves the zoom and the view; switching it off puts neither back. | Run. | `showPatch` |
| G8 | On a video the square never shows: the player takes the still picture's place, the button reads pressed, and the engine still runs the preview. | Run with a working player: one request sent, no frame, no tab. The e2e test passes only because the fake player fails to load. | `!videoComparison` in `patchVisible`; `:582-590` |
| G9 | Settings › General › `Off` removes the button and every `See it on this photo` link without a word; back on `Automatic` the square returns at once. | Read. | `src/SettingsSheet.svelte:364-393` |
| G10 | A request the host rejects (the file moved, a validation error) is written to the console only. The square stays as it was. | Read. | `sendPatch`, `App.svelte:4320-4338` |
| G11 | Chips take their names from the current plan by position and their pictures from the last answer by position. While a plan settles after a fix was removed, an old picture can sit under a new name. | Read. | `patchChips`, `src/lib/previewPatch.ts:196-228` |
| M1 | A drag on the square pans the photo and the square rides along, which looks like a move. | Run: 120 × 60 px on screen, region unchanged. | `.patch-frame { pointer-events: none }` |
| M2 | The handle is the whole tab, which looks like a toolbar. A click on the photo does not bring the square there. | Run. | `PreviewPatch.svelte:153-172` |
| M3 | Zoomed in until the square is larger than the viewer, the frame's line is off screen, the whole view is preview, and the tab jumps to the bottom left corner. | Run at 800 %. | `tabTop`, `PreviewPatch.svelte:135-143` |
| M4 | Arrow keys move the square only while the tab itself has focus, not a chip in it. | Read. | `keyDown`, `:208-214` |
| M5 | A `4×` chip is drawn into the same screen pixels as the square, so at 100 % an upscale looks like the step before. | Read. | `cropStyle` in the frame |
| M6 | With a result open, the head's `Steps` chips, `Original Split Enhanced` and the tab's `Original Noise 4×` are three rows with the same words. | Run. | |
| M7 | The comparison row ends with `Done`, which keeps A, and does not say which step is compared. B is shown before its picture exists, and `Use B` can be pressed at once. | Read. | `PreviewPatch.svelte:303-319` |
| M8 | At 1024 px the viewer and the Enhance panel are separate pages. `See it on this photo` goes to the viewer; nothing leads back to the row. | Run. | |

### What it is for

Before a job starts, the user sees what the ticked fixes and the chosen size do to a part of
this photo, and can flip between the original and each step. It costs seconds where the job
costs minutes, and nothing is saved. It is opened and left, like painting for Dust &
scratches. It is not a state of the viewer.

The user-facing name is **Preview on photo**. "Patch" stays the name in code and file names.

### Layout

1440 × 900, Noise and 4×, everything installed. The bar is docked at the top centre of the
canvas with the look of `.paint-bar` (`styles.css:1705-1726`). While the preview is on, the
head shows the file and the button only: the `Steps` chips and `Original | Split | Enhanced`
are hidden (M6).

```
┌ Alpine lake 1.jpg  1600 × 1067                              [ Preview on photo ] ┐
│      ┌──────────────────────────────────────────────────────────────────┐       │
│      │ Showing [ Original ][ Noise ][● 4× ]          Show square   ?  ✕ │       │
│      └──────────────────────────────────────────────────────────────────┘       │
│                    ┌────────────────────────────────┐                           │
│                    │   the photo after the pressed  │                           │
│                    │   step, 384 × 384 source px    │                           │
│                    └────────────────────────────────┘                           │
│      the rest: the original                                  [ − 100% + Fit 1:1 ]│
└─────────────────────────────────────────────────────────────────────────────────┘
```

1024 × 700, the Viewer page, opened from the Noise row, many steps, waiting for a click. The
bar wraps; `?` and `✕` stay at the right end of the first row:

```
┌ Alpine lake 1.jpg  1600 × 1067                      [ Preview on photo ] ┐
│ ┌──────────────────────────────────────────────────────────────────────┐ │
│ │ Showing [ Original ][ Low light ][ Blur ][ JPEG ][ Noise ]      ?  ✕ │ │
│ │ [ Colour ][ 4× ]  Out of date [ Update preview · about 12 s ]        │ │
│ │ Show square                                         Back to Noise    │ │
│ └──────────────────────────────────────────────────────────────────────┘ │
│              ┌ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┐                                 │
│              │  dashed: not the current│                                 │
│              │  settings               │                                 │
│              └ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┘                                 │
└───────────────────────────────────────────────────────────────────────────┘
```

Two models (from the library's `Try on this photo`): a second row.

```
│ Showing [ Original ][● Noise ][ 4× ]                  Show square   ?  ✕ │
│ Noise model [ A  RealPLKSR Denoise ][● B  SCUNet Color ]  [ Use B ][ Keep A ] │
```

Bar states, between the chips and `Show square`:

```
 all done            Showing [ Original ][ Noise ][● 4× ]
 running, no picture Showing [ Original ][ Noise ][ ◐ 4× ]   ◐ 4× · 3 s
 running, old one    Showing [ Original ][ Noise ][ ◐ 4× ]   Out of date · ◐ 4× · 3 s
 waits for a click   Showing [ Original ][ Noise ][ 4× ]     Out of date [ Update preview · about 12 s ]
 model missing       Showing [ Original ][ ↓ Noise ][ 4× ]   [ Download 30 MB and preview ]
 needs a file        Showing [ Original ][ Noise ]           Noise needs your file   (1024: Open Enhance)
 failed              Showing [ Original ]                    Preview failed.  Try again
 nothing to run      Showing [ Original ]                    Nothing to run. Pick what to fix, or choose a larger size.
 loading the photo   Showing [ Original ]
 cannot be shown     a chip is disabled and struck through, its reason in `title`
 square off screen   Inside the square   (before the chips, while no edge of the frame is in view)
```

The frame is 1 px `--accent` with the dark outline it has today. It is dashed whenever its
picture is not of the current settings (waiting, or running with an older picture) and solid
otherwise. The pressed head button gets `border-color: var(--accent)` in place of the dot; the
pressed state is also in `aria-pressed` and the `--raised` background.

### Copy

| Where | String |
| --- | --- |
| Head button | `Preview on photo`; `aria-pressed` |
| Head button `title`, off | `Shows what the ticked fixes and the size do on a part of this photo (P)` |
| Head button `title`, on | `Close the preview (P or Esc)` |
| Head button `title`, a job runs or waits | `Available when the job finishes.` (unchanged) |
| Head button `title`, nothing to run | `Tick a fix or choose a larger size first.` (unchanged) |
| Bar, accessible name | `Preview on photo` (`role="group"`) |
| Chips group label | `Showing`; accessible name `Step the preview shows` |
| Chips | `Original`, then the plan-line names; the upscale is `4×` (unchanged) |
| `Original` chip `title` | `The photo as it is. Hold M to see it for a moment.` |
| A finished chip `title` | `After Noise · 2.1 s` (unchanged) |
| A missing chip | `↓ Noise`, `title` `RealPLKSR Denoise is not downloaded.` (unchanged) |
| Running | `4× · 3 s` with the activity dot |
| The picture is older than the settings | `Out of date` before the running text or the button |
| Waiting | button `Update preview`, with ` · about 12 s` when a time is known (unchanged) |
| Model missing | button `Download 30 MB and preview` (unchanged) |
| Model needs an own file | `Noise needs your file`; on the Viewer page at 1024 px also the button `Open Enhance` |
| Failed (the engine, or a request the host refused) | `Preview failed.` and the link `Try again`; the message as `title` |
| Nothing to run | the panel's own line (`nothingToRunReason`, `App.svelte:1060-1065`) |
| No edge of the frame in view | `Inside the square` |
| `Show square` | `title` `Brings the square into view. Arrow keys move it.` |
| Opened from a row, on the Viewer page at 1024 px | button `Back to Noise` · `Back to Upscaler` |
| Comparison row label | `Noise model` · `Upscaler` |
| Comparison switch | `A  <model>`, `B  <model>`; `title` `Press X to flip` (unchanged) |
| Comparison buttons | `Use B` · `Keep A` (was `Done`) |
| Close | `✕`, `aria-label` `Close preview`, `title` `Close (Esc)` |
| Canvas `title` while the preview is on | `Click to move the preview here` |
| Bar `?` (HelpTip, label `Preview on photo`) | `The square shows this part of the photo after each step, made the way the job makes it. A model that redraws the picture, such as Kandinsky ImageSR, can come out slightly different on the whole photo. Click the photo to move the square. Showing picks the step; Original is the photo as it is, and holding M shows it for a moment. A step with a line through it cannot be shown on a part of a photo. Out of date means the square was made with earlier settings. Nothing is saved. The preview closes when you start the job, open another file or press Esc.` |
| Fix popover link, library button | `See it on this photo`, `Try on this photo` (unchanged; not offered for a video in slice 1) |

### State rules

| State | Head button | Bar | Frame |
| --- | --- | --- | --- |
| Off | not pressed | none | none |
| On | pressed | shown, with `?` and `✕`, in every row below | |
| On, done | | chips | solid, the pressed chip's picture |
| On, running | | the running chip has the dot; `Name · n s`, with `Out of date` when an older picture is kept | dashed with an older picture, solid without |
| On, waiting | | `Out of date` when a picture is kept; `Update preview` | dashed; the kept picture, or the original |
| On, model missing or needs a file | | the download button, or `… needs your file` | solid; the newest step that has a picture |
| On, failed | | `Preview failed.` `Try again`; only `Original` | solid; the original |
| On, plan empty | | the panel's line; only `Original` | solid; the original |
| On, the photo is still loading | | only `Original` | none until the picture is there |
| A job runs or waits | disabled, not pressed | none | none |
| Not offered (Edit, any video in slice 1, SeedVR2, FlashVSR, painting, an engine without `patch_preview`) | hidden | none | none |

There is no state in which the button is pressed and the bar is not on screen.

### Behaviour

**One lifecycle.** The app owns one flag (`patchOn`, window state, not saved) and two actions.
`openPatch(origin)` sets it. `closePatch(explicit)` clears it, cancels both slots and their
pending timers, ends a comparison, clears a request error, and writes
`preview_patch_shown: false` (which the host turns into `patch_release`). The preference writes
go through one queue that sends only the newest value after the previous write has answered,
so a late "false" cannot follow a newer "true". Every way in and out below calls these two.

**Opening.** `Preview on photo`, `P`, `See it on this photo` in a fix popover, or
`Try on this photo` in the library. Opening:

1. remembers what to return to: the file, zoom, pan, the comparison view, and the element that
   had focus;
2. shows `Original` in the viewer and hides the head's result controls;
3. takes the position kept for this file in this session, else `pickPatchRegion` (unchanged);
4. sets the zoom so the whole square is in view, and centres on it: one source pixel per
   screen pixel (`actualPixelZoom`), or lower when the canvas's shorter side minus 120 px is
   smaller than the square. The viewer's zoom is relative to Fit (`zoom = 1` is Fit,
   `zoomLimits`, `src/lib/viewport.ts:35-55`), so the value is worked out from the stage size,
   not written as `1`;
5. moves keyboard focus to the pressed chip.

**Closing by the user** (`✕`, Esc, `P`, the head button): the zoom, pan and view of step 1 come
back if the same file is still selected, and focus returns to the element of step 1 if it is
still in the page, else to the head button.

**Closing by itself**, without putting the old view back: a job starts or is queued (the
preview does not return when the job is done); another file is selected; the task becomes Edit
or a video model; painting starts; the user chooses Split or Enhanced from the View menu,
picks a saved result to compare, or opens the Compare tab. The user's choice is what shows.

**Late answers.** A picture is shown only for the selected file, the square's current position
and the plan's current step at that place (below). An answer that arrives after closing, after
another file was selected, or for a comparison that has ended changes nothing on screen.

**It stays** while ticks, models, Size, Content and Quality change, also with nothing left to
run, and while the photo is loading.

**Moving.**

- A click on the photo (pressed and released within 4 px, on the picture, not on a control)
  centres the square on that point, snapped to 16 px and kept inside the picture. This also
  holds inside the square. The frame moves at once and shows the original; one request goes
  out 250 ms later. The delay lives in one place (`settle` in `PreviewPatch.svelte`), which the
  click and the arrow keys both use.
- A drag pans the photo wherever it starts.
- `Show square` sets the opening zoom again and centres on the square. With focus on it, the
  arrow keys move the square by 32 px, with Shift by 128 px (`movePatch`, unchanged).
- The cursor over the photo is `crosshair` while the preview is on.
- The position is kept per file for the session (unchanged).

**Which picture belongs to which chip.** Each plan entry carries its step's key and model
(`PatchPlanEntry` gains `key` and `modelId`). A step of the host's answer counts for a chip
only when its place, key and model equal the plan's; otherwise the chip is waiting. So a chip
never shows a picture made by another step or model (G11). The newest finished step follows
the run until a chip is pressed (unchanged).

**`Zoom to N%`** (task 1.9, can be dropped). Shown when the pressed chip is an upscale and the
zoom is below the result's pixels. It zooms to `min(maxZoom, actualPixelZoom × scale)` centred
on the square and names the percent it reaches (the viewer's ceiling is twice the source
pixels for a large photo, so a 4× result may open at 200 %).

**When it computes.** Unchanged (400 ms after a settings change, a newer request replaces an
older one, the host decides whether to run or wait). A request the host rejects sets the
failed state for that slot (G10).

**Two models.** Only from the library in slices 1 and 2. The row moves into the bar with
`Keep A`. Slice 3 makes the comparison itself correct (task 3.1).

**Video.** Not offered in slices 1 and 2: the button, the popover link and the library button
are absent for a video. Slice 3 (task 3.3) brings it back.

**Settings › General.**

```
 Preview on photo                              [ Automatic                 ▾ ]
 Shows what the ticked fixes and the size do on a part of the open
 photo before you start. Automatic updates the square by itself
 when that takes about 5 seconds or less on this computer. It waits
 for a click when it takes longer, and for Reflections and Kandinsky
 ImageSR until they have been timed here.
```

| Stored `preview_patch` | Label | Note |
| --- | --- | --- |
| `auto` | `Automatic` | default; the host's rule, unchanged |
| `manual` | `When I click` | unchanged |
| `off` | not listed | a window that reads it at start writes `manual` once: nothing runs by itself, and the host refuses every request under `off` |
| `live` | not listed | a window that reads it at start writes `auto` once |

A window that reads `preview_patch_shown: true` at start writes `false` once.

### Keyboard and accessibility

| Key | Where | Does |
| --- | --- | --- |
| `P` | focus in the viewer pane or on nothing, as `M` today (`windowKeyDown`, `PreviewPane.svelte:1352`); never in a text field, select or dialog | opens or closes the preview |
| Esc | the preview is on, focus in the viewer pane or on nothing, and the key was not taken by a tip, popover or dialog (`event.defaultPrevented`, the pattern of `paintKey`, `:1173`) | closes it |
| Arrow keys, Shift | focus on `Show square` | move the square |
| `M` held | as today | the original |
| `X` | as today, with two models | flips A and B |
| Tab | | head button, then the bar in reading order: chips, state button, `Show square`, `?`, `✕`, then the second row |

The bar is a named group with ordinary Tab order; arrow keys do nothing on chips. The state
text keeps `role="status"`. The frame is `aria-hidden`. Focus rings use `--focus`.

### What goes

- The travelling tab, its grip and the drag on it.
- The label `Preview`, the dot in the button, the saved "on", the hidden-but-on state.
- `Done` in the comparison row; `This frame` and the video entry points (until task 3.3).
- `Off` and `Always update by itself` in Settings.

## 2. Quality first

### What is wrong today

| # | Problem | Where |
| --- | --- | --- |
| Q1 | Quality is the sixth control, in the Result section under Size, with the upscaler's name directly below it. It reads as a setting of the upscaler. | `src/EnhancePanel.svelte:829-868` |
| Q2 | With the engine's `fix_strength` (every 0.7.0 engine has it) a ticked fix row shows `Full` or `Full · 272 MB`, not its model. Pressing Quick or Best changes nothing the user can see in the Fix rows. | `fixRowValue`, `src/lib/fixRows.ts:505-534` |
| Q3 | A model changed by hand shows three ways. A fix: Quality stays pressed, `Your pick` only in the popover. An upscaler chosen with `Use for this job`: neither segment pressed, and fixes ticked afterwards take Best's models (`fixQuality('custom')` is `best`), which can add a 464 MB download to a job that was on Quick. An upscaler chosen with `Make my Quick · Photo`: Quick means another model from then on, and Size jumps to the model's own scale (`pinPreset` resolves without `keepScale`). | `rememberFixModel`, `App.svelte:2858`; `selectPrimaryModel`, `:3940`; `pinPreset`, `:2791-2800` |
| Q4 | In Edit, Quality is the last row of the Model section and is missing for FLUX.2 klein and Mage-Flow, so rows move between models. | `:1063-1090` |
| Q5 | The upscaler's row has no label: a name and `Models…`. | `:846-868` |

Only Noise has different models for Quick and Best today (RealPLKSR Denoise, NAFNet SIDD
Width64). Blur, JPEG artifacts and Colour have one model each. The upscalers differ: Photo
uses LocalSR Photo S and RealPLKSR ×4 NomosWebPhoto, Illustration uses Real-ESRGAN ×4 Anime and
ESRGAN ×4 HFA2k. That is the catalog's state and not changed here; the tip says it honestly.

### Layout

The panel is 340 px wide in the three-pane layout and a page of its own below 1280 px; its
rows are the same in both. Photo, Noise ticked and changed in its list, 4×:

```
 Enhance                                    Recipes ▾
 ────────────────────────────────────────────────────
 Task ?       [● Upscale & restore ][ Edit          ]
 Quality ?    [● Quick             ][ Best          ]
              1 changed by you                  Reset
 ────────────────────────────────────────────────────
 YOUR PHOTO                       1600 × 1067 · JPEG
 Content ?    [● Photo             ][ Illustration  ]
 ────────────────────────────────────────────────────
 Fix ?
 ☐ Blur
 ☐ JPEG artifacts
 ☑ Noise                          • SCUNet Color   ▾
 ☐ Colour
 ────────────────────────────────────────────────────
 RESULT                                  6400 × 4268
 Size ?       [ Same ][ 2× ][ 3× ][● 4× ]
 Upscaler ?   LocalSR Photo S                      ▾
```

Edit on FLUX.2 klein: Quality is in its place and greyed, as the Task row is for a video. The
`?` beside it is not disabled and says why.

```
 Task ?       [ Upscale & restore ][● Edit          ]
 Quality ?    [ Quick             ][ Best           ]      (both disabled)
```

### Copy

| Where | String |
| --- | --- |
| Row label | `Quality` (unchanged) |
| Tip, Upscale & restore | `Quick and Best are starting points. They choose the upscaler, and the model of each ticked fix that has more than one; a fix with a single model uses it either way. Quick takes faster models, Best slower and more careful ones. You can change one step's model in its row: that holds for this job until you press Quick or Best again, and the row is marked. For a video, Quick and Best go back to a frame-by-frame model.` |
| Tip, Edit | today's `qualityTip` (`:353-362`); for a model without the Quick add-on instead `FLUX.2 klein 4B always runs in 4 steps, so there is nothing to choose here.` (the family's label and its `default_steps`) |
| Segment `title` | `Faster models` · `Slower, more careful models`, with ` · 30 MB download` as today (`qualityBlurb` loses `clean result`, `Finest detail`, `Most careful`) |
| Changed line | `1 changed by you` · `2 changed by you`; `title` one line per change: `Noise: SCUNet Color in place of RealPLKSR Denoise` |
| Reset link | `Reset`; `aria-label` `Reset the models you changed`; `title` `Back to Quick's models` |
| Own file, Kandinsky ImageSR, SeedVR2, FlashVSR | as today: neither segment pressed; the changed line reads `Chosen by you` with today's sentence as `title` (`:853-857`), no Reset |
| Mark on a changed row | a 6 px dot in `--text` before the model's name; `title` `Chosen by you. Quick uses RealPLKSR Denoise.`; visually hidden text `, chosen by you` |
| Fix row value | `RealPLKSR Denoise` · with a strength below Full `RealPLKSR Denoise · Light`. The name shortens with `…`; ` · Light` never does. `Needs your file` and `No model for this fix` as today. The download size leaves the row; the list, the cost line and Start have it. |
| Upscaler row | label `Upscaler` (a SeedVR2 or FlashVSR model: `Video model`); value the model's name, with `· Labs` as today's `primaryMeta` without `your pick` |
| Upscaler tip | `The model that enlarges the picture. Quality chooses it; the list under its name has others, with what each is good at.` |
| Fix tip (`fixTipFor`, `src/FixList.svelte:385`), the sentence that starts `A ticked row shows how strongly…` and the one after it about remembering | `A ticked row names its model. Click the name for another model, or for how strongly the fix is applied: Light and Medium mix the fixed picture with the picture before the fix, so more of its grain and texture stays.` |

### Behaviour

1. **Place.** The Quality row is the second row of the first section, under Task, for photos,
   videos and Edit, and with no file open. It never moves and never disappears. It is disabled
   where it has nothing to choose: no task chosen, an Edit model without a Quick add-on.
2. **What a press does.** As today (`applyPreset`, `App.svelte:3983`): the upscaler and every
   ticked fix get the preset's model, Size stays; a video with SeedVR2 or FlashVSR goes back to
   a frame-by-frame model; in Edit it sets `edit_speed`. New: every press, also on the pressed
   segment, forgets the picks of rule 4. ⌘1 and ⌘2 do the same.
3. **Every model is visible.** Each ticked fix row names its model, and the upscaler has a
   labelled row. Unticked rows stay empty.
4. **A pick** is a model chosen in a row's list (part 3) while Quick or Best is pressed. Picks
   are window state (`sessionPicks`, one per fix and one for the upscaler), never saved.
   - A pick holds through ticks of other fixes, Size, and other photos, because the resolver
     reads them like pins: `resolveRecipe` (`App.svelte:2634`) gets its pins from
     `pinsFor(settings, sessionPicks)`, which lays the picks over `preset_pins` for the pressed
     quality.
   - A pick ends when: Quick or Best is pressed; `Reset` is pressed; its fix is unticked;
     Content changes (the upscaler's pick only); the model the preset would use is chosen in
     the list; the app quits.
   - An upscaler pick keeps Size when the model reaches it (`keepScale: true`). A model with a
     smaller scale says so in the list before it is chosen (`up to 2×`), and Size goes to its
     largest.
   - With neither segment pressed (own file, Kandinsky ImageSR, a video model) the list swaps
     the model as today and makes no pick.
5. **The changed line** lists the picks that are in the plan and differ from what the pressed
   preset would choose with the saved pins. None: the line is absent and the row is as high as
   today. `Reset` forgets all picks and resolves again, so the count and `Reset` always speak
   of the same rows.
6. **Saved defaults are untouched.** `preset_pins` are read as today and written only by the
   library's explicit buttons (`Use for Noise · Quick`, `Make my Quick · Photo`), which keep
   their labels, their rights check and the removal warning. The `Quick` and `Best` pills mark
   what each preset uses on this computer, saved pins included, as in the library today. The
   library's `Use for this job` on an upscaler makes a pick (rule 4) while a preset is pressed,
   so it no longer unpresses Quality or moves later fixes to Best's models.
7. **A recipe** applies its own models as today. Those that differ from what its quality
   chooses here become picks (`applyRecipe`, `App.svelte:4995`), so they hold through later
   ticks, are counted, and `Reset` removes them.
8. **Not chosen by Quality:** Low light, Dust & scratches, Remove background (one model each)
   and Reflections' size (it follows what fits the computer). Their popovers are unchanged.
9. **Edit.** Quality decides the steps. It does not change the edit model.
10. **The cost line** (`about 2 min · 301 MB to download`, `:1351-1366`) stays in the foot
    above Start. It is the time and size of what Start will run, picks included, and already
    follows every change.

## 3. The model list under a row

### What is wrong today

A fix row's popover has `Model  RealPLKSR Denoise`, `Change…` and `3 more models`; both links
open the Model library, a dialog over the whole window. The upscaler has `Models…`. Nothing at
the row says what another model is good at or which one the other preset uses.

### Layout

The popover of a ticked fix row with more than one model (the existing `Popover`, width 280):

```
 ☑ Noise                              RealPLKSR Denoise ▾
        ┌ Noise ──────────────────────────────────────┐
        │ [ Light ][ Medium ][● Full ]                 │
        │                                              │
        │ Model ?                                      │
        │ ● RealPLKSR Denoise                   Quick  │
        │   Noisy photos                               │
        │ ○ NAFNet SIDD Width64                  Best  │
        │   Strong camera noise · 464 MB download      │
        │ ○ SCUNet Color                               │
        │   Mixed noise and compression · 72 MB download│
        │                                              │
        │ See it on this photo          All 3 models…  │
        └──────────────────────────────────────────────┘
```

The upscaler's popover, at most four models:

```
        ┌ Upscaler ───────────────────────────────────┐
        │ Model ?                                      │
        │ ● LocalSR Photo S                     Quick  │
        │   Everyday photos                            │
        │ ○ RealPLKSR ×4 NomosWebPhoto           Best  │
        │   Photo detail, also from compressed JPEGs   │
        │   Labs · 30 MB download                      │
        │ ○ LocalSR Photo M                            │
        │   Detailed photos and soft camera shots      │
        │ ○ SwinIR ×4 Real                             │
        │   Photos with mixed blur and compression     │
        │                                              │
        │ See it on this photo         All 11 models…  │
        └──────────────────────────────────────────────┘
```

A fix with one model (Blur, JPEG artifacts, Colour) keeps today's popover, without a list:
strength, `Model  NAFNet GoPro Deblur`, the model's `role` line under it, the notes it has
today, `See it on this photo` and `Open in the library…` (was `Change…`).

### What an option shows

| Part | Source | Rule |
| --- | --- | --- |
| Name | `displayName(model)` | first line, never shortened by a pill: the pill wraps under it when both do not fit |
| `Quick`, `Best` pill | `chooseFixModel`, `choosePresetModel` with the saved pins | the model each preset uses here; classes `.pill.quick`, `.pill.best` |
| Second line | the catalog's `role` | what the model is good at |
| After it, or on a third line when it does not fit | `Labs` · `Non-commercial` · `Heavy here` · `464 MB download` · `up to 2×` | only what applies; `up to 2×` when the model's scale is below the chosen Size |
| Too heavy | `fitFor(model, device) === 'too_heavy'` | disabled; `Too heavy for this device` |
| The chosen model's warning | `mayBeUnstable` | today's note under the list, unchanged |

Which models: the one Quick uses, the one Best uses, the chosen one, then others in the
library's order (`libraryModelsForTask`, `src/lib/plan.ts:755-795`) that are not too heavy,
until there are four. The order is fixed (Quick's, Best's, the rest in library order), so the
list does not jump when a model is chosen. An own file or a bundle that is the chosen model is
listed first with `Your own file` or `Labs` as its line.

No times and no `Compare` in the list in slice 2 (see Council C7, C3).

### Copy

| Where | String |
| --- | --- |
| Popover head | the row's label: `Noise`, `Upscaler` |
| List label | `Model`; menu name `Model for Noise` · `Upscaler model` |
| `Model` tip | `Quick and Best mark the models those two choices use. A model you choose here is used for this job; press Quick or Best to go back. All models opens the library, with an example picture, the time on this computer and the licence of each, and the buttons that keep a model for good.` |
| Footer, left | `See it on this photo`; without a photo or with the model missing `See an example` (unchanged) |
| Footer, right | `All 3 models…` · `All 11 models…` · one model: `Open in the library…` |
| Removed | `Change…`, `3 more models`, `Models…` |

### Behaviour

- **Choosing** an option makes a pick (part 2, rule 4) and keeps the popover open, so the cost
  line can be read and another model chosen. Esc or a click outside closes it (`Popover`).
- **Keyboard.** The list is a `role="menu"` of `menuitemradio`. Arrow keys move focus and
  choose nothing; Space or Enter chooses. It does not use `radioGroupKeydown`
  (`App.svelte:3243-3268`), which clicks the option it moves to. Tab goes on to the footer.
- **A model that is not downloaded** can be chosen; Start then reads
  `Download 464 MB, then upscale`, as today.
- **`All … models…`** opens the library on that slot (`openLibrary('fix', fix)`,
  `openLibrary('primary')`). Own files, Kandinsky ImageSR, video models, `Try others…`,
  `Try on this photo`, examples, times and licences stay there.
- **Same size.** The last fix is the job's model; a pick for it also sets
  `selected_model_id` and the halo, as `rememberFixModel` does today.
- **Low light, Reflections, Dust & scratches, Stabilise** keep their own popovers. Edit keeps
  `Change…` and the library.

## 4. The picture switch in the Model library (4d)

With a second size the switch reads `Before | Small | Large`, and for Lightning
`Before | 4 steps | 40 steps` (`examplePartner`, `src/lib/examples.ts:224-258`; `segments`,
`src/ModelExample.svelte:39-43`). `After` is gone, and the reader has to work out that `Small`
is this model's result. The change would be `Before | After · Small | After · Large`. It is a
small gain and makes the row wider, so it is task 3.5 and is merged only if the manual check
passes.

## Build split

Each task is under about an hour for a Sonnet worker, touches only the files named, and ends
with `npm run check`, `npm test` and the named e2e files green in the four projects
(`chromium-1024`, `chromium-1440`, `webkit-1024`, `webkit-1440`). A task changes the tests its
behaviour breaks in the same task; none leaves the suite red for a later one. Order is top to
bottom. `src/App.svelte`, `src/PreviewPane.svelte` and `src/EnhancePanel.svelte` are touched by
several tasks: one worker at a time per file. Baselines are regenerated with
`npm run e2e:update` for the named screenshots only, and the diff is looked at before it is
kept. The manual check is the coordinator's, with screenshots at 1440 × 900 and 1024 × 700.

### Slice 1: the preview on the photo

**1.1 One lifecycle in the app.**
- Files: `src/App.svelte` (the patch block, `:4104-4416`), `src/App.test.ts`,
  `e2e/preview-patch.e2e.ts`, `e2e/fake-host.ts` (a `patch.reject` option).
- Does: `patchOn` as window state; `openPatch`, `closePatch`; the queued preference write; the
  three start-up writes (`shown` to false, `off` to `manual`, `live` to `auto`); closes on
  `patchJobBusy`, on a task without preview, on `paintingRepair`, on the Compare tab
  (`mainTab`, `:214`); `patchAvailable` without videos and without reading `off`; a rejected
  `requestPatchPreview` sets a per-slot error the pane gets as a prop. The pane keeps its
  props `patchShown` and `setPatchShown`.
- vitest (`App.test.ts`): `a saved "shown" is written back to false at start and no preview
  opens`; `a stored off is written as manual, a stored live as auto`; `a queued job closes the
  preview and it stays closed when the job is done`; `closing cancels both slots and their
  timers`; `open, close, open writes true last`; `a rejected request shows as failed with
  Try again`. Changed: the repair test at `:15300` opens the preview with the button and
  expects it closed after painting; the tests at `:13065-13166` and `:14411-14503` that start
  from `preview_patch_shown: true` open it first.
- Playwright (`preview-patch.e2e.ts`, new `describe('lifecycle')`): `an answer that arrives
  after closing shows nothing` (`patch.delayMs`); `an answer for the first photo shows nothing
  on the second`; `a job closes the preview and no request follows job_completed` (replaces
  `a job hides the patch and it returns…`); `a video has no Preview button` (replaces the video
  test).
- Baselines: none.
- Manual check: start the test app after it was closed with the preview on: no square. Open
  the preview, start a job: the square goes and does not return.

**1.2 The bar as a component.**
- Files: `src/PatchBar.svelte` (new), `src/PatchBar.test.ts` (new), `src/styles.css`
  (`.patch-bar` from `.paint-bar`).
- Does: props in, callbacks out: chips, state (all rows of "Bar states"), `Show square` with
  its arrow keys, `?`, `✕`, the comparison row with `Keep A`, `Back to …` and `Open Enhance`.
  Not mounted anywhere yet.
- vitest (`PatchBar.test.ts`): one case per state row with its exact text; `✕ and ? are the
  last two controls of the first row in every state`; `arrow keys on Show square call onMove,
  on a chip they do not`; `Use B is disabled until B is ready`.
- Baselines: none. Manual check: none.

**1.3 The bar replaces the tab.**
- Files: `src/PreviewPatch.svelte`, `src/PreviewPane.svelte` (the mount at `:1772-1797`),
  `src/styles.css` (remove `.patch-tab`, `.patch-grip`, the tab's `.patch-row` rules),
  `src/PreviewPane.test.ts` (`Patch`), `e2e/preview-patch.e2e.ts`, `e2e/screens.e2e.ts`.
- Does: `PreviewPatch` keeps the frame, the chip logic, the clock and `X`, renders `PatchBar`,
  loses the tab and its drag; `settle` stays the one 250 ms delay. The bar shows whenever the
  preview is on, the frame when its picture can.
- vitest: the `Patch` suite finds the bar by its group name; `the bar is inside the canvas at
  320 px and at 1200 px with nine chips`; `the bar stays while the photo loads and the frame
  does not show`.
- Playwright: selectors move from the tab to the bar in every suite of the file (Low light,
  Reflections, Kandinsky keep their assertions); `dragging the tab…` and `with the frame at the
  top edge…` go; `keyboard only…` becomes `arrow keys on Show square move the square by 32 and
  with Shift by 128`; `✕ closes the preview`. `overlaps.e2e.ts`: `the preview bar does not
  cover the zoom bar or the step label` at both sizes with three and nine chips.
- Baselines: `patch-ready`, `patch-two-models`, `patch-update` change; new `patch-bar-wrapped`
  (1024, nine chips).
- Manual check: the bar at both sizes, with nine steps ticked; `✕` in the same place while a
  step runs, waits and fails.

**1.4 The head button, the keys, the result controls.**
- Files: `src/PreviewPane.svelte`, `src/PreviewPane.test.ts`, `e2e/preview-patch.e2e.ts`,
  `e2e/keyboard.e2e.ts`.
- Does: label, titles, pressed = on; `P` and Esc; the `Steps` chips and the view switch hidden
  while on; closing when another file is selected (`:605-617`), when `setComparisonView` gets
  Split or Enhanced (`:1366`), when a saved result pair is picked.
- vitest: `the button reads Preview on photo and is pressed only while the bar exists`; `with
  a result in Split it is not pressed and one click opens the preview on Original`; `Esc
  closes with focus in the viewer and does nothing while a tip is open`; `P toggles and is
  ignored in a text field`; `another file closes it`; `Split from the View menu closes it and
  Split shows`.
- Playwright: `after a job with a result one click opens the preview` (the scenario of
  `steps.e2e.ts` with `patch_preview`); `a second photo has no square and no request`; Tab
  order in `keyboard.e2e.ts`.
- Baselines: `patch-ready`, `patch-two-models`, `patch-update` (the button); new
  `patch-after-job`.
- Manual check: run a job in the test app, press `Preview on photo` once: the square is
  there; press Esc: it is gone.

**1.5 Opening view and return.**
- Files: `src/lib/previewPatch.ts` (`openingZoom`), `src/lib/previewPatch.test.ts`,
  `src/PreviewPane.svelte` (`showPatch`, a `closePatch` that restores), tests.
- Does: the remembered view, the opening zoom from real sizes, `Show square`, the return on a
  user's close, focus back to the opener.
- vitest: `openingZoom` for a 6000 × 4000 photo fitted to 768 × 512 in an 824 × 739 canvas is
  the 1:1 zoom (about 7.8, not 1), and lower in a 748 × 487 canvas; `it never exceeds
  maxZoom`; `closing returns to Split and to the zoom and pan before`; `closing after another
  file was selected restores nothing`; `focus returns to the popover link that opened it`.
- Playwright: `the whole frame is inside the canvas after opening` at both sizes; `closing
  puts the view back`.
- Baselines: `patch-ready`, `patch-update` if the zoom differs.
- Manual check: open on a 24 MP photo: the whole square is in view; close: the photo is
  fitted as before.

**1.6 Click to place.**
- Files: `src/lib/previewPatch.ts` (`placeRegion`), its test, `src/PreviewPane.svelte`
  (`pointerDown`, `pointerUp`, cursor, `title`), `src/PreviewPatch.svelte` (an exported
  `moveTo` that calls `settle`), tests.
- vitest: `placeRegion` centres, snaps to 16 and stays inside at each edge and corner; `a
  click calls patchMoved once, 250 ms later, with the region around the point`; `a click
  inside the square moves it too`; `a 10 px drag pans and moves nothing`; `the frame moves at
  once and shows the original until the answer`.
- Playwright: `a click on the photo sends one request for the place of the click`; `a drag
  sends none`.
- Baselines: none.
- Manual check: click three places on a photo; drag; zoom in and click inside the square.

**1.7 Honest states.**
- Files: `src/lib/previewPatch.ts` (`PatchPlanEntry.key`, `modelId`; `patchChips` matches by
  them), its test, `src/PreviewPatch.svelte`, `src/PatchBar.svelte`, `src/App.svelte`
  (`patchPlanEntries` input, the opener's row for `Back to …`, the page switch),
  `e2e/preview-patch.e2e.ts`.
- Does: G11; `Out of date` and the dashed frame; `… needs your file`; the panel's
  nothing-to-run line; `Back to Noise` and `Open Enhance` on the Viewer page.
- vitest: `a step of another model does not give its picture to the chip`; `a removed fix
  leaves no picture under the next chip`; `Out of date shows while waiting and while running
  with a kept picture`.
- Playwright: `Back to Noise returns to the Enhance page with focus on the Noise row` (1024
  projects); `the bar names the file a model needs`; the waiting, download and failure cases
  read their new text.
- Baselines: `patch-update`.
- Manual check: at 1024, Noise row, `See it on this photo`, then `Back to Noise`.

**1.8 The Settings row.**
- Files: `src/SettingsSheet.svelte` (`:364-393`), `src/SettingsSheet.test.ts`.
- vitest: `two options, Automatic and When I click`; `the description names Reflections and
  Kandinsky ImageSR`.
- Baselines: none (no baseline shows this row). Manual check: the row in the test app.

**1.9 `Zoom to N%` and `Inside the square`** (can be dropped).
- Files: `src/PatchBar.svelte`, `src/PreviewPane.svelte`, tests.
- vitest: `the button names the zoom it reaches and is absent at or above it`; `it is absent
  for a 1× step`; `Inside the square shows only while no edge of the frame is in the canvas`.
- Playwright: `Zoom to … keeps the bar and the close control in place`.
- Baselines: none. Manual check: only 4× ticked, open, press the button, pan to an edge.

**End of slice 1.** The preview opens and closes cleanly, says what it shows, and is moved by
a click. The panel is untouched.

### Slice 2: Quality first

**2.1 Fix rows name their model.**
- Files: `src/lib/fixRows.ts` (`fixRowValue`), `src/lib/fixRows.test.ts`,
  `src/FixList.svelte` (the row's `title`, the tip sentence), `src/FixList.test.ts`,
  `e2e/enhance-panel.e2e.ts`.
- vitest: `fixRowValue` gives the name; the name and `Light`; no size; `Needs your file` and
  `No model for this fix` unchanged.
- Playwright: `a ticked row reads its model's name with the strength engine on`.
- Baselines: `panel-fixes`, `panel-strength`, `panel-popover`, `panel-photo` and every other
  baseline with a ticked fix.
- Manual check: tick all four fixes with strengths Light and Full at `interface_scale` 1 and
  1.25: every name can be read.

**2.2 Quality under Task (Upscale & restore and video).**
- Files: `src/EnhancePanel.svelte` (the row at `:829-845` moves after `:594`; `qualityBlurb`;
  the tip), `src/App.test.ts`, `e2e/enhance-panel.e2e.ts`.
- vitest: the test at `App.test.ts:11435` becomes `shows task and quality first, and size and
  the model in the Result block`; `the tip says a fix with one model uses it either way`.
- Playwright: `Quality is the second row for a photo, a video and with no file`; `pressing
  Best changes the Noise row to NAFNet SIDD Width64`.
- Baselines: every baseline that shows the panel with a task, also dimmed behind a dialog.
  All are regenerated once here; what may differ: the Quality row's place and nothing else.
- Manual check: the panel for a photo, a video and with no file, at both sizes.

**2.3 Quality in Edit.**
- Files: `src/EnhancePanel.svelte` (`:1063-1090` goes; the row of 2.2 serves Edit),
  `src/App.test.ts`, `e2e/edit-quality.e2e.ts`.
- vitest: the test at `:1042` becomes `is disabled for FLUX.2 klein, without the engine
  feature and for your own model, and its tip says why`.
- Playwright: `Quality is the second row in Edit`; `its tip opens while the segments are
  disabled`.
- Baselines: `edit-quality-mac`, `edit-quality-advanced`, `edit-batch-ready`,
  `edit-batch-running`, `edit-expert-windows`, `recipes-menu-edit`; new `edit-quality-fixed`.
- Manual check: Edit with Qwen and with FLUX.2 klein.

**2.4 The labelled Upscaler row.**
- Files: `src/EnhancePanel.svelte` (`.result-model`, `:846-868`), `src/App.test.ts`, e2e.
- Does: label, tip, the value as a button that still opens the library
  (`aria-label` `Change the upscaler` stays, so existing tests find it).
- vitest: `the Upscaler row names the model and opens the library`.
- Baselines: every baseline with the Result block at 2× to 4×.
- Manual check: the row at Same size (absent), 4×, with Kandinsky ImageSR, with a video model.

**2.5 Picks as a pure module.**
- Files: `src/lib/picks.ts` (new), `src/lib/picks.test.ts` (new).
- Does: `pinsFor(settings, picks)`; `changedPicks(snapshot, settings, plan, picks)`;
  `withoutPick`, `clearedOn(event)`.
- vitest: `a fix pick is laid over the pressed quality's slot only`; `an upscaler pick uses
  this task and content's slot`; `no pick under custom`; `a pick equal to the preset's model
  is not counted`; `a saved pin alone is not counted`; `unticking, a Quality press, Reset and a
  Content change clear what the spec says`.
- Baselines: none. Manual check: none.

**2.6 Picks in the app.**
- Files: `src/App.svelte` (`resolveRecipe`, `applyPreset`, `toggleFix`, `setContent`,
  `useModelForJob`, `applyRecipe`; new `pickFixModel`, `pickUpscaler`, `resetPicks`),
  `src/lib/enhancePanel.ts` (the view's `changedPicks`, the three actions),
  `src/App.test.ts`.
- vitest: the test at `:10526` becomes `an upscaler chosen for this job keeps Quick pressed
  and comes back after Same size`; `a fix ticked after an upscaler pick takes Quick's model,
  not Best's`; `an upscaler pick at 2× keeps 2×`; `pressing Quick again forgets the picks`;
  `nothing is written to preset_pins`; `a recipe's own models hold through a later tick`.
- Baselines: none.
- Manual check: on Quick, library, `Use for this job` on HAT-L, then tick Noise: Quick is
  still pressed and Noise is RealPLKSR Denoise.

**2.7 The changed line, Reset and the mark.**
- Files: `src/EnhancePanel.svelte`, `src/FixList.svelte`, tests, `e2e/enhance-panel.e2e.ts`,
  `e2e/themes.e2e.ts`.
- vitest: `the line counts the picks in the plan`; `Reset removes them and the line`; `the
  marked row carries its hidden text`.
- Playwright: `the changed line and the mark have a contrast of at least 4.5 in every theme`
  (`contrastOnPage`).
- Baselines: new `panel-changed`.
- Manual check: the line in the light, high-contrast and colour-blind themes.

**2.8 The list's options as a pure module.**
- Files: `src/lib/modelPicker.ts` (new), `src/lib/modelPicker.test.ts` (new).
- vitest: `Quick's, Best's, then library order`; `four at most, and the chosen model is
  always among them`; `a too heavy model is disabled, and left out unless chosen`; `lines for
  installed, missing, Labs, heavy and a smaller scale`; `an own file is listed first`.
- Baselines: none. Manual check: none.

**2.9 The list in the fix popover.**
- Files: `src/ModelPicker.svelte` (new), `src/FixList.svelte` (`:657-763`),
  `src/FixList.test.ts`, `e2e/enhance-panel.e2e.ts`.
- vitest: `Noise lists three models and choosing one calls pickFixModel`; `arrow keys move
  focus and choose nothing`; `Colour has no list and reads Open in the library…`; `the
  artifact note stays for NAFNet`.
- Playwright: `the Noise list is inside the window and its footer can be reached at
  interface_scale 1 and 1.25` (beside the Reflections test at `:990`); `All 3 models… opens
  the library on Noise`.
- Baselines: `panel-popover`, `panel-strength`; new `panel-picker-noise`.
- Manual check: at 1024 × 700 and `interface_scale` 1.25, Noise with strength and a missing
  model: names readable, footer reachable.

**2.10 The list on the Upscaler row.**
- Files: `src/EnhancePanel.svelte`, `src/App.test.ts`, `e2e/enhance-panel.e2e.ts`.
- vitest: `the Upscaler list has four models and choosing one calls pickUpscaler`; `with an
  own file it is listed first`. The tests that opened the library through `Change the
  upscaler` use `All 11 models…`.
- Playwright: `the Upscaler list is inside the window at both scales`.
- Baselines: new `panel-picker-upscaler`.
- Manual check: choose LocalSR Photo M, read the cost line, press Quick.

**End of slice 2.** Quality is first, every row shows its model, and a model can be changed at
its row for this job.

### Slice 3: optional, in any order

**3.1 A correct comparison.**
- Files: `src/App.svelte` (`tryOnPhoto`, the B request), `src/PreviewPatch.svelte`,
  `src/PatchBar.svelte`, tests, `e2e/preview-patch.e2e.ts`.
- Does: a comparison opens on the compared step's chip; `Use B` is enabled only when B is done
  for the square's place; B's request for an upscaler carries that model's halo and a Size it
  reaches, as applying it would (the host swaps only the id, `apply_replace`,
  `src-tauri/src/patch_preview.rs:305-327`); with A's model missing the row says so and offers
  the download; after `Use B` or `Keep A` focus returns to where the comparison was opened.
- Tests: `the comparison opens on Noise`; `Use B waits for B`; `B of an upscaler is asked for
  with its own halo`.
- Baselines: `patch-two-models`. Manual check: Noise with two installed models.

**3.2 `Compare` in the list** (needs 3.1 and 2.9): one `Compare` button per installed option
other than the chosen one. Tests: `Compare opens the preview with B and does not change the
row`. Baselines: `panel-picker-noise`.

**3.3 Video: `Preview first frame`.**
- Files: `src/PreviewPane.svelte`, `src/VideoComparison.svelte` (start position and rate as
  props), `src/App.svelte` (`patchAvailable`), tests, a fake-host scenario with a working
  player (from `videoSync`).
- Does: the still first frame in place of the player while the preview is on; on closing the
  player returns paused at the time and rate it had.
- Tests: `no video element while the preview is on, and the frame shows`; `closing returns to
  the same time`. Manual check in the test app with a real clip, which the browser tests
  cannot stand in for.

**3.4 Engine notes.** `FACE_NOTE`, `MASK_NOTE`, `ALPHA_NOTE` in
`src/localsr/worker/patch_preview.py:62-64` say `the preview` in place of `the preview patch`;
`tests/test_patch_preview.py` and `e2e/fake-host.ts:1658` follow.

**3.5 The library's picture labels (4d).** Files: `src/lib/examples.ts`,
`src/ModelExample.svelte`, their tests, `ModelLibrary.test.ts`. Baselines:
`library-example-sizes`, `library-edit-lightning`, `library-reflections`. Manual check before
merging: `After · 40 steps` and `Whole | Detail` are both readable in the 312 px frame at
1024 and 1440; if not, the task is dropped.

## Council

Two reviews of the draft, both by GPT-6.2 Sol, run apart: one against the code (C), one
against the screenshots (V). Neither ran the app. Code claims were checked before accepting;
"verified" names what was read. The visual review named four pictures that were not in its
folder; its findings on the after-job state rest on G3, which was run here, and its remark
that the `07-settings` pictures show the viewer is right (the Settings finding G9 is from the
code).

| # | Finding | Verdict | Reason |
| --- | --- | --- | --- |
| C1 | One lifecycle: result-view switches, saved pairs, loading and the Compare tab can hide the frame while the preview counts as on; cancel and release are separate; preference writes can cross | Accept | Verified: `patchVisible` has twelve conditions (`PreviewPane.svelte:462-476`), `setPreference` awaits then writes the snapshot (`App.svelte:3196-3216`). Now `openPatch`/`closePatch`, the write queue, and the bar that shows whenever the preview is on. |
| C2 | A pick must not become a pin; `pinPreset` changes Size and re-resolves; Reset was unclear for hidden slots and recipes | Accept | Verified: `pinPreset` calls `resolveRecipe({ quality })` without `keepScale` (`:2791-2800`), so 2× would jump to 4×. D7 is now a session pick; saved pins and their buttons are untouched; recipes seed picks. |
| C3 | The picker's Compare can show nothing (A missing, Original pressed), and B is previewed with A's size and halo | Accept | Verified: `apply_replace` swaps only ids. Compare stays in the library for slices 1 and 2; task 3.1 fixes the comparison, 3.2 adds the entry point. |
| C4 | Opening at 400 % leaves nowhere to click; `zoom = 1` is Fit; the ceiling stops short of result pixels | Accept | Verified: `zoomLimits` (`viewport.ts:35-55`), max is twice the source pixels for a large photo. D10, a click anywhere places, `openingZoom` is tested with real sizes, the zoom button names what it reaches. The navigator is under Later. |
| C5 | Old pictures under new chips; rejected requests only in the console; `Update by itself` overpromises; keep a stored Off; qualify the pixel promise | Accept with change | Verified: `patchChips` by index, `.catch(console.error)`, the fidelity test is a 200 px CPU fixture within one level (`tests/test_patch_preview.py:291-326`). Keys on plan entries, `Out of date`, the failed state, the reworded tip and description. A stored `off` becomes `manual` rather than staying a hidden third value, because the host refuses every request under `off` and the preview no longer opens unasked. |
| C6 | Be honest about what Quality changes; keep Edit's reason reachable; drop D9 | Accept | Verified: `resolveRecipe` returns a video to `frame_by_frame`; `presetDownload` skips fixes under a temporal engine. New tip and titles; D9 is out. |
| C7 | Six rich options crowd the popover; keep special routes; defer times | Accept | Four options, name and use first, no times, one-model fixes without a list, special models through the library. On the time itself: the helper's native-scale megapixels are right for LocalSR, since a model always runs at its own scale, but the number stays in the library for now. |
| C8 | Arrow keys had two meanings in the bar; `radioGroupKeydown` clicks; scope `P` and Esc | Accept | Verified: `buttons[nextIndex].click()` (`:3266-3267`); Popover and HelpTip call `preventDefault` on Esc. `Show square` owns the arrows, the list is a menu that chooses on Space or Enter, `P` has `M`'s scope. |
| C9 | The video still needs a way back to the playhead; a return path at 1024 px; the panel is 340 px | Accept with change | Verified: `.workspace` is `276px minmax(380px, 1fr) 340px`. Video leaves slices 1 and 2 and returns as task 3.3 with the position kept. `Back to Noise` is in task 1.7. |
| C10 | Extra copy and controls strain the bar; one set of step controls; no radio for one model | Accept | The head's result controls hide while the preview is on; short status texts; `✕` fixed; contrast and reachability are manual checks of 1.3 and 2.9. |
| C11 | Milestones turned tests red before their updates; missing files in the lists | Accept | Verified: `App.test.ts:1042`, `:10526`, `:11435`, `:15300` and the patch tests that start from a saved "on". Every task now carries the tests it breaks; `ModelExample.svelte` is in 3.5. |
| V1 | The first click can hide the square's border; hide the result controls; a label when the frame is clipped | Accept with change | D10 and `Inside the square`. Not taken: Lightroom's side-by-side as the model for flipping; LocalSR flips in place by an earlier decision. |
| V2 | A trial silently becomes a default; Reset and the count disagree after unticking | Accept | D7: a pick ends when its fix is unticked, a Quality press reapplies the preset, the count and Reset cover the same rows. |
| V3 | At 1024 px the preview needs a way back to the row that opened it | Accept | `Back to Noise` on the Viewer page; focus returns to the opener on closing. |
| V4 | Start with the current model and two or three alternatives, use case first | Accept | Part 3. |
| V5 | One meaning per gesture; arrows for the bar's own controls; comparison apart from choosing | Accept | D3; no hold on the square; `M` and the `Original` chip stay. |
| V6 | Close control in a fixed place; `Out of date` also while updating; name the blocker; keep the panel's empty-plan line | Accept | Bar states and copy. |
| V7 | The top row promises more than the catalog delivers | Accept | The tip says which fixes have one model; titles lose outcome words. |
| V8 | A comparison is worth keeping only if both sides are comparable | Accept | Task 3.1. |
| V9 | Say what a video preview can show; keep the playhead; do not promise Kandinsky's pixels | Accept | Task 3.3 and the tip. |
| V10 | The first slice was too large and its tests came last; test late answers | Accept | The slices above; `describe('lifecycle')` in task 1.1. |
| D1, D2, D5, D6 | Agreed by both | Kept | |
| D3 | Both: one meaning for a click, drop the hold | Accept | |
| D4 | C: keep a stored Off. V: a stored `off` on manual behaviour at least | Accept V's | See C5. Listed under Decide on Friday. |
| D7 | Both disagree with implicit saving | Accept | See C2. |
| D8 | Both: a smaller first list | Accept | |
| D9 | Both: not for 0.7.0 | Accept | |
| D10 (4a to 4d) | Both: defer 4a until measured, 4b after the notice question, 4c is host work, 4d if readable | Accept | Decide on Friday; 4d is task 3.5 with a check. |

## Evidence

Probe scripts and screenshots of today's behaviour, made against the fake host at `1e1ace04`.
The folder is a session scratch folder and may be cleared.

- `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/patch.probe.ts`, `result.probe.ts`, `video.probe.ts`
- `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/shots/c1440-10-done.png` (G3: pressed, nothing shown)
- `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/shots/c1440-10-click2.png` (G3 and M6)
- `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/shots/c1440-02-second-photo.png` (G4, G5)
- `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/shots/c1440-06-zoomed.png` (M3)
- `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/shots/c1440-20-video.png` (G8)
- `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/shots/c1024-06-many-chips.png` (M8: the Viewer page at 1024)
- The reviews: `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/council-sol-answer.md` and `/private/tmp/claude-501/-Users-hermesheiniger/48c10784-2af0-4210-9aee-84b4896e39ec/scratchpad/work/070/gui/council-sol-visual-answer.md`

Not run: the real test app. The after-job state and the video state (G3, G8) are to be looked
at there in the manual checks of tasks 1.1 and 1.4.

## Later

- Times on Quick and Best (D9), and times in the model list.
- A navigator box for placing the square at deep zoom, as in Gigapixel.
- Dragging the square itself.
- A higher zoom ceiling while the preview is on, so a 4× result can be seen pixel for pixel on
  a large photo.
- A button in the list that keeps a pick for good (today: the library).
- An inline list for the edit model; a preview of an Edit; choosing a video's frame.
- Reflections' size as part of Quality, once Small and Medium measure differently.

## What may not work as drawn

- **A click that was meant as nothing.** Every click on the photo now moves the square. If
  that proves too easy to do by accident, the click needs the square to be in view first, and
  `Show square` covers the other case.
- **Picks and the saved settings.** A pick changes `fix_stages` and `selected_model_id`, which
  are saved, while the pick itself is not. After a restart the resolver runs
  (`normalizeLoadedSettings`) and the preset's models are back. If a path at start keeps the
  saved ids without resolving, the changed line would show a change with no pick behind it;
  task 2.6 has to test a restart.
- **`changedPicks` against the host's plan.** The line compares the plan's models with what
  the preset chooses in the window. The two resolvers are kept equal by
  `jobPlanParity.test.ts`; if they ever differ, the line would count a change nobody made.
- **Hiding the result controls.** With the preview on, Split and Enhanced are reachable only
  from the View menu, which closes the preview. If people miss the switch, it stays visible
  and a click on it closes the preview.
- **The wrapped bar at 1024 px** with nine steps, a comparison and `Back to …` is three rows
  (about 90 px of a 487 px canvas). If that covers too much, the chips scroll sideways in one
  row.
- **Kandinsky ImageSR in the square.** Its region test uses a stub. If the real square differs
  visibly from the job, its chip gets a `title` that says so.
- **The four-model cap** hides seven upscalers behind one more click. If the library is opened
  from the list most of the time, the cap goes to six.

## Open questions

1. The four rows of "Decide on Friday".
2. Whether the real test app shows G3 and G8 as the fake host does.
3. Whether a pick should also end when another photo is selected. The spec keeps it, so the
   same choice can be checked on the next photo.
