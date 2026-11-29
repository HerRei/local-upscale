# Edit recipes and batches, and the portable version

Build spec for LocalSR 0.7.0, on `w/070-editbatch` (from `rc/0.7.0`). Line numbers refer to
`c4e30423`; every reference also names its function, selector or text. Paths are relative to
`desktop/` unless they start with `docs/`, `src/localsr/`, `scripts/`, `ci/` or `tests/`. Site
paths start with `localsr.com/` and refer to `921edff` of that repository
(`~/Projects/Websites/localsr.com`). Layout notation as in `enhance-panel.md`: 340 px panel,
16 px padding.

Two parts, independent of each other, both asked for on GitHub:

- **Part A (#199).** An Edit can be saved as a recipe, and one instruction can run on every
  photo in the list.
- **Part B (#200).** The portable version: what the app shows when it runs as a portable copy,
  how it updates, what it says when its folder cannot be written, and the entries on the
  download page. The host work (the marker, the folder, the zips) is another task; only what is
  visible is specified here, plus a list of what the visible parts need from it.

The worker protocol does not change in either part. The settings file gains six optional fields
on a recipe. `start_edit` and `estimate_edit` gain one optional argument. The snapshot and the
update status gain one optional field each.

---

## Part A: Edit recipes and Edit batches

### What exists and is not rebuilt

| Thing | Where |
| --- | --- |
| The Recipes menu, the Recipes library, pins, recent, `Update “<name>”`, ⌘3 to ⌘9 | `previews-and-recipes.md`, section 5; `src/RecipesMenu.svelte`, `src/RecipesLibrary.svelte`, `src/lib/recipeList.ts`, `src/lib/recipes.ts` |
| The two start buttons for several inputs, `Only this one` and `Upscale all 52` | `scopeChoice`, `src/App.svelte:1171-1176`; the buttons, `:5967-5986`; `startScope`, `:2935-2946`; `allPhrase`, `:1867-1869` |
| The list is the batch: `Add files…`, `Add folder…`, a dropped folder | `src/MediaQueue.svelte:183-185`; `addFolder`, `App.svelte:3375-3392` |
| A row's state in the Inputs list: `Queued`, `Running · 38%`, `Saving…`, `Done · 2 min 5 s` | `rowRun`, `src/lib/rowRun.ts:37-74` |
| The queue in the status bar: ` · 10 queued`, `Current item`, `Whole queue`, `Next:` | `App.svelte:5805`, `:5855-5868`; `queueTiming`, `src/lib/queue-timing.ts:9` |
| `Cancel queue`, `Cancel runs for this photo`; finished results stay | `App.svelte:5932-5944`; `cancel_jobs_checked`, `src-tauri/src/commands.rs:2265` |
| One edit: the request, its checks, the output name, the time after two runs | `makeEditInput`, `App.svelte:4399-4417`; `start_edit_checked`, `commands.rs:83-196`; `estimate_edit_checked`, `:213`; `edit_profile`, `src-tauri/src/queue_timing.rs:147` |
| Quality `Quick` / `Best`, Steps, Edit size, Seed, Expert | `fast-edit-and-large-marks.md`, Part 1; `edit-expert.md` |

Today Edit refuses both things on purpose. The menu's save is off in Edit (`canSave`,
`src/EnhancePanel.svelte:495`) and the host refuses a recipe whose task is not `upscale`,
`denoise` or `video` (`save_recipe_checked`, `commands.rs:1226`). With several photos the bar
shows one button with the `title` `Edit processes only “photo.png”; batches are not supported
yet.` (`scopeChoice`, `App.svelte:1174`; `singleHint`, `:1835-1838`), and the host takes one
photo and an empty queue (`start_edit_checked`, `commands.rs:88`, `ensure_queue_idle`).

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| Where an Edit is saved | `Recipes ▾ › Save current as recipe…`, the entry that is there, now enabled in Edit. No second control beside `What to change`. | The issue asks for it "under What to change". The menu sits three rows above the field, and `Examples ▾` already holds the label row. One place to save for both tasks. |
| What an Edit recipe stores | The instruction, the edit model (the exact bundle), Quality when the model has the row, Steps, Edit size and Seed. | These six decide the picture. With all six, the same recipe on the same photo gives the same result, which is what "a specific edit" means. |
| The model: bundle, not family | The saved bundle id, as an Enhance recipe stores its model ids. Nothing is swapped when the recipe is applied. | Another quantisation of the same family gives another picture for the same seed. If the bundle is too heavy for this computer, the panel says so in the words it has (`editBlockReason`, `App.svelte:804-819`), the user picks another under `Change…`, and `Update “<name>”` saves that. |
| Seed | Stored. | Without it a recipe cannot repeat its result. Trying another seed after applying shows `Update “<name>”`, which is true: the recipe no longer describes what will run. |
| Expert settings | Not stored: Text encoder, VAE, GPU memory, Allow any edit size. Applying a recipe leaves them as they are. | They describe one graphics card, not an edit (`edit-expert.md`, "GPU memory on a Mac"). A recipe that moved the text encoder to the CPU would make every edit several times slower without a word. The saved Edit size is still held to what this computer can run (`editSizeFor`). |
| Save to, hardware | Not stored. | As for every recipe and workflow: they belong to the computer and the user (`previews-and-recipes.md`, "Workflows and output"). |
| Where Edit recipes are listed | In the same menu and the same library, under `My recipes` and `Photo`. No new rail entry. Their second line starts with `Edit · `. | The rail sorts by what a recipe can be applied to, and an Edit recipe is applied to a photo. A fifth rail entry would stand at `0` for most people. |
| Applying one | Switches the task to Edit, replaces the instruction and sets the model and the four values. Starts nothing. | As every recipe. The text is replaced through the field's own editing, so ⌘Z brings the old text back, as with a prompt example. |
| Built-in Edit recipes | None. | Of the five tested prompts one passed on both families (E0, `previews-and-recipes.md`, section 7). It is already under `Examples ▾`. |
| How photos are chosen for a batch | The Inputs list is the batch. `Only this one` edits the open photo, `Edit all 12` every photo in the list. No tick boxes, no multi-selection. | The existing two buttons, unchanged. A subset is made by adding only those files or removing rows, as for an upscale. |
| The buttons | `Only this one` and `Edit all 12`, with the same order, classes and rules as `Upscale all 52`. | Reuse. `allPhrase` already yields the label. |
| One job per photo | The host queues one edit job per photo, in list order. | Each photo then has its own row state, its own result and its own failure, and the queue, the times and Cancel work as they do for photos. |
| Seed in a batch | The same seed for every photo: the number in the Seed field. | The result for a photo is then exactly what `Only this one` gives with the panel as it stands. One test edit shows what the batch will do to that photo, and a photo can be redone alone and come out the same, or with another seed on purpose. A seed has no meaning across different photos, so counting it up per photo would add nothing and take this away. Not measured: whether one seed also makes a look more even across a folder. |
| Quality in a batch | The Quality row as it stands when Start is pressed, for all photos. LocalSR never switches it for a batch. | One edit and twelve edits follow one rule. The cost line shows what the choice costs. |
| Memory | Edits run one after another. Each loads the model, runs and releases it. | That is how the engine runs an edit: one runtime process per job (`run_edit_job`, `src/localsr/core/image_edit.py:786`). The engine checks free memory before every one. Keeping the model loaded across a batch is under "Later". |
| A failed edit | The queue goes on with the next photo, as it does after any failed job. `Last error` shows the failure. | One photo the model cannot handle must not cost the other eleven. |
| Stopping | `Cancel queue` stops the running edit, drops the waiting ones and keeps every finished result. `Cancel runs for this photo` drops one. No "keep the finished part" question. | Photo batches do the same. A stopped edit has no finished part: the host answers no for an edit request (`job_can_keep_partial`, `src-tauri/src/worker.rs:1179-1199`), so the question never opens (`cancelWork`, `App.svelte:4572-4595`). |
| Output names | Unchanged: `<name>_localsr_edit_<8 characters>.png` in the `Save to` folder (`commands.rs:179`). | Every edit is a new picture. Running the batch again with another seed or instruction must add files, never replace them. Sorted by name, the results keep the order of the originals. |
| Time | `about 28 min for 12 edits` on the cost line, once this computer has measured every size in the batch twice. The count is new and shows only for a batch. | An edit takes minutes, and without the count the line reads the same for one photo and for twelve. The time rule is the existing one (`fast-edit-and-large-marks.md`, "Time"). |
| Adding photos to a running Edit batch | Not offered, as today (`canAppendToQueue`, `App.svelte:1181-1182`). | The host starts an edit only on an empty queue. See "Later". |
| Which scope ⌘R repeats | The one used last, shared with Upscale (`batch_mode`). | One rule for File › Start (`startScope`, `:2933`). The two buttons always say what each does. |

### Layout

The Recipes menu with one Edit recipe and one Enhance recipe, a photo open, Edit active:

```
┌────────────────────────────┐
│ ✓ Colourise prints       ⌃ │
│   Edit · Add natural colo… │
│   Phone photos             │
│   Noise → Upscale 4×       │
│ ────────────────────────── │
│ Browse recipes…            │
│ ────────────────────────── │
│ Save current as recipe…    │
└────────────────────────────┘
```

The Recipes library, an Edit recipe selected. The rail is as today; the recipe counts under
`My recipes` and `Photo`:

```
├──────────────┬────────────────────────────────────────────┬─────────────────────────────┤
│ My recipes 24│ [ Search recipes                         ] │ Colourise prints          ⌃ │
│ Recommended 4│ ────────────────────────────────────────── │ Edit recipe                 │
│ ──────────── │ ⌃ Colourise prints                 Active  │                             │
│ Photo      20│   Edit · Add natural colour to this bla…   │ What to change              │
│ Video       8│ ⌃ Phone photos                             │ Add natural colour to this  │
│              │   Noise → Upscale 4×                       │ black-and-white photo. Keep │
│              │   Remove the date stamp          12.4 GB   │ the faces, the lighting and │
│              │   Edit · Remove the date stamp in the…     │ every detail unchanged.     │
│              │   …                                        │                             │
│              │                                            │ 1  Edit   Qwen Image Edit 2511 · Compact
│              │                                            │ Quality    Quick            │
│              │                                            │ This run   512 px · 4 steps · Seed 42
│              │                                            │ Nothing to download         │
│              │                                            │                             │
│              │                                            │ [ Apply ]  [ Unpin ]        │
│              │                                            │ Duplicate · Rename · Delete │
└──────────────┴────────────────────────────────────────────┴─────────────────────────────┘
```

The instruction is shown in full, in `--text`, under the grey label `What to change`. It
scrolls inside its block from the ninth line on; the rest of the pane does not move.

Edit with twelve photos in the list, everything installed, two Quick edits measured. The panel
is pixel for pixel today's; only the foot's line and the bar's buttons differ:

```
│ Advanced                         Size, steps, seed ⌄ │
╞══════════════════════════════════════════════════════╡
│ about 28 min for 12 edits                            │
└──────────────────────────────────────────────────────┘
 status bar:           [ Only this one ] [ Edit all 12 ]
```

After `Only this one` was used last, the foot reads `about 2:20`, as for one photo.

The model installed, the Lightning file not:

```
│ about 28 min for 12 edits       850 MB to download ? │
 status bar:  [ Only this one ] [ Download 850 MB, then edit all 12 ]
```

While the batch runs. Rows and bar are the ones a photo batch has:

```
 Inputs                                  status bar
 ┌──────────────────────────────┐        ● Editing · 38% · 10 queued
 │ IMG_2041.jpg  Done · 2 min 5 s│        Qwen Image Edit 2511 · …
 │ IMG_2042.jpg  Running · 38%  │        Current item: ≈ 1:20 · Whole queue: ≈ 24 min
 │ ▓▓▓▓▓▓▓░░░░░░░░░░░░░░░░░░░░░ │        Next: IMG_2043.jpg · ≈ 2:20
 │ IMG_2043.jpg  Queued         │        [ Cancel runs for this photo ] [ Cancel queue ]
 │ …                            │
 └──────────────────────────────┘
```

With one photo in the list nothing changes: one button, `Edit selected`.

### Copy

| Where | String |
| --- | --- |
| Menu, save entry in Edit with an empty instruction, disabled, `title` | `Write what to change first.` |
| Menu and library row, second line of an Edit recipe | `Edit · ` and the instruction on one line, cut after 48 characters with `…` |
| Library, under the name | `Edit recipe` |
| Library, label over the instruction | `What to change` |
| Library, step | `1` `Edit` and the model's name with its variant: `Qwen Image Edit 2511 · Compact`; your own files: `Your own edit model`; a bundle the catalog no longer has: `No longer listed` |
| Library, `Quality` | `Quick` or `Best`; the line is absent for a model without the row |
| Library, `This run` | `512 px · 4 steps · Seed 42` (the steps that will run: `editStepsFor`) |
| Library, download | `12.4 GB to download` (model and, in Quick, the Lightning file) or `Nothing to download` |
| Library, `Apply` with a video selected, `title` | `Select a photo first.` (existing) |
| Start, several photos | `Only this one` · `Edit all 12` |
| Start, several photos, something to download | `Only this one` · `Download 850 MB, then edit all 12` |
| `Edit all 12`, `title` when nothing else has to be said | `Edits 12 photos one after another, each with this instruction and seed 42.` |
| Both buttons and the single button, instruction empty, `title` | `Write what to change first.` (today the single button says `Choose or download the required models before starting.`, which is wrong for this case) |
| `Edit all 12`, videos also in the list, `title` | the existing `12 image items can be queued with this setup; select the other media type to configure it separately.` |
| Cost line, batch scope, time known | `about 28 min for 12 edits` (`formatEta`) |
| Cost line, one photo or `Only this one` used last | `about 2:20` (unchanged) |
| Seed tip (`AdvancedSettings.svelte:125-128`), added at the end | ` A batch uses this seed for every photo.` |
| Terms line of a model that needs it, batch scope | `I reviewed the <licence> and accept it for these edits.` (no catalog model needs it today) |
| Status bar, rows, Cancel | unchanged: `Editing · 38% · 10 queued`, `Queued`, `Running · 38%`, `Done · 2 min 5 s`, `Cancel queue`, `Cancel runs for this photo` |
| Start after a stop or failed photos, third button | `Edit the other 7`; `title` `Edits the 7 photos of the last batch that have no result yet, with this instruction and seed 42.` (one photo: `Edits the photo of the last batch that has no result yet, …`) |
| Removed | `Edit processes only “…”; batches are not supported yet.` and `Edit processes only the selected photo.` (`scopeHint`, `singleHint`) |

No badge and no note says that batches are new.

### States

| State | Status bar | Foot |
| --- | --- | --- |
| One photo in the list | `Edit selected`, as today | as today |
| Several photos, ready | `Only this one` · `Edit all 12` | time for the scope used last |
| Instruction empty or over 4000 characters | both disabled, `title` `Write what to change first.` | no time |
| Model or Lightning file missing | `Only this one` (`title` `Downloads 850 MB first.`, existing) · `Download 850 MB, then edit all 12` | `850 MB to download` |
| A download that Start began is running | as today: the download line, `Cancel download`; then the scope that was pressed starts | |
| A photo is still being prepared | `Edit all 12` disabled with the existing `Preparing preview… Wait for “…” before starting.`; `Only this one` follows the open photo | |
| Videos in the list | they are left out; `12` counts photos | |
| No editing device, model too heavy, runtime missing | both disabled; the existing note in the foot (`editBlockReason`) | |
| Running | rows and bar as drawn; the panel is locked (`Locked while running`); no start buttons | |
| An edit fails | its row goes back to no state; `Last error` shows the engine's text; the next photo starts | |
| Free memory too low for an edit | that edit fails at once with the engine's sentence; the next one is checked again when its turn comes | |
| `Cancel queue` | `Stopping…`, then `Cancelled`; once nothing runs no row shows a state, as after a photo batch (`rowRun`, `src/lib/rowRun.ts:64-71`); the finished files and their Outputs rows stay | |
| Finished | `Complete`; the completion note is that of the last edit | |
| Ended with some photos not done (a stop, a failure) | `Only this one` · `Edit all 12` · `Edit the other 7`, the last one primary, while the instruction, the settings and the list are the batch's | |
| A recipe whose bundle is too heavy here is applied | the panel shows it under Model with the existing foot note `… Pick a smaller model under Change….`; Start is disabled | |
| A recipe whose bundle the catalog no longer has is applied | the instruction and the four values are set; the model stays what it was | |

### Behaviour

**The recipe.** Six optional fields on `Recipe`, named as the settings they come from:

```ts
edit_prompt?: string;          // 1 to 4000 characters, as typed, trimmed
edit_model_id?: string;        // a bundle id, or '__custom__'
edit_speed?: EditSpeed;        // only when the model had the Quality row
edit_steps?: number;           // the saved number; 0 is the model's own
edit_max_dimension?: number;   // the saved size, not the one this computer allows
edit_seed?: number;
```

with `task: 'edit'`. The older required fields carry the values of a new install (`model_id:
''`, `output_scale: 4`, `tile_size: 256`, `halo: 32`, `safe_memory: false`, `output_format:
'png'`, no `stages`) and `precision: 'fp32'`, and are not read for an Edit recipe. The host
stores these whatever the window sends (`edit_recipe_checked`). They have to be values LocalSR
0.6 accepts: it applies them when such a recipe is chosen there and saves them as settings,
and its `validate_settings` refuses an empty precision, `auto`, a tile of 0 and an empty output
format (checked against a copy of its rules in `commands/tests.rs`).

- **Saving.** `buildRecipe` (`App.svelte:4624`) returns the Edit shape when `settings.task ===
  'edit'`. `canSave` (`EnhancePanel.svelte:495`) becomes: a task is chosen, and in Edit the
  instruction is 1 to 4000 characters and an edit model is chosen. The name field, the default
  name, the limit of 100 and `Update “<name>”` are untouched.
- **Applying.** `applyRecipe` (`App.svelte:4757`) for an Edit recipe: the existing check that a
  photo is selected; `updateSettings({ task: 'edit', edit_model_id, edit_steps,
  edit_max_dimension, edit_seed, edit_speed (when stored), recipe_recent })`; then the
  instruction. When the field is on screen it is replaced with `insertPrompt` in a mode that
  takes the text literally (`promptExamples.ts:80`; a `[word]` the user typed is not a slot), so
  the WebView's undo holds the old text. When the task was not Edit, the field is not there yet
  and the value is set directly. A bundle id that `snapshot.edit.models` does not have is left
  out of the patch.
- **Matching.** `recipeMatches` (`lib/recipes.ts:149`) gets the instruction as a fourth
  argument. An Edit recipe matches when the task is Edit and the trimmed instruction, the
  model, Steps, the saved Edit size, the Seed and, when stored, Quality are equal. `✓`, `Active`
  and `Update “<name>”` follow from it as for every recipe.
- **Lines and search.** `recipePlanLine` (`lib/recipeList.ts:84`) returns the `Edit · …` line
  for an Edit recipe. `searchRecipes` (`:324`) matches its name, its whole instruction and its
  model's name. `recipeMissingBytes` and `recipeDetails` (`:526`, `:536`) read the bundle and,
  for `lightning`, the add-on from `snapshot.edit`.
- **Menu and library.** `menuRows` needs no change: an Edit recipe is not a video recipe, so it
  fits a photo and is disabled on a video (`fitsMediaKind`, `:60`). In the library it is in
  `photoRecipes` (`RecipesLibrary.svelte:61`). The detail pane branches on `task === 'edit'`
  for the subtitle, the instruction block and the absent `Output` line.
- **Pins and ⌘3 to ⌘9** work as for every recipe; the Presets menu shows the name.

**The batch.**

- **Scope.** `scopeChoice` (`App.svelte:1171`) loses `settings.task !== 'edit'`.
  `queueSelection` (`:1129`), `batchLabel` (`:1180`), `scopeHint` (`:1805`) and `singleHint`
  (`:1824`) lose their Edit cases. In Edit every photo of the list runs (`photoRuns` is about
  paint and does not apply). `canAppendToQueue` keeps its Edit case.
- **Start.** `start` (`:4363`) hands Edit the ids of `queueSelection`. `startEdit` (`:4420`)
  sends one `start_edit` with `media_ids` and unpins those photos' results. `startScope` and
  `prepareAndStart` are unchanged: the plan and its downloads are the same for one photo and
  for twelve.
- **Empty instruction.** `startBlockReason` (`:1873`) gets a case before the model one: in Edit
  with nothing typed, `Write what to change first.`
- **Time.** `editEstimate` (`:1613`) asks about `queueSelection`'s photos. The host sums them
  under the rule a photo batch has (`estimate_requests_seconds`): no number while any photo's
  size was not measured twice. Photos of another shape are another size
  (`edit_dimensions`, `queue_timing.rs:136`), so a mixed folder often has no time before the
  batch; the status bar's `Whole queue` fills in while it runs.
- **While it runs** nothing is special-cased: the jobs are ordinary jobs.

### Engine and host contract

| Item | Change |
| --- | --- |
| Engine, protocol | None. A batch is N `edit_job_request`s. |
| `start_edit` (`commands.rs:71`), `StartEditInput` (`src-tauri/src/editing.rs:145`) | New optional `media_ids: Vec<String>`; absent or empty means `[media_id]`. `start_edit_checked` checks the request once and every photo before it queues anything: the grant, `image`, probed, the file there, not already running or queued (the texts of `start_jobs_checked`, `commands.rs:1649-1692`). Then it queues one job per photo in list order, each with its own id and output name, in one database transaction. All or nothing. The queue must be empty, as today. |
| `estimate_edit` (`commands.rs:203`) | The same optional `media_ids`; the sum through `estimate_requests_seconds`, none when any is unknown. |
| `save_recipe_checked` (`commands.rs:1222`) | Accepts `task: "edit"`. For it: the instruction as `editing::validate` checks one (`editing.rs:878-883`), a model id of 1 to 64 characters, `edit_speed` absent, `full` or `lightning`, and Steps, size and Seed as `validate_settings` checks the settings of the same names. The output and stage checks are skipped. |
| `Recipe` (`src-tauri/src/types.rs:261`) | The six fields, optional, left out of the file when absent. |
| Presets menu | Nothing: it lists pins by name (`native_menu.rs:89`). |

### Later

| Part | How |
| --- | --- |
| Keep the model loaded across a batch | Engine work: one runtime process for the whole queue. Then the cost line needs the load time apart from the edit time. |
| Add photos to a running Edit batch | The host would allow an edit to join a queue of edits; the window removes the Edit case of `canAppendToQueue`. |
| A mark on a failed row | Today a failed photo's row shows no state, for photos too (`rowRun`). |
| Save a result's instruction as a recipe | From the Outputs list; the result already carries its prompt (`src-tauri/src/results.rs:102`). |
| An Edit step inside a workflow | Already listed in `previews-and-recipes.md`, "Later". |

---

## Part B: The portable version

Decided by the owner: a zip per Windows edition (CPU, DirectML, CUDA), a Linux zip and a macOS
zip with the app. A marker file beside the app (the `.exe`, the AppImage, `LocalSR.app`) makes
LocalSR keep settings, queue, models, engines, logs, caches and the WebView's data in a folder
beside the app, not in the user's app-data folder. A portable copy cannot be replaced by the
in-app update.

Two names are proposals of this spec, because every string below needs them. Check them
against the host task:

| | Proposed name |
| --- | --- |
| Marker file | `LocalSR-portable.txt`, a text file whose own content says what it does |
| Data folder | `LocalSR-Data` |

The window never writes either name itself: it shows the folder's real path and name, which
the host gives it.

### What exists and is reused

| Thing | Where |
| --- | --- |
| A copy that reports a new version and sends the user to the download page: the `.deb` | `managed_by_package_manager`, `src-tauri/src/updates.rs:256`, `:112-130`; `src/UpdateNotice.svelte:74-76`, `:104-111`; `src/UpdatePanel.svelte:161-164`; `open_download_page`, `commands.rs:4620` |
| A folder shown in Settings with one action at its right | `.directory-field` of `Model folder`, `src/SettingsSheet.svelte:716-746` |
| `Reveal`, the app's word for showing a file in the system's file manager | the status bar, `App.svelte:5903-5909` |
| Free space on a drive | `src-tauri/src/disk_room.rs` |
| The macOS About panel with a line of credits | `native_menu.rs:339-347`. Windows and Linux have no About window. |
| One running copy at a time | `tauri_plugin_single_instance`, `src-tauri/src/lib.rs:142` |

`portable` is already the name of an update kind: the unpacked Linux host that replaces its own
executable (`docs/updates.md:71`, `:221`; `scripts/release_targets.py:22`; no published edition
uses it). The new mode is a state found at start, not an update kind. In code it should not be
called `kind == "portable"`; this spec calls it "a portable copy" and the flag `portable`.

### Decisions

| Point | Decision | Reason |
| --- | --- | --- |
| How the app shows it | One block, `Data folder`, first under Settings › Storage, with the path, `Reveal` and the free space on that drive. One phrase on the `Installed build` line of the update window. One sentence in the macOS About panel. Nothing in the main window. | A portable copy works like any other, so the window stays the same. The folder is the one thing a user of a portable copy needs to find, and Storage is where the other folder is. |
| No About window for Windows and Linux | Not added. | There is none today. The update window, which every system has under `Check for Updates…`, carries the build line. |
| Updates | The copy checks the feed as an installed one does and reports a new version. The notice's button is `Download` and opens the download page at the portable section. Nothing is downloaded or installed by the app. | The pattern the `.deb` has. The app cannot replace files it runs from on a stick, and a half-replaced portable folder has no installer to repair it. |
| How the user updates | Unpack the new zip, then move `LocalSR-Data` from the old folder into the new one. | Unpacking over the old folder leaves files of the old version behind. One folder to move is one sentence, and the old app stays usable until the move. |
| Update check at start | The same switch and default as an installed copy (Settings › Privacy & updates). | One rule. The first-run screen asks about it in a portable copy too. |
| The folder cannot be written | LocalSR does not start. A system message says why and where, with `Show Folder` and `Quit`. It never falls back to the user's app-data folder and never runs "for this session only". | See "When the folder cannot be written". |
| Moving between portable and installed | No import in either direction, no offer at first start. The user guide names the two folders. | See "Portable and installed". |
| The download page | A section `Portable version` after `Offline editions`, with one entry per zip and one line in each system's card that points to it. | The page's order is: one file per system first, special editions after. Most people should take the installer. |
| What the app and the site promise | That LocalSR keeps its own files in the folder. Never "leaves no trace". | Windows, macOS and graphics drivers keep caches of their own, and on a Mac the WebView's data cannot be moved (see "Needed from the host"). |

### Layout

Settings › Storage in a portable copy. The block is new and first; `Model folder` and the rows
below are today's:

```
 Storage
 Data folder
 This is a portable copy. LocalSR keeps its settings, recipes,
 queue, models, engines, logs and caches in this folder beside
 the app. Results are saved where you choose.
 ┌──────────────────────────────────────────────────────────┐
 │ E:\LocalSR\LocalSR-Data                           Reveal │
 └──────────────────────────────────────────────────────────┘
 41 GB free on this drive

 Model folder
 Where downloaded models are stored. Changing it moves installed
 models there. A folder outside the data folder does not travel
 with this copy.
 ┌──────────────────────────────────────────────────────────┐
 │ E:\LocalSR\LocalSR-Data\models                   Choose… │
 └──────────────────────────────────────────────────────────┘
```

The whole field is the button, as `Model folder` is (`.directory-hit`). The path is cut in the
middle when it is long, with the whole path as `title` (`FileName`, as the FFmpeg field).

The update notice, the strip under the title bar:

```
 ┌──┐ LocalSR 0.7.1-beta is available
 │↓ │ A portable copy is updated by hand: download the new zip and move LocalSR-Data into it.
 └──┘                       [ Download ] [ Skip this version ] [ What's new ] [ × ]
```

The update window (`Check for Updates…`), a new version found:

```
 Software update
 This is a portable copy, so LocalSR does not replace it by itself.
 To update: download the new zip, unpack it, quit LocalSR, and move
 the folder LocalSR-Data from this folder into the new one. Your
 settings, recipes, queue, models and engines are in LocalSR-Data.
 LocalSR backs up your profile on the first launch of the new version.

 Release channel  [ Beta ▾ ]
 Installed build: windows-x86_64-cpu-native · portable copy
 …
 0.7.1-beta
 (notes)
                                   [ Open download page ] [ Close ]
```

The system message when the folder cannot be written (a native message box, before any window):

```
 ┌───────────────────────────────────────────────────────────┐
 │ LocalSR cannot write to its folder                        │
 │                                                           │
 │ This is a portable copy. It keeps its settings, queue and │
 │ models in the folder LocalSR-Data beside the app, and     │
 │ that place cannot be written to:                          │
 │                                                           │
 │ E:\LocalSR\LocalSR-Data                                   │
 │                                                           │
 │ Copy the LocalSR folder to a drive you can write to, or   │
 │ switch off the write protection, and start LocalSR again. │
 │ Nothing was changed.                                      │
 │                                                           │
 │                              [ Show Folder ]  [ Quit ]    │
 └───────────────────────────────────────────────────────────┘
```

### Copy

`{folder}` is the data folder's name and `{path}` its whole path, both from the host.

| Where | String |
| --- | --- |
| Settings › Storage, block label | `Data folder` |
| Its description | `This is a portable copy. LocalSR keeps its settings, recipes, queue, models, engines, logs and caches in this folder beside the app. Results are saved where you choose.` |
| Its action | `Reveal`; `title` and accessible name `Show the data folder in Finder` · `… in Explorer` · `… in the file manager` |
| Under the field | `41 GB free on this drive` (`formatBytes`); absent when the host cannot read it |
| `Model folder` description, portable copy, added sentence | ` A folder outside the data folder does not travel with this copy.` |
| Settings › Privacy & updates, `Software update` description, portable copy | `Checks for a new version. A portable copy is updated by hand with the new zip from the download page.` |
| Update notice, title | `LocalSR 0.7.1-beta is available` (unchanged) |
| Update notice, line | `A portable copy is updated by hand: download the new zip and move {folder} into it.` |
| Update notice, buttons | `Download` · `Skip this version` · `What's new` · `×` (the `.deb`'s set) |
| Update window, first paragraph | `This is a portable copy, so LocalSR does not replace it by itself. To update: download the new zip, unpack it, quit LocalSR, and move the folder {folder} from this folder into the new one. Your settings, recipes, queue, models and engines are in {folder}. LocalSR backs up your profile on the first launch of the new version.` |
| Update window, build line | `Installed build: windows-x86_64-cpu-native · portable copy` |
| Update window, button when a version is found | `Open download page` (existing) |
| The host's `message` for a found version, and its refusal of `download_update` and `install_update` | `This is a portable copy of LocalSR. Download the new zip from the download page and move the folder {folder} into it.` |
| macOS About panel, first line of the credits | `Portable copy. Its data is in the folder {folder} beside the app.` |
| Message box, folder cannot be written, title | `LocalSR cannot write to its folder` |
| Its text | `This is a portable copy. It keeps its settings, queue and models in the folder {folder} beside the app, and that place cannot be written to:` blank line, `{path}`, blank line, `Copy the LocalSR folder to a drive you can write to, or switch off the write protection, and start LocalSR again. Nothing was changed.` |
| Its buttons | `Show Folder` · `Quit` (the default) |
| Message box, Windows, started from inside the zip, title | `Unpack the zip first` |
| Its text | `LocalSR was started from inside the zip file, so its other files are missing. Right-click the zip, choose Extract All…, and start LocalSR from the unpacked folder.` Button `Quit`. |
| Message box, macOS, started from a temporary place, title | `Move LocalSR once before you open it` |
| Its text | `macOS opens a newly downloaded app from a temporary, read-only place until the app has been moved in Finder. From there this portable copy cannot reach its data folder.` blank line, `Drag LocalSR out of its folder and back in, then open it again.` Button `Quit`. |
| In the running app, when another copy was started from another place (`showModal`) | title `Only one LocalSR can run at a time`; text `You started another copy from {other path}. This window belongs to the copy in {own path}, which has its own settings and models. Quit it to use the other one.` |

### Behaviour

- **The flag.** The snapshot gains `portable: { data_directory, folder_name, free_bytes } |
  null`, and the update status gains `portable: boolean`. Everything below reads these two.
  Absent or null is an installed copy, and then every screen is today's.
- **Settings › Storage.** The block renders only with `snapshot.portable`. `Reveal` calls a new
  command `reveal_data_folder` (no argument: the host opens its own folder). It is not locked
  while a job runs. The free space is read when the section is opened, as the cache size is
  (`SettingsSheet.svelte:102-105`).
- **`Model folder`** keeps `Choose…` and `Reset to default`. The default is the `models` folder
  inside the data folder. A chosen folder elsewhere is the user's call, and the added sentence
  says what it means.
- **Update notice and window.** `UpdateNotice.svelte` and `UpdatePanel.svelte` treat
  `status.portable` as they treat `managed_by_package_manager`, with the strings above. `Update`,
  `Download update · 58 MB`, `Install and restart` and `Restart to Update` never show. `Skip this
  version`, `What's new`, `×` and the channel select work as they do. `Download` and `Open
  download page` call `open_download_page`, which the host points at
  `https://localsr.com/download/#portable` for a portable copy.
- **Engines and models** download into the data folder as they do anywhere. That is not an app
  update and is not restricted.
- **First start.** A portable copy with an empty data folder is a first run: the setup screen
  and the welcome note, as on a new computer. Nothing mentions an installed LocalSR on the same
  computer.
- **Results** go to the `Save to` folder, by default the Desktop of the computer it runs on.

### When the folder cannot be written

A read-only stick, a stick with its switch on, a folder copied from a CD, a network share
without write rights, or a zip opened in place.

LocalSR checks at start, before the window, that it can create and remove a file in the data
folder. If it cannot, it shows the message box and ends when the box is closed.

What still works: `Show Folder` opens the folder in the file manager, `Quit` ends. Nothing
else. No window opens, no setting is read, nothing is written anywhere.

Why not a session without saving. Every part of the app writes: the queue is a database, the
WebView needs a writable profile on Windows, a model is checked and often compiled into a cache
before it runs, a job writes work files, and the engine writes its log. Running read-only means
moving all of these to a temporary place on the computer, which is the one thing a portable
copy promises not to do, and it would let someone download a 12 GB model into a folder that is
gone at quit. And a silent fall back to the user's app-data folder would mix a portable copy
with an installed one. One clear message costs the user a copy to another drive. See open
question 2.

The other two cases cannot be told from the marker, because in both the app cannot see it:

- **Windows, started from inside the zip.** Explorer unpacks the `.exe` alone into a temporary
  folder. The copy is not portable there and its own files are missing. LocalSR checks at start
  that its resources are beside the executable; if not, it shows `Unpack the zip first` and
  ends. This check is right for an installed copy too.
- **macOS, started where it was unpacked.** See "What may not work as drawn": Gatekeeper may
  run the app from a random read-only path where neither the marker nor the folder is. The
  message is for that case. It needs the app to know it is the portable edition without the
  marker (open question 3).

If the drive goes away while LocalSR runs (a stick is pulled), nothing new is shown: saving a
setting, a download and a job each fail with the message they have, and the existing `Model
folder not found: …` note appears (`EnhancePanel.svelte:1055-1072`).

### Portable and installed

No import, and no offer when a portable copy first starts on a computer that has an installed
LocalSR.

- The big part is the models: 2 MB to 28 GB each. Copying them needs progress, cancel, a room
  check and a rule for files that are already there. That is a second "move models" feature
  (`Model folder › Choose…` is the first) for something done once.
- The small part does not transfer cleanly. Settings hold folders of one computer (`Save to`,
  an own model's files, an external FFmpeg), the queue names files by their path, and the file
  permissions LocalSR remembers are per path. An import would have to drop or rewrite each.
- Two copies with merged recipes and pins need a rule for which wins. Nobody has asked for it.

What the user guide says in its place (site, `guide/`, a short section `Portable version`):

> A portable copy starts empty. To take your models along, copy the contents of the installed
> copy's model folder (Settings › Storage › Model folder shows where it is) into
> `LocalSR-Data/models` before you start the portable copy. LocalSR finds them and checks each
> one before it uses it. Settings, recipes and the queue are not carried over.
>
> To go back to an installed LocalSR, install it and copy the models the other way. Deleting
> the file `LocalSR-portable.txt` turns a portable copy into an ordinary one: it then keeps its
> data in your user account and no longer reads `LocalSR-Data`.

The first paragraph holds only if a model copied by hand is listed as installed. The host task
confirms that before the guide says so.

### The download page

`localsr.com/localsr/download/index.html`. Three changes; the cards and the parts list come
from `localsr/tools/sync_release.py`, so the entries are generated, not typed.

**1. One line in each system's card** (`<ul class="platform-more">`, last item; the macOS card
gets the list for this one item):

```
Portable version (.zip) · runs from its own folder, also from a USB stick
```

linking to `#portable`.

**2. A new section `#portable`** after `#parts` (Offline editions), with the classes that
section uses (`k-sec`, `k-sec-head`, `dl-parts`, `parts-list`, `k-facts`). No new CSS.

| Element | Text |
| --- | --- |
| Label | `Portable version` |
| Heading | `A zip that runs from its own folder.` |
| Lead | `Unpack it anywhere, also on a USB stick or an external drive. LocalSR then keeps its settings, queue, models and engines in a folder beside the app. It does not update itself: for a new version you download the new zip.` |

The entries, in this order. The file names follow the existing ones
(`ci/tauri-targets.json`, `suffix`), with `-portable.zip` in place of the extension:

| Name (the `h3`) | File | One line |
| --- | --- | --- |
| `Windows · portable` | `LocalSR-v0.7.0-beta-Windows-CPU-x86_64-portable.zip` | `Starts on the processor and downloads the engine for your graphics card into its own folder, like the installer.` |
| `Windows · portable, DirectML edition` | `LocalSR-v0.7.0-beta-Windows-DirectML-x86_64-portable.zip` | `For AMD, Intel and older NVIDIA graphics. The engine is inside, so nothing is downloaded later.` |
| `Windows · portable, NVIDIA CUDA edition` | `LocalSR-v0.7.0-beta-Windows-CUDA-x86_64-portable.zip` | `For NVIDIA RTX 20 series and newer. The engine is inside, so nothing is downloaded later.` If it comes in parts (open question 4): the sentence the parts need. |
| `Linux · portable` | `LocalSR-v0.7.0-beta-Linux-CPU-x86_64-portable.zip` | `The AppImage in a folder of its own. Starts on the processor and downloads the NVIDIA CUDA or AMD ROCm engine into that folder.` |
| `macOS · portable` | `LocalSR-v0.7.0-beta-macOS-arm64-portable.zip` | `LocalSR.app in a folder of its own, for Apple Silicon and macOS 14 or later. Signed and notarized like the DMG.` |

Under the entries, four facts (`<ul class="k-facts">`):

| Heading | Text |
| --- | --- |
| `Start it` | `Unpack the zip and start LocalSR from the unpacked folder. Keep its files together: the small file LocalSR-portable.txt is what makes the copy portable.` Then per system, the sentences the page has: Windows `The app is not code-signed. When SmartScreen warns, choose More info, then Run anyway.`; Linux `Make the AppImage executable if your unpacker did not: chmod +x LocalSR-*.AppImage`; macOS, only if open question 3 confirms it, `Drag LocalSR out of its folder and back in once before you open it.` |
| `Update it` | `LocalSR tells you when a new version is out and opens this page. Unpack the new zip, quit LocalSR, and move the folder LocalSR-Data from the old folder into the new one.` |
| `On a stick` | `Use a stick formatted as exFAT or NTFS. FAT32 cannot hold a file over 4 GB, and the models for Edit are larger. Models load as fast as the stick reads.` |
| `What stays on the computer` | `Your results, where you save them. LocalSR's own files stay in its folder. The system and the graphics driver can keep small caches of their own.` |

**3. The section `#updates`** ("LocalSR updates itself."). The fact `Two exceptions on Linux`
becomes `Copies that do not update themselves`: `The portable version and the .deb report a
new version and open this page. Take the new zip, or install the new package with apt. An
AppImage in a folder you cannot write to, such as /opt, has to be replaced by hand.` The
section `#verify` gains the zip in its Windows line: `Get-FileHash .\LocalSR-*.zip -Algorithm
SHA256`.

The site holds what is not released yet (`data-state="held"` with `hidden`, as `#in-070`). The
section and the three card lines ship held and are opened with the 0.7.0 release.

### Needed from the host

Not part of the window's tasks. Each of these decides whether a string above is true.

1. **Never the app-data folder.** A copy that found its marker and cannot write beside itself
   ends with the message. It does not fall back.
2. **The update feed.** A portable copy reads the `native` entry of its backend, as the `.deb`
   does (`UpdateConfig::feed_config`, `updates.rs:77`), and refuses `download_update` and
   `install_update` with the message above.
3. **A backup on the first launch of a new version** in an existing data folder, as a Store
   copy has it. If it is not built, the last sentence of the update window's paragraph goes.
4. **The engine after an update.** A downloaded graphics engine in `LocalSR-Data` belongs to
   the old version. After the folder is moved, the new copy must offer the matching engine as
   it does after an in-app update, not start on the processor without a word.
5. **Paths that travel.** Paths inside the data folder are stored relative to it: a stick is
   `E:` on one computer and `F:` on the next. A `Save to` folder that does not exist on this
   computer falls back to the Desktop for the session.
6. **The WebView's data.** On Windows and Linux its folder can be set. On macOS, by Tauri's
   documentation, it cannot (`dataDirectory` is unsupported there). What the window keeps there
   is small (the dismissed update version in `localStorage`). If it stays in the user's
   Library, the Mac texts must not list "the WebView's data", and they do not.
7. **WebView2 on Windows.** The installer fetches it when it is missing; a zip cannot. Either
   the zip carries the fixed runtime or the app says what is missing. The page's `Start it`
   fact needs one sentence then.
8. **One copy at a time.** The single-instance check hands a second start to the first copy.
   When the second executable is in another place, the first copy shows `Only one LocalSR can
   run at a time`.
9. **FAT32.** A download of a file over 4 GB to a FAT32 drive should be refused before it
   starts: `This drive is formatted as FAT32 and cannot hold a file over 4 GB. Format it as
   exFAT, or choose a model folder on another drive under Settings › Storage.`
10. **The zip has one top folder**, so unpacking does not scatter files, and on Linux and macOS
    it keeps the executable bits.

---

## What may not work as drawn

Part A:

- **Model load per photo.** Each edit starts the runtime and loads the model again. On a slow
  disk that is a large part of every edit. The measured time includes it, so the cost line is
  right, but a batch is slower per photo than it could be.
- **No time before a mixed batch.** The estimate needs two finished edits per output size. A
  folder with portrait and landscape photos has two sizes, a folder of crops has many.
- **A failed row has no mark.** After a batch, the photos that failed are the ones without a
  new result. `Last error` shows only the last failure.
- **`Edit the other 7` lives in the session only.** It is offered after the batch ended
  (stopped, or with failed photos), as long as the instruction, model, Quality, steps, edit
  size, seed and the media list are the batch's. A restart, another start (`Only this one`,
  `Edit all 12`, an upscale) or a changed list ends it; `Edit all 12` then edits every photo
  again, as `Upscale all` does. A photo counts as done when an edit job of the batch finished
  for it, whatever happened to its file since.
- **⌘R after `Add folder…`.** Adding a folder sets the scope to all (`addFolder`,
  `App.svelte:3380-3384`). ⌘R in Edit then starts every photo. The buttons say so; the menu
  item does not.
- **An older LocalSR** that opens a settings file with Edit recipes lists them among the photo
  recipes (0.6.3: `Colourise prints`, `edit · 4× · FP32`). Choosing one there switches to
  Edit with that version's own instruction and edit settings, and leaves the upscale setup at
  a new install's values (no model chosen); its host accepts the save. Deleting it works; any
  save of its settings file drops the six fields. Going back a version is not supported; the
  update's own backup is the way back.
- **A recipe's size** can be larger than this computer runs. The panel then shows and sends the
  smaller size, as it does for a saved setting, and the recipe still counts as `Active`.
- **The 48 characters** of the second line are a guess for 260 px. The row cuts with an
  ellipsis by CSS as well, so a wide letter mix cannot break the menu.

Part B:

- **macOS and the marker beside the app. Not tested, read from Apple's Gatekeeper behaviour.**
  A downloaded app that has not been moved in Finder is started from a random read-only path
  (app translocation). Moving the folder around it does not count. From there the app sees
  neither the marker nor the data folder, and would start as an ordinary copy and write to the
  user's Library. If this holds for the notarized zip, every Mac user meets it on the first
  start. Open question 3.
- **Linux, started from the archive manager.** The AppImage alone is a complete app, so it
  starts as an ordinary copy from a cache folder. Nothing can detect this without a flag inside
  the AppImage.
- **A message box before the window** has the system's look and its own button order. The
  texts fit a 60-character box; the path line can be long and wraps.
- **`Reveal`** is the app's word; the task's brief suggested `Show in Finder` and `Show in
  Explorer`. The `title` carries those words.
- **The free-space line** is read when the section opens and does not count down during a
  download.
- **The update paragraph** is five sentences. It is the only place that tells the whole
  procedure inside the app, and it is read once per version.

---

## Implementation checklist

### Part A

Files and components:

| File | Change |
| --- | --- |
| `src/lib/types.ts` | `Recipe` (`:282`) gains the six fields; `StartEditInput` gains `media_ids?: string[]`. |
| `src/lib/recipes.ts` | `recipeSettingsPatch` (`:14`) and `recipeMatches` (`:149`) get their Edit branch; new `editRecipeLine(recipe)`. |
| `src/lib/recipeList.ts` | `recipePlanLine` (`:84`), `searchRecipes` (`:324`), `recipeMissingBytes` (`:526`), `recipeDetails` (`:536`) for an Edit recipe; the last two take `snapshot.edit`. |
| `src/lib/promptExamples.ts` | `insertPrompt(textarea, text, { slots: false })`. |
| `src/lib/api.ts`, `src/lib/startEstimate.ts` | `estimateEdit(input)` passes the ids (`:74-75`). |
| `src/RecipesMenu.svelte` | The disabled `title` in Edit (new prop `saveHint`). Rows need no change. |
| `src/RecipesLibrary.svelte` | The detail pane's Edit branch (`:485`, `:489-523`): subtitle, the instruction block, no `Output` line. |
| `src/EnhancePanel.svelte` | `canSave` (`:495`); the cost line's count (`:1291-1294`, new prop `costCount`). |
| `src/AdvancedSettings.svelte` | The Seed tip's sentence. |
| `src/App.svelte` | `buildRecipe`, `applyRecipe`, `activeRecipeIds` with the instruction (`:4624`, `:4757`, `:4751`); `scopeChoice`, `queueSelection`, `batchLabel`, `scopeHint`, `singleHint`, `startBlockReason`, `allTitle`; `start`, `startEdit`, `makeEditInput`; `editEstimate`. |
| `src/styles.css` | One rule: `.recipe-prompt` (the instruction block: `--text`, 8 lines, `overflow: auto`). |
| `src-tauri/src/types.rs`, `editing.rs`, `commands.rs` | The contract table above. |
| `e2e/fake-host.ts`, `e2e/fixtures.ts` | `start_edit` queues one fake job per id and can run them (`rows`, as `row-run.e2e.ts:9-18`); `estimate_edit` multiplies by the ids; `save_recipe` accepts `edit`; scenarios `editBatch` (`qwenMac16` with everything installed, 12 photos, `estimateEditSeconds: 140`) and `editRecipes` (two Edit recipes and one Enhance recipe). |
| Docs | `CHANGELOG.md` under 0.7.0; `KNOWN_LIMITATIONS.md:157` (`one image at a time`); `docs/image-editing.md`; `previews-and-recipes.md`, section 5, points here. |

Tasks, each under an hour for a worker except A0:

| # | Task | Done when |
| --- | --- | --- |
| A0 | **Host.** `media_ids` on `start_edit` and `estimate_edit`; Edit recipes in `save_recipe`. | The `cargo test` cases pass. |
| A1 | Recipe rules, no markup: types, `recipes.ts`, `recipeList.ts`, `insertPrompt`. | vitest "Edit recipes, rules" passes. |
| A2 | Save, apply, match, the menu's hint, the library's detail. | vitest "Edit recipes" and the first two e2e cases pass. |
| A3 | The batch: scope, start, the empty-instruction reason, the estimate, the cost line's count, the Seed tip. | vitest "Edit batch" passes; the rewritten `App.test.ts:3901` case passes. |
| A4 | Fake host, `edit-batch.e2e.ts`, the new shots, docs. | e2e green on Chromium and WebKit; no old baseline differs. |

Tests:

| Where | Case | Expected |
| --- | --- | --- |
| `cargo test`, `commands/tests.rs` | `start_edit` with three ids | three queued jobs in list order, three different output names ending `_localsr_edit_<8>.png`, the same seed and prompt in each request |
| | one of three ids is a video, is not probed, or is already queued | an error; no job queued |
| | `media_ids` absent | one job for `media_id`, as today |
| | a running queue | refused, as today |
| | the second of three edits fails | the third is dispatched |
| | `cancel_jobs` during the second | the first stays `completed` with its file; the third is `cancelled` |
| | `estimate_edit` with three ids, two sizes, one measured twice | none; with both measured: the sum |
| | `save_recipe` with `task: "edit"` | stored and read back with the six fields; an empty or 4001-character instruction, `edit_speed: "turbo"`, a seed out of range: each refused |
| | a settings file with an Edit recipe | loads; `recipe_pins` may name it; the Presets menu lists it |
| vitest `lib/recipes.test.ts`, `lib/recipeList.test.ts` ("Edit recipes, rules") | `recipeSettingsPatch` | task `edit` and the five settings; `edit_speed` only when stored; never `edit_text_encoder`, `edit_vae`, `edit_vram_limit_mb`, `edit_allow_any_size`, `output_directory`, `device_id` |
| | `recipeMatches` | true after applying; false after one more word, another seed, another model, the other Quality; an Enhance recipe is unaffected by the fourth argument |
| | `recipePlanLine` | `Edit · Add natural colour to this black-and-white photo…` (the first 48 characters of the instruction, then `…`); a short instruction uncut; line breaks become spaces |
| | `searchRecipes('date stamp qwen')` | the Edit recipe whose instruction and model hold the words |
| | `recipeMissingBytes` | the bundle's bytes; with `lightning` and the add-on missing, both |
| | `menuRows`, photo open and video open | the Edit recipe enabled and disabled |
| | `insertPrompt` with `slots: false` | `[the person]` stays in the text, nothing is selected |
| `App.test.ts`, new block "Edit recipes" | Edit, instruction typed, save | `saveRecipe` with `task: 'edit'` and the six fields; the menu row shows `✓` |
| | Edit, nothing typed | the save entry is disabled with its `title` |
| | apply from Upscale & restore | the task is Edit, the field holds the instruction, the settings are saved once |
| | apply over typed text, then undo in the field | the typed text is back |
| | apply, then change the seed | `Update “Colourise prints”`; a click saves the new seed under the same id |
| | apply with a bundle the catalog lacks | the model is unchanged, the instruction is set |
| `RecipesLibrary.test.ts` | an Edit recipe selected | `Edit recipe`, the whole instruction, `1 Edit Qwen Image Edit 2511 · Compact`, `Quality Quick`, `This run 512 px · 4 steps · Seed 42`, no `Output` |
| | rail | no new entry; `Photo` counts it |
| `App.test.ts`, block "Edit batch" (rewrites `:3901-3911`) | two photos, Edit, instruction typed | buttons `Only this one` and `Edit all 2`; the second is primary and last |
| | `Edit all 2` | one `start_edit` with `media_ids` of both; `batch_mode` saved true |
| | `Only this one` | `media_ids` of the open photo |
| | instruction empty | both disabled, `title` `Write what to change first.` |
| | Lightning file missing | `Download 850 MB, then edit all 2` |
| | a video and two photos | `Edit all 2` |
| | time known, batch scope | the foot reads `about 4:40 for 2 edits`; after `Only this one`, `about 2:20` |
| | a queue of edits running | no start buttons; `Cancel queue`; no enabled `Add … to queue` |
| `AdvancedHelpTips.test.ts` | the Seed tip | ends with the new sentence |
| e2e, `recipes-library.e2e.ts` | `editRecipes` | the library fits 1024 × 700 with a 4000-character instruction: the block scrolls, the actions stay in view |
| | the menu at 260 px | the Edit row's second line is one line, cut, and no wider than the row |
| e2e, new `edit-batch.e2e.ts` | `editBatch` | the two buttons fit the bar at 1024 × 700, at 880 × 640 and at `interface_scale: 125` (the loop of `layout.e2e.ts:225-260`) |
| | the panel | every row's top is where it is with one photo (± 0.5 px) |
| | `Edit all 12`, the fake host running | row 1 `Done · …`, row 2 `Running · 38%` with its line, the rest `Queued`; the bar reads `Editing · 38% · 10 queued` |
| | `Cancel queue` | the bar reads `Cancelled`; no row has a state; the Outputs tab lists one result |
| | keyboard | Tab reaches `Only this one`, then `Edit all 12`; both show a focus ring |
| `e2e/layout.e2e.ts`, `edit-quality.e2e.ts`, `edit-expert.e2e.ts`, `downloads.e2e.ts` | unchanged | pass (one photo: no second button) |

`@visual` baselines (four projects: `chromium-1024`, `chromium-1440`, `webkit-1024`,
`webkit-1440`):

- No existing baseline changes. Every Edit shot has one photo (`download-waiting`,
  `edit-expert-windows`, `edit-quality-mac`, `edit-quality-advanced`), so it has one button and
  no count. `recipes-library` and `recipes-workflow-card` hold no Edit recipe and the rail is
  the same. A differing old baseline is a bug in `scopeChoice` or in the detail pane's branch.
- New in `screens.e2e.ts`: `edit-batch-ready` (`editBatch`, the foot with the count, the two
  buttons), `edit-batch-running` (the rows and the bar), `recipes-library-edit` (the Edit
  recipe selected), `recipes-menu-edit` (the menu open in Edit). Sixteen files.

### Part B

Prerequisite, not UI: the host task for portable mode and "Needed from the host" (task B0).

Files and components:

| File | Change |
| --- | --- |
| `src/lib/types.ts`, `src/lib/api.ts` | `AppSnapshot.portable?`; `UpdateStatus.portable?: boolean` (`api.ts:540`); `revealDataFolder()`. |
| `src/SettingsSheet.svelte` | The `Data folder` block before `Model folder` (`:711`); the added sentence (`:713-715`); the `Software update` description (`:933-935`). New props `portable`, `revealDataFolder`. |
| `src/UpdateNotice.svelte` | `status.portable` beside `managed_by_package_manager` (`:74-76`, `:104-111`). |
| `src/UpdatePanel.svelte` | The paragraph (`:91-95`), the build line (`:105`), the button (`:161-164`). |
| `src/App.svelte` | Pass the two props; the `Only one LocalSR…` modal on a `second-copy` event. |
| `src/lib/platform.ts` | `fileManagerName(platform)`: `Finder`, `Explorer`, `the file manager`. |
| `src-tauri/src` (B0) | `paths.rs` (`discover`, `:23`), `lib.rs` (the start check before the window, the single-instance handler), `updates.rs` (`UpdateStatus`, `:252`; `require_self_update`, `:118`; `attach_status_metadata`, `:510`), `commands.rs` (`open_download_page`, `:4620`; `reveal_data_folder`), `types.rs` (`AppSnapshot`, `:1425`), `native_menu.rs` (`:339`). The message texts live in one module with their tests. |
| `e2e/fake-host.ts`, `e2e/fixtures.ts` | Scenario field `portable?: { dataDirectory, folderName, freeBytes }`; `update_status` returns `portable`; `reveal_data_folder`. Scenario `portableStick`: Windows, `E:\LocalSR\LocalSR-Data`, 41 GB free, `update: '0.7.1-beta'`. |
| `scripts/release_targets.py` (`download_table`, `:239`), `ci/tauri-targets.json`, `ci/tauri-release-artifacts.json` | The five zips and a table `Portable version` in the release text. |
| Docs | `CHANGELOG.md`; `docs/updates.md` (a section for the portable copy, and a note that the update kind `portable` is something else); `docs/platforms.md`; `KNOWN_LIMITATIONS.md`; `README.md`. |
| Site: `localsr.com/localsr/download/index.html`, `tools/sync_release.py` (`render_portable`, markers `<!-- portable:start -->`; the card line in `render_rows`), `release.json` (entries with `"portable": true`), `tools/validate_site.py`, `guide/` (`Portable version`, and `#updates`), `SHA256SUMS` (generated) | "The download page" above. |

Tasks:

| # | Task | Done when |
| --- | --- | --- |
| B0 | **Host.** Portable mode, the start check and its three messages, the status and snapshot fields, `reveal_data_folder`, the items of "Needed from the host". | The `cargo test` cases pass. By hand on each system: a read-only folder shows the message and writes nothing under the user's account. |
| B1 | Update notice and update window. | `UpdateNotice.test.ts` and `UpdatePanel.test.ts` cases pass. |
| B2 | Settings: the block, the two texts, the modal. | `SettingsSheet.test.ts` cases and `portable.e2e.ts` pass. |
| B3 | Fake host, the shots, docs in the app repository. | The three new shots exist in all four projects; no old baseline differs. |
| B4 | **Site**, in its own repository, held until the release. | `validate_site.py` and `sync_release.py --check` pass; the section is `hidden` on the live page until 0.7.0 is out. |

Tests:

| Where | Case | Expected |
| --- | --- | --- |
| `cargo test` (B0) | marker beside the executable | the data folder is its sibling; for `LocalSR.app` the sibling of the bundle; for an AppImage the sibling of `$APPIMAGE`, not of its mount |
| | no marker | `AppPaths::discover` as today |
| | marker, folder read-only | the start check returns the cannot-write message with the path; no path under the user's data or cache folder is created |
| | resources missing beside the executable | the `Unpack the zip first` message |
| | a path holding `/AppTranslocation/` in the portable edition | the `Move LocalSR once…` message |
| | each message | the exact strings of the Copy table, with `{folder}` and `{path}` filled in |
| | `update_status` in a portable copy | `portable: true`; a newer feed entry gives stage `available`, size 0 and the message |
| | `download_update`, `install_update` in a portable copy | refused with the message |
| | `open_download_page` | the `#portable` address for a portable copy, the plain one otherwise |
| | the snapshot | `portable` holds the folder, its name and the free bytes; null for an installed copy |
| | a second start from another path | the running copy gets the event with both paths; from the same path, as today |
| `UpdateNotice.test.ts` | `available`, `portable: true` | the line of the Copy table with the folder's name; `Download` calls `openDownloadPage`; no `Update` button; `Skip this version` works |
| `UpdatePanel.test.ts` | `available`, `portable: true` | the paragraph; `Open download page`; no `Download update`; the build line ends ` · portable copy`; the channel select is there |
| | `idle`, `portable: true` | `Check for updates`, the paragraph |
| `SettingsSheet.test.ts` | Storage with `portable` | `Data folder` first, the path, `41 GB free on this drive`; `Reveal` calls `revealDataFolder`, also while locked; the `Model folder` description ends with the added sentence |
| | Storage without `portable` | no `Data folder`; the existing cases pass unchanged |
| | Privacy & updates with `portable` | the `Software update` description of the Copy table |
| | the help-line case (`:506`) | passes with the new block |
| `App.test.ts` | a `second-copy` event | the modal with both paths |
| e2e, new `portable.e2e.ts` | `portableStick`, the notice | the line and the four buttons fit one strip at 1440 px; at 1024 px and 880 px nothing overlaps and the text wraps inside its column |
| | Settings › Storage | the field is as wide as `Model folder`'s (± 0.5 px); a 180-character path is cut, not wrapped; Tab reaches `Reveal` with a focus ring |
| | the update window | fits 880 × 640 without a horizontal scroll bar |
| | keyboard and contrast | `keyboard.e2e.ts` and the contrast checks of `themes.e2e.ts` pass with the block shown |

`@visual` baselines:

- No existing baseline changes: the block, the line and the paragraph render only with
  `portable`, which no existing scenario sets. `settings-appearance` shows another section.
- New: `settings-storage-portable`, `update-notice-portable`, `update-window-portable`. Twelve
  files.

The three message boxes are native and have no screenshot. Their texts are pinned by the
`cargo test` cases, and B0 looks at each once on its system.

---

## Open questions

The spec builds the first answer of each.

1. **Continue a stopped Edit batch.** Decided by the owner: in 0.7.0. After a stop or failed
   photos, the bar offers a third button, `Only this one` · `Edit all 12` · `Edit the other
   7` (the last one primary, `Edit all 12` then plain), which queues only the photos of the
   last batch that have no finished edit of it yet, in list order, with the same instruction,
   model, Quality, steps, size and seed. Its `title`: `Edits the 7 photos of the last batch
   that have no result yet, with this instruction and seed 42.` It is shown only after the
   batch has ended with some but not all photos done, and while the instruction, those
   settings and the media list are the batch's; any other start or a restart ends it. A
   second stop offers the rest again (`Edit the other 2`). The cost line keeps the time of the
   scope used last. Window: `editBatch`, `editBatchLeft`, `startEditRest` in `App.svelte`;
   tests: App.test "after a stop, edits the other 3 of 5…", `edit-batch.e2e.ts` "after a stop
   after 2 of 5…".
2. **A read-only folder: stop, or run without saving?** Built: LocalSR does not start and says
   why. The other way is a session that keeps everything in a temporary folder on the computer
   and loses it at quit, with downloads switched off. It serves a write-protected stick with
   models already on it, and it means every writing part (queue, WebView, caches, logs) is
   redirected and tested on three systems.
3. **The Mac zip and the marker beside the app.** If macOS starts the unpacked app from a
   random read-only path (see "What may not work as drawn"; someone has to try it with the
   notarized zip), the marker beside `LocalSR.app` is not visible on the first start, and the
   copy would silently write to the user's Library. Then the Mac zip needs its portable flag
   inside the signed app, and the page needs the sentence about moving the app once. This
   changes the decided mechanism on one system, so it is the owner's call.
4. **The CUDA zip is over GitHub's 2 GB per file.** The CUDA engine alone is 3.5 GB in two
   parts today. Built in the page text: the zip comes in parts, as the offline CUDA edition
   does. Which form: a small app zip plus the existing `engine.tar.gz.part-*` files, which the
   portable copy unpacks into its folder on the first start (the installer does this today), or
   a split archive that needs 7-Zip? The first reuses published files and tested code.
5. **The names** `LocalSR-portable.txt` and `LocalSR-Data`. Proposed here; they appear in the
   update texts, the message boxes, the page and the guide. Say if the host task chose others.
