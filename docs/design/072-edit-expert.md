# Edit's Expert settings, memory notes, and Compare on small windows

Build spec for LocalSR 0.7.2, on `w/072-ux`. Line numbers refer to `5deba2b8`; every reference
also names its function or its text. Paths are relative to `desktop/` unless they start with
`docs/` or `src/localsr/`. Layout notation as in `enhance-panel.md`: 340 px, 16 px padding.

It follows `072-edit-and-save.md`, which stops at the `Hardware` row of Edit's Advanced, and it
takes in what else went into the window after 0.7.0 without a design. It has three parts, and
each can be approved alone:

1. **Expert**: the GPU and hardware part of Edit's Advanced.
2. **Memory notes**: the words for a model or an edit size that does not fit (#219, `f0344017`
   and `09ce1060`), in the panel, the Model library and `Use your own edit model`.
3. **Compare on small windows**: a request from a user, not built yet. A separate decision.

`627c375b` (#194) is in none of them: it changed how placements are worked out
(`discretePlacementsForSize`, `src/lib/editing.ts:659`) and no text or state. Its only visible
effect is which Edit sizes can be chosen.

Mockups are in `docs/design/072-edit-expert/`, dark and light. They are screenshots of the
running window (fake host) with the proposed markup and CSS put in, so sizes, fonts and colours
are the app's own. Files named `today` show the window as it is at `5deba2b8`. The photos in
them are by Hermes Reisner and are not under the repository's licence: all rights reserved
(`LICENSE-EXCEPTIONS`).

| File | Shows |
| --- | --- |
| `01-today-expert-windows-*.png` | Today: Edit's Advanced with Expert open, NVIDIA 12 GB |
| `02-today-expert-mac-*.png` | Today: the same on a Mac |
| `03-expert-closed-windows-*.png` | New: Expert as a closed card under `Run at low priority` |
| `04-expert-open-windows-*.png` | New: Expert open with three things changed, NVIDIA 12 GB |
| `05-expert-open-mac-*.png` | New: Expert open on a Mac |
| `06-expert-states-*.png` | New: ten states at 2× (Mac, NVIDIA 4, 8 and 12 GB, AMD, Mage-Flow, closed with changes, 125 %) |
| `07-upscale-advanced-*.png` | Upscale's `Advanced settings` with the shared changes: nothing moves |
| `08-today-memory-notes-*.png` | Today: four memory cases in the Edit panel, at 2× |
| `09-memory-notes-*.png` | New: the same four cases |
| `10-today-library-*.png` | Today: the Model library on a 4 GB card with larger models allowed |
| `11-library-*.png` | New: the same list |
| `12-today-own-model-*.png` | Today: `Use your own edit model` with four files chosen |
| `13-own-model-*.png` | New: the same window |
| `14-today-compare-*.png` | Today: Boxes with the original and two results at 880, 1024 and 1280 px |
| `15-compare-original-hidden-*.png` | New: the same compare with the original hidden |

## Scope

| Part | In | Not in |
| --- | --- | --- |
| Expert | The Expert block of Edit's Advanced, its place, its labels, its summary; one shared 2 px fix for ticked rows | Any new setting; the logic in `lib/editing.ts`; `Hardware`, `Run at low priority` and the memory line themselves |
| Memory notes | Wording and place of the notes in the Edit panel, the library's size list and fit line, the own-model window | What counts as fitting; the estimates; the block rules |
| Compare | Hiding the original in Boxes; how Boxes arranges two pictures | Slider; video compare; the details strip; the Preview tab |

---

## Part 1. Expert

### What is wrong today

Measured on `01-today-expert-windows-dark.png` (1440 × 900, RTX 3060).

| # | What | Where |
| --- | --- | --- |
| 1 | Three label layouts in one column. `Hardware` has its label above and a full-width list, because the card's name is longer than 22 characters. The Expert lists sit in the 92 px label column, 100 px further right. The ticked rows start at the left edge. On a Mac (`Apple GPU`) `Hardware` is not stacked, so the column looks different per computer | `RunSettings.svelte:59-61, 92`; `AdvancedSettings.svelte:242-308`; `styles.css:3187-3193` |
| 2 | Expert is a disclosure inside the Advanced disclosure and is drawn exactly like it: same 12 px semibold head, same chevron, no rule, no indent. It reads as a section that lost its divider | `AdvancedSettings.svelte:220-239`; `styles.css:3145-3176` |
| 3 | The memory line stands between `Hardware` and the placements, so the hardware choices are cut in two | `RunSettings.svelte:208-242`; `AdvancedSettings.svelte:209-220` |
| 4 | Uneven steps: list rows are 44 px apart, ticked rows 47 px, the reset link 38 px. `.check-row` brings its own 9 px margins into a 10 px gap | `styles.css:2994-3003, 3177-3183` |
| 5 | The `?` of a ticked row sits about 2 px lower than its label (`Allow any edit size`, `Let me try…`, and `Safe memory mode` in Upscale). `Run at low priority` is right | `styles.css:2997` against `6332-6336` |
| 6 | `Let me try edit models above my GPU's size`: first person, 42 characters, unlike every other label | `AdvancedSettings.svelte:339` |
| 7 | `Reset to automatic` when nothing is changed is an accent-blue link at 38 %: it looks like a broken link, and it is the last thing in the panel | `AdvancedSettings.svelte:346-359`; `styles.css:5134-5142` |
| 8 | `Automatic` four times in a column (head and three lists), and three 34 px lists for choices of three | `AdvancedSettings.svelte:238, 253, 277, 299` |
| 9 | The head says only `Changed`. What changed is in a `title` on the Model note | `AdvancedSettings.svelte:238`; `EnhancePanel.svelte:2092` |
| 10 | On a Mac the disclosure holds two lists and a link | `AdvancedSettings.svelte:290` |
| 11 | Mage-Flow: both lists are disabled and say `Automatic`, though the model runs on the CPU. The reason is only in a `title` | `AdvancedSettings.svelte:254-255, 278-279` |

### What other apps do, and what is taken from them

- LM Studio shows a model's GPU offload as one visible control with the memory it will take, and
  keeps its load guardrails as one separate setting. Taken: the two "allow" ticks are a group
  of their own, apart from the placements.
- Stable Diffusion WebUI Forge has one `GPU Weights (MB)` control at the top of the page.
  ComfyUI has launch flags only (`--lowvram`, `--cpu-vae`). Taken: a cap on GPU memory is one
  plain control with numbers; nothing is hidden in a config file.
- Topaz Video and DaVinci Resolve name the processor once in their preferences and put
  memory limits under it. Taken: Expert sits under `Hardware`, not after an unrelated card.
- The diffusion plugin for Krita uses a performance preset with `Custom`. Not taken:
  LocalSR's `Automatic` per part already is the preset.

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Shape | Expert is a card in the grammar of `Save to` and `Name`: closed, a small label with `?`, a value line and `Change…`; open, an editor in the same card with `Done` at the top right | The card two rows above already means "a setting you rarely open". A second disclosure style is not needed |
| Summary | The closed card says what applies: `Automatic`, or the changes joined with ` · ` (`Text encoder on the CPU · GPU memory up to 11 GB`). The word `Changed` goes | It answers "what did I change" without opening |
| Place | Under `Run at low priority`, above the memory line. `RunSettings` gets one default `<slot />` there | In Upscale's Advanced that place holds Tile, Halo, Precision and Safe memory mode: the task's own tuning. Edit now has the same order, and the memory line closes the block in both |
| Text encoder, VAE | A joined control `Automatic · GPU · CPU` each (`.seg-inline`, radio group) | Joined cells mean "pick one" everywhere in LocalSR; all three choices are visible; two lists fewer |
| GPU memory | Stays a list, options unchanged | Decided on 2026-11-27 (`docs/design/edit-expert.md`): up to 21 steps do not fit a joined control |
| The two ticks | Under a hairline in the card. `Allow any edit size` keeps its label. The other becomes `Allow models larger than the GPU` | Same form as its neighbour; 32 characters; fits at 125 % |
| Reset | `Reset to automatic` stays, at the bottom right of the editor, in the secondary text colour | It stays where a reset is in the Name editor; grey at 38 % reads as "nothing to reset", not as a broken link |
| Mac | The card holds the two joined controls and the reset, nothing else | As today (`hasExpert && !isMac`) |
| Model that runs on the CPU | Both joined controls are disabled and show `CPU` as chosen. The closed card says `Runs on the CPU`. No GPU memory row | The control now says what happens; the `title` stays for the reason |
| Model note | Keeps ` · Expert settings` | Decided on 2026-11-27 |
| Ticked rows | `.check-line > .check-row { align-items: center }` | Fixes the 2 px drop for every ticked row with a `?`, also `Safe memory mode` in Upscale |

### Layout

Closed (50 px high), in its place:

```
 Hardware ?
 [ NVIDIA GeForce RTX 3060 (CUDA)      ▾ ]
 ☐ Run at low priority ?
 ┌──────────────────────────────────────┐
 │ Expert ?                     Change… │
 │ Automatic                            │
 └──────────────────────────────────────┘
 ┌──────────────────────────────────────┐
 │ low memory pressure ?        Refresh │
 └▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔───────────────────────┘
```

Open on Windows or Linux with a card (about 246 px high):

```
 ┌──────────────────────────────────────┐
 │ Expert ?                        Done │
 │ Text encoder ?  [Automatic│ GPU │CPU]│
 │ VAE ?           [Automatic│ GPU │CPU]│
 │ GPU memory ?    [ Up to 11 GB      ▾]│
 │ ──────────────────────────────────── │
 │ ☑ Allow any edit size ?              │
 │ ☐ Allow models larger than the GPU ? │
 │                   Reset to automatic │
 └──────────────────────────────────────┘
```

- The card is `.expert-card`: 1 px `--border`, `--radius`, `--recess`, like `.directory-field`.
- The grid's label column is `minmax(82px, max-content)` with a 6 px gap, so the controls start
  on the edge of the `Edit size` list above (within 2 px at 100 %). At 125 % the column grows
  with its longest label and the controls get narrower; see state 10 in `06`.
- Joined controls: three cells `1.5fr 1fr 1fr`, 28 px high, `--base` ground, the chosen cell
  `--raised`. The list has the same `--base` ground.
- On a Mac the card ends after `VAE` and the reset (about 140 px).

### States

All drawn in `06-expert-states-*.png`.

| State | Closed card | Open card |
| --- | --- | --- |
| Nothing changed | `Automatic`, secondary colour | Both controls on `Automatic`, list on `Automatic`, ticks off, reset at 38 % |
| Changed | The changes joined with ` · `, text colour, wraps to as many lines as it needs (five changes: three lines) | The chosen cells, reset enabled |
| Mac | The same; at most two changes | Two joined controls, reset |
| NVIDIA or AMD card | The same | All five controls; the list goes from `Up to 4 GB` to the card's size, as today (`editVramOptions`, `lib/editing.ts:549`) |
| Mage-Flow on a PC with a card | `Runs on the CPU`, then any ticks that are on | Controls disabled with `CPU` chosen, no GPU memory row, both ticks, reset |
| Mage-Flow on a Mac | `Runs on the CPU` | Controls disabled with `CPU` chosen, reset at 38 % |
| No `edit_placement` in the engine | No card | |
| A job runs | Opens as usual | Controls disabled the way `locked` disables them today |

### Copy

| Where | Text |
| --- | --- |
| Label | `Expert` |
| `?` of the card (new) | `Where the parts of the edit model run and how much GPU memory an edit may take. Automatic suits almost every computer; change these when an edit is slow or runs out of memory.` |
| Row button, spoken | `Expert: {summary}. Change` |
| Summary, nothing changed | `Automatic` |
| Summary, changes | `Text encoder on the CPU`, `Text encoder on the GPU`, `VAE on the CPU`, `VAE on the GPU`, `GPU memory up to 11 GB`, `Any edit size`, `Models larger than the GPU` (was `Models above GPU size`) |
| Summary, model runs on the CPU | `Runs on the CPU` |
| Cells | `Automatic`, `GPU`, `CPU` |
| Ticks | `Allow any edit size`, `Allow models larger than the GPU` (was `Let me try edit models above my GPU's size`) |
| `?` of the second tick | Today's text with `your GPU's minimum` changed to `the GPU`; the rest stays |
| Other `?` texts | Unchanged |
| Buttons | `Change…`, `Done`, `Reset to automatic` |
| `title` on disabled controls | `Mage-Flow runs on the CPU on every computer.` (unchanged) |

### Behaviour

1. Closed at every start, as today. A click anywhere on the card opens it.
2. The editor opens in place. The memory line moves down by the editor's height; nothing above
   it moves.
3. Every change is saved at once with the payloads of today (the `on:change` handlers at
   `AdvancedSettings.svelte:257, 281, 301, 315, 335`). There is nothing to confirm; `Done` only
   closes.
4. `Reset to automatic` sends today's reset payload (`AdvancedSettings.svelte:351`) and leaves
   the editor open.
5. Ticking `Allow any edit size` keeps the size that is shown, as today. The `Edit size` list
   above changes at once; see Part 2 for its words.
6. The summary is `editExpertChanges(expert)` joined with ` · `. For a model that runs on the
   CPU, `Runs on the CPU` comes first and the placements are left out, as `editExpert` already
   forces them to `auto`.
7. Switching the model while the editor is open keeps it open and redraws the rows.

### Motion

None. The editor replaces the row without a transition, like the Name editor.

### Keyboard and accessibility

- The closed card is one button (`id="edit-expert"`, `aria-expanded="false"`); `Change…` is its
  visible affordance and not a second tab stop. The `?` stays its own stop.
- Opening moves focus to the chosen cell of `Text encoder`; for a model that runs on the CPU,
  to `Done`. `Done` or Escape closes and puts focus back on the card's button.
- Each joined control is a `radiogroup` named by its label (`aria-labelledby`); the cells are
  `radio` with `aria-checked`. Left and Right move and choose; Tab enters on the chosen cell.
- Ids stay: `edit-text-encoder` and `edit-vae` (now on the group), `edit-vram-limit`,
  `edit-any-size`, `edit-over-minimum`, `edit-expert-reset`. New: `edit-expert-done`.
- The summary is part of the button's name, so a change is announced when the card is focused.
- Disabled cells keep the 38 % of the house; the chosen `CPU` cell keeps its `--raised` ground,
  so the answer is readable in both palettes.

### What the window needs from the host

Nothing new. Every value comes from `editExpert` (`lib/editing.ts:561`) and the settings that
exist.

---

## Part 2. Memory notes

Since 0.7.1 a card of 4 or 6 GB can edit, and a tick lets a model through that is larger than
the card (`f0344017`). Since `09ce1060` an edit size is checked against system memory, a short
moment of free memory gives a soft warning, and an own model gets an estimate. The checks are
right. The words for them were added place by place.

### What is wrong today

See `08-today-memory-notes-*.png`, `10-today-library-*.png`, `12-today-own-model-*.png`.

| # | What | Where |
| --- | --- | --- |
| 1 | One fact up to four times in the panel. Free memory short: the Model note (`Compact · May not fit right now`), the chosen size (`512 px · may not fit right now`), an amber note under `Edit size`, and the note above Start | `EnhancePanel.svelte:2072-2092, 2281-2298`; `AdvancedSettings.svelte:112-156` |
| 2 | The size list has eight endings and drops `longest edge` in half of them: `· longest edge`, `· longest edge · needs more memory`, `· longest edge · needs more system memory`, `· longest edge · may not fit right now`, `· may not fit right now`, `· needs more system memory`, `· may not fit`, `· may not fit system memory`. A long one is cut off in the closed list (`512 px · needs more system …`) | `AdvancedSettings.svelte:115-131` |
| 3 | A grey paragraph under `Edit size` about a size that is not chosen (`1024 px needs about 17 GB of system memory; this computer has 16 GB.`) while 512 px is chosen and fine. It also shows on a Mac | `AdvancedSettings.svelte:145-155` |
| 4 | `May not fit your GPU`: "your", where every other note says "this computer". Doubled as `May not fit your GPU · May not fit right now`. `8 GB` beside `5.0 GB` | `EnhancePanel.svelte:2076-2084, 2281-2287`; `ModelLibrary.svelte:2829-2831` |
| 5 | A blocked model says it three times, and the last one ends in `Change….` | `EnhancePanel.svelte:2271-2273`; `App.svelte:1083` (`editBlockMemoryMessage`) |
| 6 | Model library, 4 GB card, tick on: the Quantisations list says `Too heavy` for all seven sizes, also for the three that can be used and for the chosen one, while `Use for this job` is enabled and the family strip dims only the other four | `ModelSizes.svelte:14-18`; `lib/families.ts:120`; `ModelLibrary.svelte:384` (`editCannotUse`) |
| 7 | `Use your own edit model`: the estimate is one run-on line (`May not fit your GPU · NVIDIA GeForce GTX 1650 (CUDA) has 4 GB.`) without what the model needs, in six variants with three different styles | `CustomEditModelModal.svelte:279-336` |

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Rule | One fact, one place | The same sentence four times reads as four problems |
| Model note | Says what holds for the model on this computer: `{variant} · {fit} · Expert settings`. The fit word is left out when the model fits. Nothing about "right now" and nothing about a size | It sits beside the model's name |
| New fit word | `Larger than this GPU` for a model the tick lets through. It replaces `May not fit your GPU` everywhere | It states the fact; the risk is said once, in the note above Start |
| Size list | Each size has one ending. `· longest edge` when it can be chosen without a warning. Otherwise the reason takes its place: `· needs more GPU memory`, `· needs more system memory`, `· needs more memory` (Mac), or `· may not fit` when Expert lets it through | Short enough to fit the closed list; the unit is explained once by the sizes that fit |
| Notes in Advanced | None. The three paragraphs under `Edit size` go | Rows in Advanced stop moving when memory changes |
| Note above Start | One note for the chosen model and size, in one form, whole GB. First match wins: blocked, free memory short, size above system memory, model larger than the GPU, size above the recommended one | It is beside the button the note is about |
| Library | The size list and the fit line say `Larger than this GPU` (amber dot) for a size the tick lets through; `Too heavy` only when it cannot be used | The list then agrees with the strip and the button |
| Own model | One fit line: dot, verdict, what it needs against what is there, the size it edits at. Same words as the library | One form in place of six |

### Layout

The Edit panel with a model larger than the card (`09`, first column):

```
 MODEL
 Edit    Qwen Image Edit 2511      Change…
         Compact · Larger than this GPU ·
         Expert settings
 ─────────────────────────────────────────
 Advanced               Size, steps, seed ^
 Edit size ?  [ 512 px · longest edge   ▾]
 Steps ?   Seed ?
 …
 ─────────────────────────────────────────
 Larger than this GPU: needs 8 GB, the card
 has 4 GB. The edit may be very slow or run
 out of memory.
 [              Edit selected             ]
```

### Copy

Model note (`EnhancePanel.svelte:2072-2092`):

| Case | Today | New |
| --- | --- | --- |
| Fits | `Compact` | Unchanged |
| Needs most of the memory | `Compact · Needs most of the memory` | Unchanged |
| Larger than the card, allowed | `Compact · May not fit your GPU` | `Compact · Larger than this GPU` |
| The same, free memory short | `Compact · May not fit your GPU · May not fit right now` | `Compact · Larger than this GPU` |
| Free memory short | `Compact · May not fit right now` | `Compact` |
| Chosen size above system memory | `Compact · Needs more system memory` | `Compact` |
| Blocked | `Balanced · Too heavy for this computer` | Unchanged |

Size list (`AdvancedSettings.svelte:112-131`):

| Case | Today | New |
| --- | --- | --- |
| Can be chosen | `512 px · longest edge` | Unchanged |
| Above the recommended size, off; the card is the limit | `768 px · longest edge · needs more memory` | `768 px · needs more GPU memory` (on a Mac `· needs more memory`) |
| Above the recommended size, off; system memory is the limit | `1024 px · longest edge · needs more system memory` | `1024 px · needs more system memory` |
| Above the recommended size, off, and free memory is short | `768 px · longest edge · may not fit right now` | The ending of its lasting reason, one of the two above |
| Let through by `Allow any edit size` | `· may not fit`, `· may not fit system memory`, `· may not fit right now` | `768 px · may not fit` for all three |
| Recommended or smaller, free memory short | `512 px · may not fit right now` | `512 px · longest edge` |
| The smallest size, when even it is above system memory | `512 px · needs more system memory` | `512 px · longest edge`. The model is what does not fit; the Model note and the note above Start say so |

Note above Start (`EnhancePanel.svelte:2271-2299`), one `p.inline-warning` with `role="status"`:

| Order | Case | Text |
| --- | --- | --- |
| 1 | Blocked, Start is off | `{model} needs about 20 GB of system memory; this computer has 16 GB. Choose a smaller model.` |
| 2 | Free memory short | `512 px needs about 8 GB of system memory and about 5 GB is free right now. Close other apps, or start anyway.` |
| 3 | Chosen size above system memory | `1024 px needs about 17 GB of system memory; this computer has 16 GB. The edit may be very slow or run out of memory.` |
| 4 | Model larger than the card | `Larger than this GPU: needs 8 GB, the card has 4 GB. The edit may be very slow or run out of memory.` |
| 5 | Chosen size above the recommended one | `1024 px is above the 512 px LocalSR recommends here. The edit may be very slow or run out of memory.` (new) |

Model library:

| Where | Today | New |
| --- | --- | --- |
| Size list, right end (`ModelSizes.svelte:14-18`) | `Too heavy` | `Larger than this GPU` when the size can be used; `Too heavy` when not |
| Fit line (`ModelLibrary.svelte:2818-2840`) | `May not fit your GPU · NVIDIA GeForce GTX 1650 (CUDA) has 4 GB` | `Larger than this GPU · needs 8 GB, the card has 4 GB` |
| | `May not fit your GPU · May not fit right now (5.0 GB available)` | `Larger than this GPU · about 5 GB of system memory free right now` |
| | `May not fit right now · needs about 9 GB of system memory (8.9 GB available)` | amber dot, `Fits this computer · needs about 9 GB of system memory, about 8 GB free right now` |
| | `Too heavy for this computer · …` | Unchanged |

`Use your own edit model` (`CustomEditModelModal.svelte:279-336`), one `.fit` line:

| Case | Text |
| --- | --- |
| Fits | green dot, `Fits this computer · needs about 6 GB of GPU memory · edits at 1024 px` |
| Needs most of the memory | amber dot, `Needs most of the memory · needs about 11 GB, the card has 12 GB · edits at 768 px` |
| Larger than the card, allowed | amber dot, `Larger than this GPU · needs about 8 GB, the card has 4 GB · edits at 512 px` |
| Free memory short | the line of its case, then ` · about 5 GB free right now` |
| Too heavy | amber dot, `Too heavy for this computer · needs about 20 GB of system memory, this computer has 16 GB` |

On a Mac `the card` is `this Mac` and `GPU memory` is `memory`.

### Behaviour

1. The Model note follows the model and the Expert ticks only. It does not change with free
   memory or with the size.
2. The size list follows the model, the Expert settings and the computer's total memory. It
   does not change with free memory, so the list is the same before and after `Refresh`.
3. The note above Start is worked out from the chosen model and size and is the only place
   that follows free memory. It comes and goes with `Refresh` and with the live reading.
4. No rule about what may start changes. A warning never turns Start off; only case 1 does,
   as today.
5. All memory figures in notes are whole GB with `about`. Free memory is rounded down
   (`availableGbText`, `lib/editing.ts:842`, has one decimal today), so it never reads the same
   as the need it falls short of.

### Keyboard and accessibility

- The note above Start keeps `role="status"`; with one note there is one announcement.
- A size that is off stays a disabled `option` with its reason in its text, as today.
- The library's size buttons carry the fit word in their spoken name (`ModelSizes.svelte`,
  `name`), so `Larger than this GPU` is read with the size.

### What the window needs from the host

Nothing new. `editSizeAssessment`, `editSystemMemoryState`, `editModelOverMinimum`,
`editRecommendedSize` and `editNeededMemory` give every figure used above.

---

## Part 3. Compare on small windows (a separate decision)

A user on a small laptop asked for a way to collapse the original in Compare, so the results
get its room when comparing models, without making the window bigger. Not built. This part can
be left out of 0.7.2 without touching Parts 1 and 2.

### What is wrong today

See `14-today-compare-*.png`: the original and two results in Boxes.

| Window | Canvas | Each picture (3:2) |
| --- | --- | --- |
| 880 × 640 | 880 × 367 | about 236 × 157 |
| 1024 × 700 | 748 × 427 | about 281 × 187 |
| 1280 × 800 | 664 × 579 | about 332 × 221 |

- Three slots are drawn two across in two rows with one cell empty (`boxColumns`,
  `lib/compareOutputs.ts:136-139`). The original takes a quarter of the canvas for the whole
  session, though it is looked at now and then.
- Two slots are always side by side (`count <= 2` returns `count`), also when the canvas is
  taller than it is wide per picture, as at 1280 px with all three panes.
- The Preview tab has `Original · Split · Enhanced` and "hold M for the original"
  (`PreviewPane.svelte:333-371`). Compare has neither.

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Hiding | In Boxes, the original's chip gets a show/hide button beside its `×`. Hidden, its box is not drawn and the others take the room | The chip is the slot's handle; it already holds remove and move |
| The hidden chip | Stays in the bar, dimmed with the look slots 3 and 4 have in Slider (`.compare-slot.resting`). Slot numbers do not change | The slot is not gone; numbers on boxes and details stay true |
| Looking at it | While the original is hidden, holding M shows it in every box at the same zoom and pan | The key the Preview uses; no relayout to check a detail |
| Arrangement | Boxes picks the number of columns that gives the largest pictures for the shape of the media. A stacked arrangement must be at least 15 % larger to win | Two landscape pictures stack in a tall canvas; the 15 % keeps the grid from flipping while the window is resized |
| Slider | No button. The slider needs slots 1 and 2 | |
| Remembering | Shown again each time Compare is opened with new picks; not a setting | It is a view state, like the layout (`compareLayout`, `App.svelte:326`) |
| Videos | The button works; M does not show the original in this release | Space and the arrow keys already drive video compare |

What it gives, original and two results:

| Window | Today | Original hidden | Gain in width |
| --- | --- | --- | --- |
| 880 × 640 | 236 × 157 | 440 × 293, side by side | +86 % |
| 1024 × 700 | 281 × 187 | 374 × 249, side by side | +33 % |
| 1280 × 800 | 332 × 221 | 395 × 263, stacked | +19 % |

With the original and one result, the result gets the whole canvas. With the original and three
results nothing grows: three boxes stay two across. The button is offered all the same, so it is
always in the same place.

### Layout

```
 Preview  Compare  Cliffs.jpg ?                    Slider  Boxes
 [1 Original ⦰ ×]  [2 SPAN ×4 ×]  [3 HAT-S ×4 ×]
 ┌ 2 SPAN ×4  Quick · 4× · 9 s ────────────────────────────────┐
 │                       picture                               │
 ├ 3 HAT-S ×4  Best · 4× · 1:04 ───────────────────────────────┤
 │                       picture                               │
 └──────────────────────────────────────────────────────────────┘
```

The button is a 13 px eye, crossed out while the original is hidden, in a `.slot-remove` cell.

### Copy

| Where | Text |
| --- | --- |
| Button, original shown | spoken `Hide the original from the boxes`; `title` `Hide the original, so the results get its room` |
| Button, original hidden | spoken `Show the original in the boxes`; `title` `Show the original · hold M to look at it` |
| `?` beside the file name | today's sentence, then `Hide the original with the eye on its slot; hold M to look at it.` |

### Behaviour

1. The button exists in Boxes when one slot is the input itself and at least one other slot is
   there. Switching to Slider shows the original again.
2. Hiding redraws the boxes at once. Zoom and pan are kept.
3. M down shows the original in every box; M up shows the results again. It does nothing while
   a text field has focus, and nothing when a result has a different framing from the original.
4. Removing the original's slot removes the button. Removing the last result shows the original
   again.

### Keyboard and accessibility

- The button is a toggle (`aria-pressed`) in the tab order of its chip, before `×`.
- While M is held, a line with `role="status"` that is not drawn says `Showing the original`.
- The hidden chip keeps its text at the contrast `.resting` has today.

### What the window needs from the host

Nothing. The original's picture is already loaded for its slot.

---

## What may not work as drawn

- **Expert at 125 %.** The label column grows and the three cells get about 56 px each for
  `GPU` and `CPU`. It fits in `06`, state 10, at 340 px. If a translation makes `Automatic`
  longer, the first cell needs more than `1.5fr`.
- **The summary can be three lines** when all five things are changed (`06`, state 9). It
  wraps; it is not cut.
- **The Model note still takes two lines** when it has a fit word and ` · Expert settings`
  (`Compact · Larger than this GPU · Expert settings`). It did before.
- **`<slot />` in `RunSettings`.** The component is written with `export let`, where a default
  slot works. If it is moved to runes first, the slot becomes a `children` snippet.
- **Focus on open.** Moving focus into the editor may scroll the panel in a short window.
  `scrollIntoView({ block: 'nearest' })` on the card after opening keeps `Done` in view.
- **Note 5 above Start is new.** Today a size let through by `Allow any edit size` has no note
  at all. If it reads as nagging, drop case 5 and keep ` · may not fit` in the list.
- **Compare: boxes are placed by script.** A box gets its picture's place from `cell`
  (`ComparePane.svelte:882-884`, `boxStyle`), so hiding a box by CSS does not refit the others.
  The list of boxes itself has to leave out the original.
- **Compare: M with different framing.** An edit that changed the framing cannot stand in for
  the original in the same box. M does nothing there.
- **Compare: the 15 %.** It is a guess from three window sizes. If the grid still flips while
  resizing, keep the arrangement until the pointer is released.

## Implementation checklist

### Window

| File | Change |
| --- | --- |
| `src/RunSettings.svelte:207-208` | A default `<slot />` after `Safe memory mode` and before `<div class="hardware-card">` |
| `src/AdvancedSettings.svelte:209-218` | Put the Expert card inside `<RunSettings>…</RunSettings>` |
| `src/AdvancedSettings.svelte:219-360` | Replace the disclosure and `.expert-controls` by `.expert-card`: the closed row (`.directory-field` with `.directory-hit#edit-expert`) or `.expert-editor`. Lists for `edit-text-encoder` and `edit-vae` become `.seg-inline.placement` radio groups with the same save calls. New label at `:339`. `Done` gets `id="edit-expert-done"`. New `HelpTip` for `Expert` |
| `src/AdvancedSettings.svelte:238` | The summary: `Runs on the CPU` and `expertChanges` joined with ` · `, else `Automatic` |
| `src/AdvancedSettings.svelte:112-131` | The size list's endings as in the Copy table of Part 2 |
| `src/AdvancedSettings.svelte:135-156` | Remove the three notes under `Edit size` |
| `src/lib/editing.ts:635` | `editExpertChanges`: `Models larger than the GPU` |
| `src/EnhancePanel.svelte:2072-2092` | Model note: `Larger than this GPU`; no `May not fit right now`, no `Needs more system memory` |
| `src/EnhancePanel.svelte:2271-2299` | One note above Start, in the order of the Copy table; add case 5 with `editRecommendedSize` |
| `src/lib/editing.ts:842` | `availableGbText`: whole GB, rounded down |
| `src/App.svelte:1083` | `editBlockMemoryMessage`: end with `Choose a smaller model.` |
| `src/lib/families.ts:18, 120` | `SizeLine.fit` gets `'over_gpu'`; the edit lines take it from the context |
| `src/ModelLibrary.svelte:1009, 384` | The context's `editFit` answers `'over_gpu'` when the fit is `too_heavy` and `editCannotUse` is false; `:1040` treats it like `too_heavy` |
| `src/ModelSizes.svelte:14-18` | `FIT_TEXT.over_gpu = 'Larger than this GPU'` |
| `src/ModelLibrary.svelte:2818-2840` | The fit line's words as in the Copy table |
| `src/CustomEditModelModal.svelte:279-336` | One `.fit` line in place of the six variants |
| `src/ComparePane.svelte:1226-1276` | The show/hide button in the original's chip; `class:resting` also when it is hidden |
| `src/ComparePane.svelte:878-884` | `boxes` leaves out a hidden original; `boxColumns` gets the media's shape |
| `src/ComparePane.svelte:1132` | `windowKey`: M down and up while the original is hidden |
| `src/lib/compareOutputs.ts:136-139` | `boxColumns(count, stageWidth, stageHeight, aspect)`: the columns with the largest picture, stacked only from 15 % |
| `src/styles.css:3184-3186` | Remove `.expert-controls .link-button`; add the CSS below |

### Tests

Vitest:

| File | Change |
| --- | --- |
| `src/AdvancedSettings.test.ts:169` | The closed card shows `Automatic`, then the change's words (not `Changed`) |
| `src/AdvancedSettings.test.ts:185, 215` | Radio groups for both placements; the new tick label; saving by clicking a cell |
| `src/AdvancedSettings.test.ts:288, 310` | Mage-Flow: cells disabled, `CPU` checked, summary `Runs on the CPU` |
| `src/AdvancedSettings.test.ts:344` | The new endings; no paragraph under `Edit size` |
| `src/AdvancedSettings.test.ts` | New: `Done` and Escape close and return focus; reset disabled when nothing is changed |
| `src/AdvancedHelpTips.test.ts:76-112` | `Expert` joins the tips; the new tick label at `:93` |
| `src/RunSettings.test.ts` | New: slot content is drawn before `.hardware-card`; nothing is drawn without it |
| `src/App.test.ts:950-951, 968, 980-988` | `Larger than this GPU` in the Model note and the note above Start; the new tick label |
| `src/lib/editing.test.ts:230` | `Models larger than the GPU` |
| `src/ModelLibrary.test.ts:506, 513-523` | The new fit lines (`8.9 GB available` becomes `about 8 GB free right now`); new: an allowed size reads `Larger than this GPU` in the list, a blocked one `Too heavy` |
| `src/CustomEditModelModal.test.ts` (new) | One `.fit` line per case of the Copy table |
| `src/lib/compareOutputs.test.ts` | New: `boxColumns` for two 3:2 pictures at 664 × 579 (1), 748 × 427 (2), 880 × 367 (2); three and four slots unchanged |
| `src/ComparePane.test.ts` | New: the button only in Boxes with an original; hiding removes its box and keeps the numbers; Slider shows it again |

Playwright:

| File | Change |
| --- | --- |
| `e2e/edit-expert.e2e.ts:50` | Rows above the card stay where they are when it opens; the memory line moves |
| `e2e/edit-expert.e2e.ts:78` | 880 × 640 at 125 %: no cell or label is cut |
| `e2e/edit-expert.e2e.ts:131-138` | The summary's words in place of `#edit-expert small` = `Changed` |
| `e2e/edit-expert.e2e.ts:160, 190, 201` | Cells in place of lists; Mac and Mage-Flow as in the States table |
| `e2e/edit-expert.e2e.ts:228` | A focus ring on the card, each cell, the list, both ticks, reset and `Done` |
| `e2e/screens.e2e.ts:922-924` | The shot `edit-expert-windows` opens the card |
| `e2e/compare-original.e2e.ts` (new) | Hide the original at 1280 × 800: the two boxes stack. At 1024 × 700 and 880 × 640 they stay side by side. M shows the original |

## Proposed CSS

Only tokens that exist. `.name-editor-head` is the class of the Name editor in
`072-edit-and-save.md`.

```css
/* Edit's Expert: a card in the grammar of Save to and Name */
.expert-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--recess);
}
.expert-card > .directory-field {
  border: 0;
  background: transparent;
}
.expert-card .expert-summary {
  white-space: normal;
  overflow-wrap: anywhere;
  line-height: 1.4;
}
.expert-card .expert-summary.changed {
  color: var(--text);
}
.expert-editor {
  display: grid;
  gap: 8px;
  padding: 7px 9px 9px;
}
.expert-grid {
  display: grid;
  grid-template-columns: minmax(82px, max-content) minmax(0, 1fr);
  align-items: center;
  gap: 6px;
}
.expert-grid .label-with-tip {
  color: var(--secondary);
  font-size: calc(11px * var(--ui-scale));
  white-space: nowrap;
}
.expert-grid select {
  background-color: var(--base);
}
.seg-inline.placement {
  grid-template-columns: 1.5fr 1fr 1fr;
  background: var(--base);
}
.seg-inline.placement button {
  min-height: 28px;
  padding: 0 4px;
  font-size: calc(11.5px * var(--ui-scale));
}
.seg-inline.placement button:disabled {
  opacity: 0.38;
  cursor: not-allowed;
}
.expert-checks {
  display: grid;
  gap: 2px;
  padding-top: 7px;
  border-top: 1px solid var(--border);
}
.expert-checks .check-row {
  margin: 3px 0;
}
.expert-foot {
  display: flex;
  justify-content: flex-end;
  margin: 0;
  min-height: 16px;
}
.expert-card .expert-foot .link-button {
  color: var(--secondary);
  font-size: calc(11px * var(--ui-scale));
}
.expert-card .expert-foot .link-button:where(:not(:disabled)):hover {
  color: var(--text);
}

/* Every ticked row: the ? sits on the middle of its one-line label */
.check-line > .check-row {
  align-items: center;
}

/* Your own edit model: the verdict is the library's fit line */
.custom-edit-modal .fit {
  margin: 12px 0 0;
}

/* Compare: the original can rest in Boxes */
.compare-slot .slot-rest {
  display: grid;
  place-items: center;
}
.compare-slot .slot-rest[aria-pressed='true'] {
  background: transparent;
  color: var(--text);
}
```

## Later

- The details strip under Compare takes about 75 px at every width. A way to fold it would
  give more than hiding the original does at 880 px.
- Hiding any slot, not only the original.
- The Media list beside Compare at 1024 px could fold while Compare is open.
- `Download` stays enabled in the library for a size that is too heavy for this computer.
  Whether that is wanted was not looked at here.

## Decisions by the owner (2026-12-09)

1. Parts 1, 2 and 3 are built for 0.7.2, as drawn.
2. Expert sits above the memory line, as drawn.
3. The words stay as proposed: `Allow models larger than the GPU`, `Larger than this GPU`.
4. Case 5 (a note above Start for a size let through by `Allow any edit size`) is not built in
   0.7.2: it moves to the next release, and such a size gets no note for now.
5. Compare: the eye on the original's chip, as drawn; Slider stays as it is. The user's point was
   not having to maximise the window to compare.
