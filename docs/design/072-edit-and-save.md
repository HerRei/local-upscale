# Edit with a mask and references, names for results, Save as

Build spec for LocalSR 0.7.2, on `w/072-ux`. Line numbers refer to `0ce5b01e`; every reference
also names its function or its text. Paths are relative to `desktop/` unless they start with
`docs/`, `src/localsr/` or `tests/`. Layout notation as in `enhance-panel.md`: 340 px, 16 px
padding.

This answers issue #227 (two or more reference images in Edit, a mask for the prompt edit, a
file-name pattern, Save as after a run) and decides #223 for this release.

Mockups are in `docs/design/072-edit-and-save/`, dark and light. They are screenshots of the
running window (fake host) with the proposed markup and CSS put in, so sizes, fonts and colours
are the app's own. The edited sky in `06` is an illustration made by hand, not a model result.
The photos in them are by Hermes Reisner and are not under the repository's licence: all rights
reserved (`LICENSE-EXCEPTIONS`).

| File | Shows |
| --- | --- |
| `01-edit-composer-*.png` | Edit at rest: the prompt field with its two tools |
| `02-edit-reference-*.png` | One reference added; the photo is image 1 |
| `03-edit-paint-mask-*.png` | Painting the mask with the paint bar the app already has |
| `04-edit-mask-shown-*.png` | Pointer on `Painted area`: the mask shows on the photo |
| `05-edit-running-*.png` | While the edit runs |
| `06-edit-result-save-as-*.png` | A masked result, `Save as…` and the note a saved copy leaves |
| `07-name-output-sheet-*.png` | The name editor in the Output sheet |
| `08-name-edit-advanced-*.png` | The same card in Edit's Advanced |
| `09-composer-states-*.png` | Every state of the composer, at 2× |
| `10-name-states-*.png` | Every state of the name row, at 2× |
| `11-result-actions-*.png` | The status bar at 1440 px and at the smallest window, 880 px |

---

## Scope for 0.7.2

| | Item | In 0.7.2 | Why |
| --- | --- | --- | --- |
| a | Reference images in Edit | Yes | `sd-cli` takes `-r` more than once and the engine passes one today (`src/localsr/core/image_edit.py:682`). The window part is one shelf. Each model says how many it takes, so a family nobody has measured yet shows the tool switched off instead of failing. |
| b | Mask for the prompt edit | Yes | The paint bar, the strokes kept per photo and step, and the soft-edged area mask exist (`src/PaintBar.svelte`, `set_step_strokes`, `draw_area_mask` in `src-tauri/src/repair_mask.rs:401`). The engine already cuts a window, fills it and puts it back in `src/localsr/core/remove_generative.py`. |
| c | File-name pattern | Yes | The host builds every name in one place (`output_ending`, `unique_output_path_tagged`, `edit_output_path` in `src-tauri/src/commands.rs:9852-10008`). `Automatic` keeps today's names byte for byte, so nobody's files change unless they ask. |
| d | Save as | Yes | One host command, one button, one menu entry. |
| e | #223, AppImage update data and `.zsync` | No, next release | No window work. The `.zsync` has to be made from the AppImage as uploaded and tried with a real AppImage updater against a published release, and that cannot be checked before 0.7.2 is out. 0.7.2 holds fixes people are waiting for. |

If time runs short, cut in this order: dropping files onto the composer (the button stays), the
mask shown on hover and the clipped shimmer, references for families other than Qwen, all
references. The mask, the name and Save as stay.

Each part ships on its own. Two engine features switch the Edit tools on (`edit_mask`,
`edit_references`); without them the composer is today's prompt field.

---

## Part 1: The Edit composer

### What other apps do, and what is taken from them

- **Photoshop Generative Fill:** the selection is made on the picture, and the prompt and the
  reference image sit together in one bar. Taken: the mask is painted on the photo, and the
  references sit with the prompt, not in a settings list.
- **Lightroom Generative Remove:** one brush, and the painted overlay tells you what will change.
  Taken: one brush for the whole app, and the mask can be seen again after painting.
- **Krita AI Diffusion:** references are a list under the prompt, each with a thumbnail and a
  remove button. Taken: thumbnails with a remove button; not taken: a row per image with its own
  sliders, which is too heavy for a 340 px panel.
- **Chat composers (the place most people have attached an image to a prompt):** the images sit
  inside the text field, the add button at its foot. Taken as the main shape.

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Shape | The prompt field becomes a **composer**: one bordered field holding the prompt, a shelf of images and a foot with two tools. New component `EditComposer.svelte`. | The prompt, the place it applies and the images it talks about are one request. Three separate rows under the field would read as three settings; one field reads as one thing to fill in. Nothing new appears outside the field: the head row and the Lightning row stay as they are. |
| At rest | Only the foot is added: `Paint mask…` on the left, `Reference` on the right, as quiet text tools (no border, secondary colour). The shelf is absent. | Most edits are a prompt only. Someone who never uses a mask or a reference gets one 32 px line inside the field they already have. |
| Mask | Painted on the photo with the paint bar the app has (`PaintBar.svelte`, `MaskPaint.svelte`), through the existing area target with step `edit`. | One brush everywhere: the same keys, the same Undo, the same Invert as an area in Clean up. A second painting tool for Edit would have to be learned and kept in step. |
| Mask wording | `Paint mask…`, then `Painted area` with the ring mark, as Clean up says it (`FixList.svelte:1475`, `1486`; `.area-mark` in `styles.css:2906`). The button that changes it is the words `Painted area`, not `Edit…`. | Same words for the same thing. `Edit…` beside `Edit selected` in the Edit task would be read as starting the edit. |
| Mask result | Only the painted part changes. The result is the photo at its own size; outside the mask it is the original, pixel for pixel. | Otherwise "only this part" is not true: a whole-photo edit comes back at the Edit size (512 to 1024 px), so everything would change. This is what makes the mask worth having in an upscaler. |
| Seeing the mask later | With the pointer or the keyboard focus on `Painted area`, the photo shows the paint. After `Done` it stays for about a second and fades. | A mask that can only be seen by opening the paint bar is hidden state. Photoshop keeps the selection outline; here the tint returns on demand and the photo stays clean while writing the prompt. |
| References | 44 px tiles on a shelf inside the field, under the text. The shelf opens with the first reference. | The tiles are what the prompt refers to, so they sit next to the words. Under the text and above the add tool, a new tile appears right above the button that was pressed and the text does not jump. |
| Numbers | The first tile is the photo itself, badge 1, without a remove button, set off by a hairline. References are 2, 3, 4. | Edit models call the pictures "image 1", "image 2". With the photo on the shelf nobody has to be told that the first reference is image 2. The tile costs nothing at rest, because the shelf is closed then. |
| How many | The model decides (`max_references` in the catalog). While one more fits, a dashed place with a plus stands after the last tile. When all are used, the place is gone and `Reference` is off. No counter. | A free place shows "one more fits" without a number to read. "1 of 2" beside tiles numbered 1 and 2 reads as "image 1 of 2". |
| Too many after a model change | The extra tiles stay, hatched and greyed with an amber edge, and one line in the field says `This model takes 2 references.` with `Remove image 4`. Start is off. | Dropping them silently would lose what the user chose, and a prompt that says "image 4" would then point at nothing. |
| A model that takes none | `Reference` stays, switched off, and its tooltip names the reason. | The tool does not come and go when the model changes, and the user learns that another model can do it. |
| Dropping files | With files dragged over the window in Edit, the shelf opens with the dashed place and `Drop to add as image 2`. Dropped on the composer they become references; anywhere else they become inputs as today. | This is the "drop box" #227 asks for, without a box on screen the rest of the time. |
| Prompt height | The field grows with the text, from 4 lines to 12, then scrolls. The resize grip goes. | A grip in the middle of the composer, above the shelf, looks broken. Growing fields are what composers do. |
| Help | One `?` after `What to change`, as `Task ?` has. No visible sentences. | House rule. |
| Examples | A `Reference` group appears in Examples when the model takes references. | The quickest way to learn "from image 2" is a prompt that says it. |

### Layout

At rest (`01`, and "At rest" in `09`). The head row is unchanged apart from the `?`.

```text
  WHAT TO CHANGE ?                                     [Examples v]
  +------------------------------------------------------------+
  | Replace the background with a sunset beach. Keep the      |   <textarea.edit-prompt>, 4 lines,
  | person and their clothing unchanged.                      |   placeholder as today
  |                                                            |
  |                                                            |
  +------------------------------------------------------------+   1 px var(--border)
  | [/ Paint mask…]                              [+ Reference] |   .composer-foot, 32 px
  +------------------------------------------------------------+
  Lightning ?  4 steps                                    (o=)     unchanged row
```

With a mask and one reference (`04`, "Mask and a reference" in `09`):

```text
  +------------------------------------------------------------+
  | Replace the sky with the evening sky from image 2. Keep   |
  | the cliffs and the sea unchanged.                         |
  |                                                            |
  |                                                            |
  | [1 ##] | [2 ##] [ + ]                                      |   .composer-shelf: 44 px tiles,
  +------------------------------------------------------------+   6 px apart, 10 px side padding
  | [o Painted area] [x]                         [+ Reference] |
  +------------------------------------------------------------+
```

- `[1 ##]` is the photo: its thumbnail (`MediaItem.preview_data_url`), `.slot-number` badge 1 at
  the top left, no remove button. With several photos selected for the run it has a stacked edge
  ("Several photos selected" in `09`).
- `|` is a 1 px rule, 28 px high.
- `[2 ##]` is a reference: thumbnail, badge, and a remove button (18 px, top right) that shows
  with the pointer on the tile or the focus on the button, and always on a touch screen.
- `[ + ]` is the free place: dashed, 44 px, pointer only (the keyboard uses `Reference`).

Too many (`09`), an unreadable file (`09`) and a drop (`09`):

```text
  | [1 ##] | [2 ##] [3 ##] [4 //]                              |   tile 4: greyed, hatched, amber edge
  | This model takes 2 references.             Remove image 4  |   .composer-note
  +------------------------------------------------------------+
  | [/ Paint mask…]                              [+ Reference] |   Reference off

  | [1 ##] | [2 ##] [3 /!\]                                    |   tile 3: warning sign, amber edge
  | Image 3 could not be read.                      Remove it  |

  +============================================================+   border var(--accent)
  | [1 ##] | [ + ]  Drop to add as image 2                     |   place: accent dashes and tint
```

Painting (`03`). The canvas and the bar are today's; the tool in the composer is pressed.

```text
  [Paint|Erase]  ---o--- 80 px   Undo  Clear  Invert   ?  [Done]      toolbar "Edit: area"
  ...photo with the paint in var(--mask-tint)...

  | [/ Paint mask…]*                             [+ Reference] |   * aria-pressed, var(--control-active)
```

### States

| State | Shelf | Left tool | Right tool | Start |
| --- | --- | --- | --- | --- |
| Engine without `edit_mask` and `edit_references` | none | none | none | as today; the composer has no foot |
| At rest | closed | `Paint mask…` | `Reference` | as today |
| No photo open | closed | `Paint mask…` off, tooltip `Open a photo first.` | `Reference` | as today |
| Painting | as it was | `Paint mask…` pressed | as it was | allowed: the paint is saved first, then the edit starts |
| Mask painted | as it was | `Painted area` with ring, and a clear button | as it was | allowed |
| References, room left | photo, rule, tiles, free place | as it was | `Reference` | allowed |
| References, all places used | photo, rule, tiles | as it was | `Reference` off, tooltip names the limit | allowed |
| A reference loading | its tile shimmers | as it was | as it was | off: `A reference is still loading.` |
| A reference unreadable | its tile shows a warning sign; note with `Remove it` | as it was | as it was | off: `Image 3 could not be read. Remove it first.` |
| Too many for the model | extra tiles hatched; note with the fix | as it was | off | off: `This model takes 2 references. Remove one first.` |
| Model takes none, none added | closed | as it was | `Reference` off, tooltip `… takes no reference images.` | allowed |
| Model takes none, some added | all hatched; note `This model takes no references.` with `Remove them` | as it was | off | off |
| Files dragged over the window | open, dashed place and hint (only if a place is free) | as it was | as it was | as it was |
| Edit running or queued | tiles without remove buttons, no free place | off | off | as today (`Cancel`) |
| Your own edit model | as "takes none" | `Paint mask…` works | off, tooltip `Your own model takes no reference images.` | as today |

The prompt stays editable while an edit runs, as today (the `<textarea>` at
`EnhancePanel.svelte:1282-1289` has no `disabled`).

### Copy

| Where | Text |
| --- | --- |
| Left tool | `Paint mask…` · tooltip `Paint where the edit applies` · while painting `Finish painting · Esc` |
| Left tool, painted | `Painted area` · tooltip `Change the mask` |
| Clear button | accessible name `Clear the mask` · tooltip `Clear the mask: the edit covers the whole photo again` |
| Right tool | `Reference` (plus sign before it) · accessible name `Add reference image` · tooltip `Add a reference image` |
| Right tool, full | tooltip `Qwen Image Edit 2511 takes 2 references.` (the model's name and number; `1 reference`) |
| Right tool, none | tooltip `Mage-Flow-Edit-Turbo takes no reference images.` |
| Shelf | accessible name `Images for this edit` |
| Photo tile | tooltip `image 1 · the photo being edited` · several photos: `image 1 · each selected photo in turn` |
| Reference tile | tooltip `image 2 · Evening sky.jpg · 1500 × 1000` · image alt `image 2, Evening sky.jpg` |
| Remove button | accessible name `Remove image 2, Evening sky.jpg` · tooltip `Remove` |
| Free place | tooltip `Add image 3` |
| Drop hint | `Drop to add as image 2` · several files: `Drop to add 2 references` |
| Note, too many | `This model takes 2 references.` / `… takes 1 reference.` / `… takes no references.` with `Remove image 4` / `Remove the extra 2` / `Remove them` |
| Note, unreadable | `Image 3 could not be read.` with `Remove it`; the tile's tooltip is the host's reason |
| Start tooltip | `This model takes 2 references. Remove one first.` · `Image 3 could not be read. Remove it first.` · `A reference is still loading.` |
| Paint bar | toolbar name `Edit: area` (from `targetName`, `lib/maskPaint.ts`) |
| Paint bar `?` | `Paint where the edit applies, with a soft edge. Everything left unpainted stays exactly as it is. With no paint the edit covers the whole photo. B paints, E erases, [ and ] resize the brush, and holding M hides paint.` |
| Status line, masked | `1600 × 1000 → 1600 × 1000 · edited · RTX 3060` (the output size is the photo's) |
| Outputs row tooltip | after the prompt, a line `Mask`, `2 references` or `Mask · 2 references` |

The `?` after `What to change` (`HelpTip`, label `What to change`), paragraphs in this order:

1. Always: `Say what should change, in plain words. Examples has prompts to start from.`
2. With `edit_mask`: `Paint mask… limits the edit to the part you paint. The rest of the photo
   stays exactly as it is, at its full size. Without a mask the edit covers the whole photo, at
   the Edit size.`
3. With `edit_references`, model takes some: `Reference adds an image the edit can take things
   from, like a sky, a jacket or a look. The photo is image 1 and the references are image 2 and
   up: name them like that in the prompt. Qwen Image Edit 2511 takes 2.`
4. With `edit_references`, model takes none: `Mage-Flow-Edit-Turbo takes no reference images.
   Qwen Image Edit 2511 and FLUX.2 klein 4B do.` (the families whose `max_references` is above 0)
5. With either: `With several photos selected, each uses its own mask and all use the same
   references.`

Examples, new group `Reference` (`PROMPT_CATEGORIES` and `PROMPT_EXAMPLES` in
`src/lib/promptExamples.ts`), listed only when the engine has `edit_references` and the model
takes at least one, and first when a reference is attached. Try each on Qwen and FLUX.2 klein
before shipping and reword what does not work:

| Title | Prompt |
| --- | --- |
| Sky from image 2 | `Replace the sky with the sky from image 2. Keep everything below the horizon unchanged.` |
| Wear it | `Dress [the person] in [the jacket] from image 2. Keep the face, the pose and the background unchanged.` |
| Place an object | `Put [the lamp] from image 2 on [the table]. Match the light and the shadows of the photo.` |
| Borrow the look | `Give the photo the colours and the mood of image 2. Keep what is in the photo unchanged.` |

### Behaviour

**Mask**

1. `Paint mask…` calls `paintArea('edit', 'Edit')` (`App.svelte:6825`). Painting is closed in
   Edit today and has to be opened for this one target:
   - `repairFacts.open` (`App.svelte:6715`) is true only for `upscale` and `denoise`. Add
     `editMaskOpen = Boolean(selectedImage) && settings.task === 'edit' && features include
     'edit_mask'`, and let `paint()` (`App.svelte:6796-6811`, the early `return` on
     `!repairFacts.open`) pass when the target's step is `edit` and `editMaskOpen`.
   - `paintTicked` (`App.svelte:6722-6727`) asks for a ticked row. The step `edit` counts as
     ticked while the task is Edit.
   - The rule that ends painting (`App.svelte:6788-6790`) uses the two values above, so leaving
     Edit, a running job or closing the photo ends it as for any target.
2. Brush: the first size is the larger one Text uses (`defaultBrushSize`, `lib/maskPaint.ts:203`:
   `Math.min(limits.max, limits.first * 4)`), because a mask covers a region, not a scratch.
3. `Done` and Esc end painting and put the focus on the left tool
   (`endPainting(true)`, `App.svelte:7061-7075`: add `.composer-tool[data-paints="edit"]` to the
   elements it looks for).
4. The tool reads `Painted area` when `selectedImage.step_areas?.edit > 0`
   (`MediaItem.step_areas`, `lib/types.ts:284`). The mask belongs to the photo, as every area
   does; another photo shows its own state.
5. The clear button calls `clearArea('edit')` (`App.svelte:6830-6848`).
6. Start while the bar is open: `start()` sends the paint before the edit. Today only the other
   tasks do (`await savePaints()` at `App.svelte:7133`); the Edit branch at `App.svelte:7113-7116`
   needs the same line before `startEdit`.
7. Showing the mask: with the pointer or the focus on `Painted area`, the window loads the
   strokes (`loadPaint`, already used by `paint()`) and `PreviewPane` draws them with `MaskPaint`
   in a read-only mode (new prop `readonly`: no listeners on the well, no brush ring). After
   `Done` the layer stays 900 ms.
8. Result: the status line, the viewer chip and the Outputs row give the photo's own size for a
   masked edit (`outputDimensions`, `App.svelte:2039-2041`; `detail()` in
   `OutputsList.svelte:63-67` when `ResultSummary.masked`).
9. While an edit runs on a masked photo, the shimmer (`.edit-sweep`, `PreviewPane.svelte:2592`)
   is clipped to the box around the paint (`clip-path: inset(...)` from the strokes' bounds; an
   inverted mask is not clipped).

**References**

1. The references belong to the prompt, not to a photo: one list for the session, kept by the
   host, shown in every photo, used for every photo of a batch, gone when LocalSR quits (as the
   prompt is, `let editPrompt = ''` at `App.svelte:301`). They are not part of a recipe.
2. `Reference` and the free place call `choose_edit_references`. The host opens the file dialog
   (several files allowed), takes as many as there are places, and the snapshot brings the tiles.
3. A drop: `listenForFileDrops` (`lib/api.ts:647-662`) passes the position and the paths of
   `enter`, `over` and `drop` on. `App.svelte` (`2861-2866`, `addDroppedMedia` at `4734`) decides:
   in Edit, with a free place, and the point inside the composer
   (`document.elementFromPoint(x / devicePixelRatio, y / devicePixelRatio)`), the paths go to
   `add_edit_references`; otherwise to `addMedia` as today. While files hover over the window the
   composer gets `dropCount`, and `dropping` while the point is inside it.
4. Numbers follow the order: reference *i* is image *i* + 2. Removing one renumbers the rest.
5. Remove: `remove_edit_references([id])`; the focus goes to the next tile's remove button, or
   to `Reference` when it was the last.
6. The limit is `editModel.max_references ?? 0`; your own model has 0.
7. Start sends `reference_ids` in order (`makeEditInput`, `App.svelte:7149-7174`), and the time
   estimate asks with the same ids (`api.estimateEdit`, `lib/api.ts:586`).
8. The three Start reasons are a value of their own, `editReferenceReason`. It joins
   `tailBlockReason` (`App.svelte:2692-2699`, the Start button's tooltip) after
   `editBlockReason`, and `editReady` (`App.svelte:1100-1106`). It does not join
   `editBlockReason` itself, because the panel prints that one as a note
   (`EnhancePanel.svelte:2271-2280`) and the composer already says it.
9. While a job is in flight the tools are off and the tiles have no remove button
   (`settingsLocked`). The host refuses paint then anyway (`"Marks can be changed when the queue
   is done."`, `set_step_strokes_checked`, `src-tauri/src/commands.rs:1280-1323`).

**Motion.** All of it is off under `prefers-reduced-motion: reduce`, as in the blocks at
`styles.css:341` and after.

| What | Motion |
| --- | --- |
| Shelf opens or closes | height and opacity, 160 ms ease-out |
| A tile arrives | opacity 0 to 1 and scale 0.94 to 1, 140 ms ease-out; while it loads, the shimmer of `ref-load` |
| Remove button | opacity, 100 ms ease-out |
| Composer border on a drop | `border-color`, 120 ms |
| Mask shown on hover | opacity, 100 ms in; 160 ms out after 900 ms |

### Keyboard and accessibility

- Tab order: `Examples`, the prompt, the remove buttons in order, `Paint mask…` (or
  `Painted area`, then the clear button), `Reference`, then `Lightning`.
- The prompt takes no new keys. The paint keys (B, E, [, ], M, Esc, Undo) are ignored while the
  focus is in the prompt, as today (`PreviewPane.svelte:1907-1960`), so a prompt can be typed
  with the bar open.
- Remove buttons also answer Delete and Backspace.
- The shelf is a list (`<ul aria-label="Images for this edit">`, a `<li>` per tile). The free
  place is `aria-hidden` with `tabindex="-1"`.
- `Paint mask…` has `aria-pressed` while painting. The note is `role="status"`.
- Nothing is told by colour alone: a painted mask is the ring and the words, an extra tile is
  hatched and greyed and the line says which, an unreadable one has the warning sign, a drop has
  the dashed place and the hint.
- Light and dark are rendered (`09`, both files). The CSS uses existing tokens only, so the
  high-contrast palettes apply to it; they are not rendered here. The foot fits on one line at
  interface size 125 % ("Interface size 125 %" in `09`).
- Below 1280 px the panes are pages: `Paint mask…` shows the Preview page (`page = 'preview'` in
  `paint()`), `Done` returns the focus to the tool as for an area in Clean up.

### What the window needs from the host and the engine

All names are proposals; "to verify" marks what the backend has to measure or decide.

| Need | Detail |
| --- | --- |
| Feature `edit_mask` | In `snapshot.engine.features` when host and engine can run a masked edit (as `step_areas` is put there, `src-tauri/src/commands.rs:2637`). |
| Strokes for step `edit` | `get_step_strokes(media_id, 'edit')` and `set_step_strokes(media_id, 'edit', strokes)` work (`lib/api.ts:182-189`). Today the host answers `edit keeps no paint`: `keeps_paint` follows `supports_mask`, which is `false` for `edit` in `src-tauri/resources/steps.json`. **To verify:** that giving `edit` a mask there does not make an Area row or a mask argument appear anywhere else (`takesArea`, `lib/maskPaint.ts:28-39`, reads the same field). |
| `MediaItem.step_areas.edit` | The stroke count, as for other steps (`database.rs:531`), 0 or absent when the paint covers nothing. |
| Masked run | `start_edit` needs no new field: the host uses the photo's `edit` strokes when it has any. Per photo in a batch. **To verify:** that it works with every edit model, your own included, since the mask is applied around the model and not by it. |
| Masked result | The photo's own pixel size; outside the soft-edged mask the original's pixels. **To verify:** how the inside is made. Recommended: the engine edits a window around the mask at the Edit size and puts it back, as `remove_generative.py` does. If the inside is then softer than the rest when the mask is much larger than the Edit size, the panel shows one `inline-warning` among the Edit notes (`EnhancePanel.svelte:2271-2299`): `The mask is larger than the edit size, so the edited part comes out softer than the rest. A larger Edit size keeps it sharper.` The window can work the ratio out itself from the strokes' bounds and the Edit size (`estimate_edit` returns seconds only, `lib/api.ts:586`); the backend names the margin of the window and the ratio from which the note shows. |
| `ResultSummary.masked: boolean` | For the Outputs row (`src-tauri/src/results.rs:103-151`, `lib/types.ts:1202`). |
| Feature `edit_references` | In `snapshot.engine.features` when host and engine can pass references. |
| `EditModel.max_references: number` | From the catalog (`src/localsr/core/edit_catalog.json`), per family; 0 or absent means none. **To verify, per family:** the number, the memory and time each reference adds, and that Lightning still follows them. Starting points from what the hosted versions of these models document, not measured here: Qwen Image Edit 2511 two (three images in all), FLUX.2 klein 4B three, the others 0 until measured. |
| `snapshot.edit.references: EditReference[]` | `{ id, name, width, height, preview_data_url, status: 'pending' \| 'ready' \| 'failed', error }`, in order. The session's list; not saved. |
| `choose_edit_references()` | Opens the file dialog for photos the app reads, several allowed; adds up to the largest `max_references` in the catalog; returns nothing. |
| `add_edit_references(paths: string[])` | For drops. Checks each path as `add_media` does; adds what fits; returns `{ added, skipped }`. |
| `remove_edit_references(ids: string[])` | |
| `StartEditInput.reference_ids: string[]` | `lib/types.ts:159`, `src-tauri/src/editing.rs:228`. The host refuses more than the model takes, one that is not `ready`, and a file that is gone, with a sentence for the `Could not start the edit` dialog, for example `Evening sky.jpg is no longer where it was. Remove it or add it again.` |
| `estimate_edit` | Takes `reference_ids`, so the memory lines and the time count them. |
| Engine | Each reference is read like the photo (orientation applied, sRGB), scaled to the Edit size, and passed as a further `-r` after the photo, in order. **To verify:** that "image 2" in the prompt reaches the second `-r` on Qwen and on FLUX.2 klein (upstream has `--increase-ref-index` for this), and how a masked run passes them (the window as image 1, references whole). |
| `ResultSummary.references: number` | For the Outputs row tooltip. |
| Drop position | Tauri's drag-and-drop event carries a physical position on `enter`, `over` and `drop`. **To verify on macOS, Windows and Linux** that it is relative to the web view. If it is not reliable on a system, drops there all go to Inputs and the button stays the way in. |

---

## Part 2: The name of a result

### What other apps do, and what is taken from them

- **Lightroom Classic's Filename Template Editor and Capture One:** a field of text and parts,
  buttons that insert a part, and an example line that shows the name with real values. Taken
  whole: the example line is the feature.
- **Topaz:** parts such as the model and the scale are switched on and off, with a preview.
  Taken: each part is a button that shows whether it is in the name.
- **macOS Save panel:** "Save As" and "Where" stand together. Taken: the name sits with the
  folder, as one statement of where a result lands.

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Where | The `Save to` card grows a second row, `Name`, and the two become one card: where a result lands. New component `SaveDestination.svelte`, used in the two places `SaveToField` is today (`OutputSheet.svelte:429`, `AdvancedSettings.svelte:208`). | The folder and the name are the two halves of one path. A text field beside the folder card would be a different kind of control on the same subject; a second row in the same grammar (small label, `?`, value, bold action) looks as if it had always been there. |
| What the row shows | The name the open photo would get with the settings as they are, for example `Cliffs_upscaled_4x.png`, worked out by the host. Also in Automatic. | Today nobody can know the name before the run. Showing it is useful even to someone who never changes it, and it makes every change to the pattern visible at once. |
| Changing it | `Change…` opens an editor inside the card: the pattern as text, a row of part buttons, the example line, and `Automatic`. `Done` closes it. | The Output sheet is a `Popover`, and opening a second one closes the first (`closeActive` in `Popover.svelte`). An editor in place needs no second layer. |
| The pattern | Plain text with parts in braces: `{name}_{scale}_{model}_{date}`. | It is what #227 wrote, it can be typed, pasted and shared, and it works the same in three web views. Pills inside the field are in "Later". |
| The parts | Six: `Name`, `Task`, `Scale`, `Model`, `Date`, `Seed`. Each is a button that is pressed when the part is in the pattern; pressing adds it at the caret, pressing again takes it out. | Switching a part on is the Topaz way and needs no syntax. Six fit on one row at 340 px (`10`). |
| Automatic | An empty pattern. Names are exactly today's. `Automatic` in the editor clears the pattern. | Nobody's files change by updating, and tools that look for `_upscaled_4x` keep working. |
| Never replace | A name that is taken gets `_1`, `_2`, as today. No counter part. | The promise in the `Save to` tip ("existing files are never replaced") holds for every pattern, including one without `{name}`. |
| One pattern | For photos, videos and edits alike. A part without a value for a run is left out, with one separator. | One thing to set. `{seed}` in an upscale simply is not there. |
| Long names when closed | The row shows the name on one line with the middle shortened and the ending kept (`FileName.svelte`, as the Inputs list does). | The extension and the last part stay readable; the card keeps its height. |

### Layout

Closed (`10`, "Automatic" and "Closed again"):

```text
  +------------------------------------------------------------+
  | Save to ?                                          Choose… |   SaveToField, unchanged inside
  | /Users/you/Pictures/LocalSR                                |
  +------------------------------------------------------------+   1 px var(--border)
  | Name ?  Custom                                     Change… |   "Custom" only with a pattern
  | Cliffs_4x_localsr-quick-x4-v1_…26-12-08.png                |   <FileName>, var(--text)
  +------------------------------------------------------------+
```

The editor (`07`, `10`):

```text
  +------------------------------------------------------------+
  | Name ?                                                Done |
  | +--------------------------------------------------------+ |
  | | {name}_{scale}_{model}_{date}                          | |   input.name-pattern, monospace
  | +--------------------------------------------------------+ |
  | [Name] [Task] [Scale] [Model] [Date] [Seed]                |   pressed: Name, Scale, Model, Date
  | Cliffs_4x_localsr-quick-x4-v1_2026-12-08.png    Automatic  |   example (wraps), reset link
  +------------------------------------------------------------+
```

With a name that cannot be used, the field has a red edge and the example line is the reason
in `var(--danger-text)`; the last good pattern stays in force.

### States

| State | Row | Example line |
| --- | --- | --- |
| Automatic, closed | `Name ?` · `Change…` | the automatic name of the open photo |
| Own pattern, closed | `Name ?` `Custom` · `Change…` | the name the pattern gives |
| No photo open | as above | with `Photo` as the name: `Photo_upscaled_4x.png` (a video task: `Video_…`) |
| Editor, from Automatic | field holds `{name}_{task}_{scale}`; nothing is saved until the text changes | the name |
| Editor, valid | field, parts, `Automatic` | the name, updated 300 ms after typing stops |
| Editor, not usable | field `aria-invalid`, red edge | the reason; the saved pattern is unchanged |
| Editor, field emptied | placeholder `{name}_{task}_{scale}` | the automatic name; the setting is Automatic |
| Settings locked (a job runs) | row off in the Output sheet as `Save to` is (`disabled`); in Edit's Advanced it stays usable as `Save to` does today | as it was |

### Copy

| Where | Text |
| --- | --- |
| Row | `Name` · mode `Custom` · action `Change…` · the row's button: `Name: Cliffs_upscaled_4x.png. Change` |
| `?` | `The file name each result gets. Automatic adds what was done to the photo's name, as in Cliffs_upscaled_4x.png.` ¶ `Change… builds your own name from parts: the photo's name, the task, the scale, the model, the date and, for edits, the seed. What you type between the parts is kept.` ¶ `A name that is already taken gets a number at the end. Nothing is ever replaced.` |
| Editor | `Done` · field label `Name pattern` · parts group `Parts` · `Automatic`, tooltip `Use the automatic names again` |
| Part tooltips | `The photo's name` · `What was done, like upscaled or edit` · `The scale or size, like 4x` · `The model` · `The date, like 2026-12-08` · `The Edit seed`; when pressed: `Take Model out of the name` |
| Reasons (from the host, one at a time) | `A file name can't contain /` (the character found) · `{feature} is not a part.` · `A part needs both braces, like {name}.` · `A name can't end with a dot or a space.` · `This name is too long.` · `CON is a reserved name on Windows.` |

### The parts

| Part | In the file name | Empty for |
| --- | --- | --- |
| `{name}` | The source's name without its extension, shortened as today when the path would be too long (`fit_stem`, `src-tauri/src/commands.rs:10016`). | never |
| `{task}` | The word today's ending uses: `upscaled`, `enhanced`, `denoised`, `cutout`, `removed`, `repaired`, `dereflected`, `brightened`, `video`, `video_restored`, `edit` (`output_ending`, `commands.rs:9852-9899`). | never |
| `{scale}` | `4x`; a target size as today (`3000px`, `w3000px`, `20x30cm`, from `name_suffix` in `target_size.rs:255`); a video's `1080px` or `4x_slow`. | restores at the same size, edits |
| `{model}` | `model_slug` of the main model's id (`commands.rs:10115`), at most 24 characters: `localsr-quick-x4-v1`, `qwen-edit-2511-q4-k-m`. | never |
| `{date}` | The day the run starts, `2026-12-08`. | never |
| `{seed}` | The Edit seed. | everything but edits |

Text between parts is kept as typed. When a part is empty, one separator next to it (`_`, `-`,
space or `.`) goes with it, and a name never starts or ends with one.

### Behaviour

1. The setting is `output_name_pattern` (string, empty for Automatic) in the settings the window
   already sends (`updateSettings`).
2. The example comes from `preview_output_name(pattern, media_id)`: the host renders the name
   for that photo (or the stand-in) with the settings it holds, or answers with a reason. The
   window calls it when the row appears, when the photo, the task, the scale, the model or the
   format changes, and 300 ms after the last keystroke in the editor. The window does not
   validate anything itself.
3. A pattern is saved only after the host accepted it in the preview. While it is refused the
   editor keeps the text and the setting keeps the last accepted pattern.
4. A part button inserts `{part}` at the caret, with `_` before it when the text before the
   caret does not end in a separator, and returns the focus and the caret to the field. Pressed
   again it removes the part and one separator next to it.
5. Enter in the field is `Done`. Esc keeps its meaning in the sheet (it closes the sheet).
6. Runs that compare models add the model themselves today (`name_by_model`,
   `commands.rs:3817` and `9882`): with a pattern that has no `{model}`, the host still adds it
   at the end, so the results of a comparison keep different names.

### Keyboard and accessibility

- The closed row is one button over the whole row, as `Save to` is (`.directory-hit`,
  `SaveToField.svelte`), and its `?` sits above that layer.
- `Change…` puts the focus in the field with the caret at the end; `Done` and Enter return it to
  the row.
- The field is described by the example line (`aria-describedby`); the line is
  `aria-live="polite"`, and `role="alert"` while it is a reason. The reason is words; the red
  edge is extra.
- Part buttons are buttons with `aria-pressed`, in the Tab order after the field.

### What the window needs from the host

| Need | Detail |
| --- | --- |
| `UiSettings.output_name_pattern: string` | Empty by default. A refused pattern is never stored. |
| `preview_output_name(pattern: string, media_id: string \| null)` | Returns `{ name }` with the extension, or fails with one of the reasons above. Nothing is reserved. |
| Rendering | In `unique_output_path_tagged` and `edit_output_path`: with an empty pattern the code path is today's, untouched. With a pattern, the rendered text takes the place of stem and ending; tags that today follow the ending (`_section`, the step tags) still follow; the counter and `ReservedOutputs` (`output_names.rs`) work as today; the Windows path limit shortens `{name}` first (`fit_stem_units` at `commands.rs:10035`, `check_room_for_ending` at `10095`). |
| Edits | An edit's automatic name ends in the job id (`_localsr_edit_1a2b3c4d.png`, `EDIT_NAME_ENDING`, `commands.rs:9986`), which is not known before the run: the preview shows `Cliffs_localsr_edit_….png`. With a pattern an edit is named by the pattern and the counter. |
| **To verify** | Image-sequence folders (`.frames`) take the pattern for the folder; names of runs started from the Photoshop and Lightroom plugins stay automatic if those tools look for the old endings (`docs/design/adobe-plugins.md`); the reserved-name and trailing-dot rules apply on every system, since folders are shared between them. |

---

## Part 3: Save as

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| What it does | Saves a copy of the result on screen under a name and in a folder chosen in the system's own save panel. The result in the `Save to` folder stays. | Results are saved the moment they are done, and the Outputs list, `Reveal` and `Use as input` point at that file. Moving it would break them. What #227 asks for is a way to put this one result somewhere else under a chosen name. |
| The panel | The native one, opened by the host, with the result's name filled in and its type fixed. No folder is preset on macOS and Windows, so each system offers the folder used last. GTK keeps none and would open in the working folder (the AppImage's read-only mount), so on Linux the panel starts in the folder of the last copy, else the result's. | It is the best control there is for choosing a place: sidebar, recent folders, tags, the replace question. A sheet of our own could only be worse at it. |
| Where the button is | In the status bar, in the group for the result on screen: `Reveal`, `Open`, `Save as…`, `Use as input`. | That group is where "do something with this result" lives, and it acts on whichever result is selected, also one picked in Outputs. The three that end outside LocalSR come first, the one that stays inside comes last. |
| Not a joined group, not a menu | Four separate buttons, as the three are today. | Joined cells mean "pick one" everywhere in LocalSR (Task, Preset, `Fit` and `1:1`, `Paint` and `Erase`). A menu would hide three actions that are one click away today. |
| A little air | From 1024 px, 8 px more between `Use as input` and the run buttons. | Six buttons in a row read as one pile. The gap makes two groups, this result and the next run, without a line or a new element (`11`). Below 1024 px every pixel goes to the status text. |
| After saving | A line under the status text: `Saved a copy as Cliffs at dusk.png` with `Show`. | The panel closes and nothing else on screen changes, so without a line the user cannot tell that it worked. `Show` is needed because `Reveal` still means the result in the `Save to` folder. |
| Keyboard | File menu `Save Result As…`, Shift+Cmd+S on a Mac and Ctrl+Shift+S elsewhere. | The key everyone's hand already knows, and free today (`src-tauri/src/native_menu.rs:186-216` uses O, Shift+O, E, R and `.`). |
| Format | The copy has the result's format. | Changing the format is an encode with its own choices (quality, colour profile), which the Output sheet already owns before a run. See "Later". |

### Layout

```text
  o Ready                               [Reveal] [Open] [Save as…] [Use as input]   [Only this one] [Upscale all 7]
    1600 × 1000 → 6400 × 4000 · 4× · …
    Saved a copy as Cliffs at dusk.png Show
```

Measured in the running window with the button put in: the group grows by 84 px. At 880 px
(the smallest window, `tauri.conf.json` `minWidth`) the status text keeps 265 px, and 200 px
when the main button reads `Download 2 MB, then upscale all 7`; nothing leaves the bar (`11`).

### States

| State | `Save as…` |
| --- | --- |
| A finished result is on screen | shown, after `Open` (the condition of the three buttons at `App.svelte:9177`) |
| The result is an image-sequence folder | absent (`isSequenceName`, `lib/outputFormats.ts`); the group is `Show in Finder`, `Open folder`, `Use as input` as today |
| The panel is open or the copy is being written | off, reads `Saving…`, `aria-busy` |
| Cancelled in the panel | nothing changes |
| Saved | the line `Saved a copy as <name>` with `Show`, until another result or photo is selected, a job starts, or 20 s pass |
| Failed | dialog `Could not save the copy` with the host's sentence |

### Copy

| Where | Text |
| --- | --- |
| Button | `Save as…` · tooltip `Save a copy of Cliffs_upscaled_4x.png under another name or in another folder` · busy `Saving…` |
| Menu | `Save Result As…` |
| Panel title (where the system shows one) | `Save a copy` |
| Line | `Saved a copy as Cliffs at dusk.png` · link `Show`, tooltip `Show it in Finder` / `Explorer` / `the file manager` (`fileManagerName`, `lib/platform.ts:17`) |
| Dialog | title `Could not save the copy` · `There is not enough room on that disk.` · `LocalSR may not write to that folder.` · `The result is no longer where it was saved.` · `That is the result itself. Choose another name or folder.` |

### Behaviour and what the window needs from the host

1. The button and the menu entry call `saveResultAs()` in `App.svelte`, which calls
   `api.saveResultAs(selectedOutputPath)` and, on a path coming back, sets the line.
2. `save_result_as(path: string)`: checks the path as `open_result` does (`authorized_result`,
   `commands.rs:5891`), opens the save panel with the result's file name and one filter for its
   extension, and copies the file. Returns `{ name }`, or `null` when the panel was cancelled.
   The right extension is added when the user left it out. Choosing the result itself fails with
   the sentence above. **To verify:** the copy is a clone where the file system has them
   (`std::fs::copy` clones on APFS), so a large video does not take a minute; the command runs
   off the window's thread as Start does.
3. `reveal_saved_copy()`: shows the folder of the last copy, as `reveal_result_path` does for a
   result (`commands.rs:5907-5914`). The host remembers that one path for the session.
4. Menu: `entry("file.save-result-as", "Save Result As…", Some("CmdOrCtrl+Shift+S"))` after
   `file.open-output` in `menu_layout` (`native_menu.rs:186-216`), and a `case` beside
   `file.open-output` in the window's menu handler (`App.svelte:8065`). Without a result on
   screen the entry does nothing. **To verify:** whether the menu can grey it out with what
   `native_menu.rs` has today; if not, leave it enabled.
5. The line is a `status-note` (`App.svelte:9100-9115`, `styles.css:3843`), `role="status"`, so
   it is read out once. `Show` is a `link-button` inside it, as status notes already style one
   (`styles.css:3855`), and is reached with Tab.
6. `Save as…` is an ordinary `button` in the Tab order between `Open` and `Use as input`.

---

## What may not work as drawn

- **The inside of a mask can be softer than the photo.** If the engine edits the mask's box at
  the Edit size, a mask over half of a 24 MP photo is stretched six times. The note in the
  contract covers it; if the result is not good enough even with the note, limit the mask's box
  to a multiple of the Edit size and say so in the note instead.
- **"image 2" may not be how every model wants to be told.** If a family needs other words, the
  tile tooltips, the tip and the Examples for that family change with it; the badges stay.
- **Drop position.** See the contract. The fallback is the button.
- **The resize grip goes.** If someone misses it: the field still grows to 12 lines by itself.
- **The Lightning test.** `e2e/edit-quality.e2e.ts:37` measures the Lightning row within 16 px
  under the prompt; it has to measure from the composer's lower edge.

---

## Implementation checklist

### Window

| File | Change |
| --- | --- |
| `src/EditComposer.svelte` (new) | The composer: prompt (bound, grows 4 to 12 lines), shelf, note, foot. Props: `value`, `field` (the `<textarea>`, for `PromptExamples` at `EnhancePanel.svelte:1275`), `features`, `model`, `references`, `limit`, `photo`, `several`, `masked`, `painting`, `locked`, `dropCount`, `dropping`; actions `paintMask`, `clearMask`, `showMask(on)`, `addReferences`, `removeReferences(ids)`. |
| `src/EnhancePanel.svelte` | `1245-1321`: the `?` after `What to change`; `<EditComposer>` in place of the `<textarea>` at `1282-1289`; the Lightning row stays where it is. Pass the new props down beside `paintArea`, `clearArea` (`150-151`) and `areaFacts` (`260`). The soft-mask note among the Edit notes at `2271-2299`. |
| `src/App.svelte` | Paint gates (`6715`, `6722-6727`, `6788-6790`, `6796-6811`); focus after `Done` (`7061-7075`); `savePaints()` before `startEdit` (`7113-7116`); `reference_ids` in `makeEditInput` (`7149-7174`); `editReferenceReason` in `tailBlockReason` (`2692-2699`) and `editReady` (`1100-1106`); `outputDimensions` for a masked edit (`2039-2041`); drops (`2861-2866`, `4734-4745`); `Save as…` and the gap class on `Use as input` (`9177-9195`); the saved line among the status notes (`9100-9115`); menu `case` (`8065`). |
| `src/PreviewPane.svelte` | The bar's tip for step `edit` (`2764-2775`); the read-only mask layer beside the `<MaskPaint>` at `2733`; the shimmer's clip (`2592`). |
| `src/MaskPaint.svelte` | Prop `readonly`. |
| `src/lib/maskPaint.ts` | `EDIT_MASK_STEP = 'edit'`; the first brush size for it (`203-206`); the tip text. |
| `src/lib/editReferences.ts` (new) | `referenceLimit(model)`, `overLimit(references, limit)`, `referenceBlockReason(...)`, the note and its action. |
| `src/lib/promptExamples.ts`, `src/PromptExamples.svelte` | Category `reference`, the four prompts, shown by capability. |
| `src/SaveDestination.svelte`, `src/NameField.svelte` (new) | The joined card; the row and the editor. `OutputSheet.svelte:429` and `AdvancedSettings.svelte:208` use `SaveDestination` with the props `SaveToField` takes today plus `settings`, `updateSettings` and the open photo's id. |
| `src/lib/namePattern.ts` (new) | The six parts with labels and tooltips; `usedParts`, `insertPart`, `removePart`. |
| `src/OutputsList.svelte` | Size of a masked edit (`detail`, `63-67`); the tooltip lines (`rowTip`, `100-109`, after `promptTip`). |
| `src/lib/api.ts` | `chooseEditReferences`, `addEditReferences`, `removeEditReferences`, `previewOutputName`, `saveResultAs`, `revealSavedCopy` (beside `startEdit` at `310` and `revealResult` at `612-616`); position and paths in `listenForFileDrops` (`647-662`). |
| `src/lib/types.ts` | `EditModel.max_references` (`84`), `EditSetup.references` and `EditReference` (`147`), `StartEditInput.reference_ids` (`159`), `ResultSummary.masked` and `.references` (`1202`), `UiSettings.output_name_pattern` (near `interface_scale`, `516`). |
| `src/styles.css` | The blocks in "Proposed CSS": after `.edit-prompt` (`5261-5280`), after `.directory-field` (`3213-3255`), after `.status-actions` (`3861-3883`). |
| `e2e/fake-host.ts` | The six commands; `edit.references` in the snapshot; scenario fields for the features, `max_references` per family, what the dialog returns, and how Save as ends. `set_step_strokes` already keeps any step id (`2405`). |
| `docs/image-editing.md`, `CHANGELOG.md` | The mask, references and their limits per model; names; Save as. Under `## [0.7.2-beta] - Unreleased`. |

### Tests

Vitest:

| File | Cases |
| --- | --- |
| `src/EditComposer.test.ts` (new) | No foot without both features. Each tool only with its feature. Tiles are numbered from 2 and the photo is 1. Remove calls `removeReferences` with the id and moves the focus. `Reference` is off with the right tooltip at the limit, with a model that takes none, with your own model. Extra tiles are marked and the note names the fix; the fix removes exactly the extras. An unreadable tile shows its note. Locked: no remove buttons, tools off, prompt editable. `Painted area` and the clear button with `masked`. `aria-pressed` while painting. |
| `src/lib/editReferences.test.ts` (new) | Limits 0, 1, 2, 3 with 0 to 4 references; singular and plural of every sentence. |
| `src/lib/namePattern.test.ts` (new) | `insertPart` at the start, after a part, after a separator, in the middle; `removePart` takes one separator; `usedParts` ignores unknown braces. |
| `src/NameField.test.ts` (new) | The example is what `previewOutputName` returned. Typing saves only after an accepted preview, 300 ms after the last key. A refusal shows the reason, sets `aria-invalid` and saves nothing. `Automatic` saves an empty pattern. From Automatic the field holds `{name}_{task}_{scale}` and nothing is saved until it changes. Enter closes. |
| `src/App.test.ts` | Start in Edit calls `set_step_strokes` before `start_edit` when paint is waiting. `start_edit` carries `reference_ids` in order. Each of the three reasons blocks Start. `Save as…` is there with a file result and absent with a `.frames` result; the line appears after a save and not after a cancel. |
| `src/AdvancedHelpTips.test.ts:69-100`, `src/OutputHelpTips.test.ts:58` | `Name` follows `Save to` in the expected lists. |
| `src/AdvancedSettings.test.ts:161-163`, `src/OutputSheet.test.ts` | `Save to` still works inside the joined card. |
| `src/MaskPaint.test.ts`, `src/PreviewPane.test.ts` | `readonly` adds no listeners and no ring; the tip of the `Edit: area` bar. |

Playwright:

| File | Cases |
| --- | --- |
| `e2e/edit-composer.e2e.ts` (new) | `Paint mask…` opens the toolbar `Edit: area` with `Invert`; a stroke and `Done` give `Painted area`, the focus is on it, and `set_step_strokes` was called with step `edit`; the clear button gives `Paint mask…` back. Typing in the prompt with the bar open paints nothing and switches no brush. `Reference` adds a tile named image 2; at the limit the tool is off; removing frees it. Changing to a model with a lower limit shows the note, turns Start off, and the fix turns it on. The foot is one line and nothing overflows at 880 × 640 and at interface size 125 %. Tab order as listed. |
| `e2e/edit-quality.e2e.ts:37` | Lightning sits within 16 px under the composer; Model and Advanced follow. |
| `e2e/output-name.e2e.ts` (new) | The row shows the host's example in the Output sheet and in Edit's Advanced. `Change…` keeps the sheet open. A part button adds its braces and the example changes. A refused pattern shows the reason. `Automatic` restores the automatic example. |
| `e2e/save-as.e2e.ts` (new) | The order is `Reveal`, `Open`, `Save as…`, `Use as input`. A save shows the line and `Show` calls `reveal_saved_copy`; a cancel shows nothing; a failure opens `Could not save the copy`. Ctrl+Shift+S through the menu event does the same. |
| `e2e/layout.e2e.ts:250-305` | The status-bar cases include `Save as…`: all buttons inside the bar and apart at 880 × 640 and 1380 × 860, also with the download label. |
| `e2e/screens.e2e.ts`, `e2e/themes.e2e.ts` | The Edit panel and the Output sheet in the palettes they already cover. |

Host and engine (for the backend's own plan; the window relies on them): with an empty pattern
every name of today's naming tests is unchanged; each part in each task; an empty part takes one
separator; the counter and the Windows limit with a pattern; a masked edit leaves every pixel
outside the widened mask equal to the source; references reach `sd-cli` in order; more than the
model takes is refused.

---

## Proposed CSS

Only tokens that exist. `.slot-number` (`styles.css:6348`), `.area-mark` (`2906`), `.link-button`
(`5120`), `.directory-field` (`3213`) and `.help-tip` are used as they are.

```css
/* ---- Edit composer: the prompt, its images and its tools in one field ---- */
.composer {
  position: relative;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--recess);
  transition: border-color 0.12s ease;
}
.composer:has(> .edit-prompt:focus-visible) {
  outline: 2px solid var(--focus);
  outline-offset: 1px;
}
.composer > .edit-prompt {
  border: 0;
  background: transparent;
  resize: none;
}
.composer > .edit-prompt:focus-visible {
  outline: 0;
}
.composer.dropping {
  border-color: var(--accent);
}
.composer-shelf {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 10px 9px;
}
.ref-tile {
  position: relative;
  flex: none;
  width: 44px;
  height: 44px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--raised);
}
.ref-tile > img {
  display: block;
  width: 100%;
  height: 100%;
  border-radius: 1px;
  object-fit: cover;
}
.ref-tile > .slot-number {
  position: absolute;
  top: 3px;
  left: 3px;
  box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.28);
}
.ref-tile.stack {
  box-shadow:
    2px 2px 0 -1px var(--recess),
    2px 2px 0 0 var(--control-hover),
    4px 4px 0 -1px var(--recess),
    4px 4px 0 0 var(--border);
  margin-right: 4px;
}
.ref-remove {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: var(--radius);
  background: var(--thumb-badge-bg);
  color: var(--text);
  opacity: 0;
  transition: opacity 100ms ease-out;
}
.ref-tile:hover .ref-remove,
.ref-remove:focus-visible {
  opacity: 1;
}
@media (hover: none) {
  .ref-remove {
    opacity: 1;
  }
}
.shelf-rule {
  flex: none;
  width: 1px;
  height: 28px;
  margin: 0 3px;
  background: var(--border);
}
.ref-tile.over,
.ref-tile.failed {
  border-color: var(--warning);
}
.ref-tile.over > img {
  opacity: 0.32;
  filter: grayscale(1);
}
.ref-tile.over::after {
  content: '';
  position: absolute;
  inset: 0;
  background: repeating-linear-gradient(
    135deg,
    transparent 0 5px,
    var(--control-hover) 5px 6px
  );
}
.ref-tile.over > .slot-number,
.ref-tile.failed > .slot-number {
  background: var(--warning);
  color: var(--base);
}
.ref-tile.failed {
  display: grid;
  place-items: center;
  padding-top: 12px;
  background: var(--recess);
  color: var(--warning);
}
.ref-tile.loading {
  background: linear-gradient(100deg, var(--raised) 40%, var(--hover) 50%, var(--raised) 60%);
  background-size: 200% 100%;
  animation: ref-load 1.2s linear infinite;
}
@keyframes ref-load {
  to {
    background-position: -200% 0;
  }
}
.ref-slot {
  flex: none;
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px dashed var(--control-hover);
  border-radius: var(--radius);
  background: transparent;
  color: var(--tertiary);
}
.ref-slot:hover {
  border-color: var(--secondary);
  background: var(--row-hover);
  color: var(--text);
}
.composer.dropping .ref-slot {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
  color: var(--accent-text);
}
.shelf-hint {
  color: var(--secondary);
  font-size: calc(11px * var(--ui-scale));
}
.composer-note {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin: 0;
  padding: 0 10px 8px;
  color: var(--warning-text-muted);
  font-size: calc(11px * var(--ui-scale));
  line-height: 1.4;
}
.composer-note .link-button {
  flex: none;
  font-size: inherit;
}
.composer-foot {
  display: flex;
  align-items: center;
  gap: 2px;
  min-height: 32px;
  padding: 3px 4px;
  border-top: 1px solid var(--border);
}
.composer-foot > .gap {
  flex: 1;
}
.composer-tool {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  min-height: 24px;
  padding: 0 7px;
  border: 0;
  border-radius: var(--radius);
  background: transparent;
  color: var(--secondary);
  font-size: calc(12px * var(--ui-scale));
  white-space: nowrap;
}
.composer-tool > svg {
  flex: none;
}
.composer-tool:hover:not(:disabled) {
  background: var(--hover);
  color: var(--text);
}
.composer-tool[aria-pressed='true'] {
  background: var(--control-active);
  color: var(--text);
}
.composer-tool.painted {
  color: var(--accent-text);
}
.composer-tool.painted > .area-mark {
  border-color: currentColor;
}
.composer-tool.icon {
  width: 24px;
  padding: 0;
  justify-content: center;
}
.composer-tool:disabled {
  color: var(--tertiary);
  opacity: 0.55;
}

/* ---- Where results land: the folder and the name in one card ---- */
.destination {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--recess);
}
.destination > .directory-field {
  border: 0;
  border-radius: 0;
  background: transparent;
}
.destination > .directory-field + .directory-field,
.destination > .name-editor {
  border-top: 1px solid var(--border);
}
.directory-field .name-mode {
  margin-left: 6px;
  color: var(--tertiary);
  font-size: calc(11px * var(--ui-scale));
}
.directory-field .directory-path.name {
  color: var(--text);
}
.name-editor {
  display: grid;
  gap: 7px;
  padding: 7px 9px 9px;
}
.name-editor-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 16px;
}
.name-editor-head small {
  color: var(--secondary);
  font-size: calc(11px * var(--ui-scale));
}
.name-editor-head .link-button {
  font-size: calc(11px * var(--ui-scale));
  font-weight: 600;
  color: var(--text);
}
.name-pattern {
  width: 100%;
  height: 28px;
  padding: 0 8px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--base);
  color: var(--text);
  font:
    calc(11.5px * var(--ui-scale)) ui-monospace,
    SFMono-Regular,
    Menlo,
    Consolas,
    monospace;
}
.name-pattern[aria-invalid='true'] {
  border-color: var(--danger);
}
.name-parts {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.name-part {
  min-height: 22px;
  padding: 0 7px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: transparent;
  color: var(--secondary);
  font-size: calc(11px * var(--ui-scale));
}
.name-part:hover {
  background: var(--hover);
  color: var(--text);
}
.name-part[aria-pressed='true'] {
  border-color: transparent;
  background: var(--control-active);
  color: var(--text);
}
.name-example {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin: 0;
  font-size: calc(11px * var(--ui-scale));
  line-height: 1.4;
}
.name-example > span {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--text);
}
.name-example.error > span {
  color: var(--danger-text);
}
.name-example .link-button {
  flex: none;
  font-size: inherit;
}

/* ---- Finished result: the result's buttons stand a little apart from the run buttons ---- */
@media (min-width: 1024px) {
  .status-actions .result-last {
    margin-right: 8px;
  }
}
```

The shelf's opening, a tile's arrival and the mask layer's fade are not in this block; write
them as keyframes with the durations in "Motion", inside the reduced-motion rule.

---

## Later

One line each, for `Notes/080-list.md`:

- **#223, AppImage update data and `.zsync`:** needs a published release to test against.
- **Paste a picture as a reference:** the clipboard's pixels have to become a file in the host first.
- **Drag a photo from Inputs onto the composer:** the Inputs rows cannot be dragged today.
- **Reorder references by dragging:** with two or three, removing and adding again does it.
- **Mask and references in recipes:** a recipe has no files and no per-photo paint.
- **Switch a mask off without clearing it:** needs a second state per photo in the host.
- **A mask from the subject or the background, found for you:** a model and a review of its own.
- **Another format in Save as:** an encode with quality and colour choices, not a copy.
- **More parts (time, a counter, the prompt), other date forms, a pattern per task:** each needs rules of its own; the date sorts as it is and the number keeps names apart.
- **Parts as pills inside the field:** an editable field of mixed text and pills in three web views.
- **Save as for an image-sequence folder.**

## Open questions

None for the owner. The points marked "to verify" are measurements and choices for the backend;
none of them changes what is drawn here, except that a family whose references do not work
keeps `max_references` at 0.
