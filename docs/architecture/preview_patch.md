# Preview patch

The preview patch shows what the ticked fixes and the upscale will do to a square of the open photo before a job starts. The square runs through the job's own step functions, so it shows what the job makes there. The design is in `docs/design/previews-and-recipes.md` (section 3), with additions in `docs/design/low-light.md` and `docs/design/remove-reflections.md`; where they differ from the code, this page follows the code.

## Who owns what

- The engine (`src/localsr/worker/patch_preview.py`, `PatchRunner` and `PatchCache`; `server.py` for scheduling) decodes the file, cuts the square plus padding, runs each step, and keeps results in memory.
- The host (`desktop/src-tauri/src/patch_preview.rs`, `patch_plan` in `commands.rs`) refuses a patch while a job runs or waits, resolves the plan the way Start does, decides whether a request runs by itself or waits, keeps one run per slot, records timings, and stores the pictures.
- The window (`desktop/src/PreviewPatch.svelte`, `desktop/src/lib/previewPatch.ts`, `desktop/src/PreviewPane.svelte`, `desktop/src/App.svelte`) draws the frame and the tab, turns settings and plan changes into requests, and never names models to the engine or sends paths of its own: it sends what Start sends (`StartBatchInput`).

## Slots, chips and variants

- There are two slots, `a` and `b`. Slot `a` is the plan as it stands. Slot `b` is the same plan with one model replaced (`PatchReplace`: `slot`, `fix`, `model_id`; `apply_replace`), started from the Model library's **Try on this photo**; **Use B** applies the model, **Done** drops it, and **X** flips the sides.
- The tab holds the chips: **Original**, then one chip per plan step named as in the plan line (`patchPlanEntries`, `patchChips`). The newest step with a picture shows, following the run, until the user presses a chip; the pick holds while the plan keeps that step and it has a picture (`shownStep`). Holding `M` shows the original.
- A chip state is `waiting`, `running`, `done`, `skipped` or `missing` (`PatchStep` in `types.rs`). A skipped chip is disabled and its `title` is the engine's reason. A missing chip is marked with a download arrow and the button offers the download.
- Faces is its own chip but never runs: the engine fuses it with the upscaler in a job, so the patch skips it with a note.

## Messages

- Feature `patch_preview` in `engine_info.features`. `patch_request` carries `patch_id`, `slot`, `image_path`, `frame_index` (-1 for a photo, 0 for a video), `region` (`x`, `y`, `width`, `height`), `padding`, `stages`, `output_scale`, and the job's `device`, `precision`, `tile_size`, `halo`, `neural_engine` and `safe_memory`, and `may_run_tiles` (the host sets it from the setting: false under Automatic unless the person clicked Update preview). The schema bounds are in `protocol/worker-protocol.schema.json` (`patchRequest`): a region up to 1024 on a side, padding up to 128, one to 16 stages.
- The engine answers `patch_started`, then per step `patch_stage` (`running`, then `done` with `png_base64`, `width`, `height`, `elapsed_seconds` and `cached`, or `skipped` with `note`), then `patch_completed`. `patch_failed` and `patch_cancelled` end a run otherwise. A step that needs Reflections' tiles the engine no longer holds, with `may_run_tiles` false, ends the run with `patch_completed` and `stale: true`: the host forgets the tiles it believed held and shows Update preview.
- A patch is taken by the worker's main loop like a job, so it never overlaps one; `cancel_request` with the `patch_id` stops it between tiles and steps. A `patch_request` still queued when a newer one for the same slot arrives is dropped and answered with `patch_cancelled` (`_drop_queued_patches`).
- `patch_release` (no data) tells the engine the patch was switched off (see Memory).
- The host sends 384 source pixels on a side at most (`MAX_REGION_SIDE`) and a padding of 32 (`PADDING`). The window asks for `PATCH_SIZE` 384, or the picture's shorter side when that is smaller, with positions snapped to 16 px.

## Where state lives

- Engine, in memory only (`PatchCache`): finished steps (the padded working picture and the PNG of each, 128 MB, oldest out first, `PATCH_CACHE_BYTES`); geometries (256); Colour planes (16); Low light's analyses of whole photos (2); Reflections' finished tiles (32); and the name of the Colour model left loaded. Nothing is written to disk and no output file is made.
- Host: `runtime.patches` (`PatchState` of each slot: `state`, `media_id`, `region`, `estimate_seconds`, `error`, `steps`) is in the snapshot. `PatchBook` and `SlotBook` hold what the snapshot does not: the running `patch_id`, a context string of what the pictures were made from, one signature per step, and the keys of the analysis and tiles the engine is believed to hold.
- Pictures: each `done` step is a PNG in the preview folder (`preview_cache::save_png_base64`, `PATCH_EXTENSION`), referenced by `PatchStep.url` and released through `cleanup_stale_previews` when replaced.
- Timings: the `patch_timings` table in the queue database (`record_patch_seconds`, `patch_seconds`): the last 20 seconds per model and device, read as the mean of the last three. They are kept apart from the job timings, because a patch is a cold load and a small crop and must not move job estimates. Only a step the engine ran counts; a cached step does not.
- Window: the patch's position per file for the session, the `picked` chip, the setting `preview_patch` (`auto`, `live`, `manual`, `off`; default `auto`) and `preview_patch_shown` (whether the button was turned on). Both are host-owned preferences saved by `set_preference` (`commands.rs`).

## What the engine caches and reuses

- A step is cached under the file's identity (path, device, inode, size and times), the frame, the region, the padding, and the prefix of steps so far. Each step's part is its kind, step id, fix, model id and file identity, parameters, mask path, device and precision, and for the primary the output scale (`_stage_key`). A request starts from its longest cached prefix and answers those steps at once with `cached: true`; a changed last step runs only itself; a changed order reuses nothing but the old prefix stays cached.
- A fix with a strength below 1 also keeps its whole result under a key without the strength. A new strength mixes that result again with `apply_strength`, as a job does, and the model does not run. The host sees the same thing in `step_base` and sends the request without waiting.
- Colour (DDColor) works on the whole picture reduced to 512 px on the long side, because a crop changes the model's guess. The colour planes are kept per file and model, so moving the square runs no model, and are applied to the padded crop (`_colour`, `_colour_planes`).
- Low light analyses the whole photo once at the job's analysis size and keeps the analysis per file, model, device and size. Moving the square, or a new strength, applies it and runs no model (`_lowlight`, `lowlight_strength`). The host leaves the strength out of the step base for this step.
- A step that takes a mask as the area it works on (Noise, Blur, JPEG, Colour, Low light, Dehalo, Natural sharpen, Film grain) runs unmasked on the padded square and the result is blended with the picture it started from by the host's mask cut to the same square (`_run_area`), as a job blends once after the step; with a strength below 1 the mix of the whole result is taken from it afterwards, which gives the job's pixels because both are linear. The mask's file name is part of the step's cache key, so new paint is a new picture.
- Dust & scratches runs only when the photo has paint: the host draws the mask for the photo and the engine cuts it to the padded square (`_run_masked`). Without paint the step is left out of the patch. New paint (`repair_rev`) is a new request.
- Dehalo and Natural sharpen run the job's handler on the padded square, whose padding (32 px times the scale) is longer than their reach at the default radii (`reach` in `core/dehalo.py` and `core/natural_sharpen.py`: 13 to 44 px for Dehalo at scales 1 to 8, 7 to 29 px for Natural sharpen), so the square equals the job's pixels; Natural sharpen measures its noise level on the square instead of the photo and may differ from the job by a level. A new strength is a remix of the kept whole result like a fix's (`tests/test_patch_preview.py`, sharpening).
- A photo bundle (Kandinsky ImageSR) is timed per mode: its square is one tile at x1 and x2 and four at x4 (`timing_key`).

## Reflections

Reflections works in the job's own tiles over the whole photo, because a 384 px square holds too little of a reflection to remove it. `_dereflect` lays the job's tile grid (`dereflect.tile_grid`) over the photo with the steps before it applied on the square, runs the tiles the padded square touches whole, blends them as the job does, and cuts the square out. Finished tiles are kept per file, model, tile and a hash of the tile's input pixels, so a square moved inside kept tiles runs nothing; the host tracks the same tiles (`tile_keys`, `dereflect::tiles_touching`). Steps before Reflections that change the tile's pixels make it run again.

Before the runtime runs, the engine calls `release_for_native_runtime` (`src/localsr/worker/image_job.py`), as a job does: it lets go of every model the engine holds and of the device memory PyTorch caches, because the native editing runtime takes most of the memory. The Colour model the patches keep is released with the rest (`cache.colour_model` is cleared), and later steps load their models again. The host times Reflections per tile it ran and shows no time on the button until a tile has been measured on the device.

## When it runs by itself and when it waits

The window sends a request when the patch is on and the ticks, their order, a model, Size, Content, Quality, the file or the position change. Settings changes are collected for 400 ms; a move is sent 250 ms after release; a Low light slider sends at most every 100 ms. A newer request replaces an older one and the older run is cancelled. The request is built like Start's (`buildStartInput`) and keyed by `patchRequestKey`.

The host decides in `request_checked` for a request without `force`:

1. Setting `off` refuses. `manual` waits (`stale`). `live` runs. `auto` adds up the measured seconds of the steps that would run, that is the steps after the prefix the slot already shows for this file and position; it runs when the sum is 5.0 s or less (`AUTO_SECONDS`), else the state is `stale` with `estimate_seconds`. A step never measured on the device counts 0.
2. A step that only mixes a kept result again (a new strength, a Low light analysis the engine holds) costs 0 or the last measured remix time. Under `auto` a step that is too slow does not hold back a strength change: the request is cut after the last free step and the rest waits (`rest_waits`).
3. Under `auto`, Reflections with a tile to run always waits, and a Kandinsky bundle never timed on the device waits for its first look.
4. **Update preview** sends `force: true` and runs.
5. The run covers the steps up to the first one whose model is missing or needs the user (`first_missing`); later steps are chips without a picture. A stage limit cuts it further.

While a job is dispatched (`job_dispatched` in `patch_preview.rs`, called from `worker.rs`), running patches are cancelled and both slots read `busy`; a request while a job runs or is queued is answered the same way and sends nothing. When the queue is empty the window asks again.

## What it cannot show

- Faces (skipped, `FACE_NOTE`), and a step that changes transparency, such as Remove background (`ALPHA_NOTE`). These chips are skipped with those notes, and the picture goes on from the step before.
- The photo's own transparency: the square is cut from the three colour channels, and the PNG has none.
- Output settings: the patch runs at 8 bits, writes no file, and ignores the output format, metadata and the 16-bit path.
- Video: only the first frame (`frame_index` 0, tone-mapped if HDR) of a frame-by-frame video task. De-flicker, added frames, slow motion and clean audio are removed from the plan, and a temporal video model gets no patch. Choosing another frame is not possible (`patch_plan`, `load_source`).
- Edit, SeedVR2, FlashVSR and any task other than Upscale & restore or Video frame by frame (`patch_plan` refuses them, and the window offers no button).
- A step whose model is missing, or that needs a licence tick or an own file the panel must give, is a chip without a picture.

## Memory

- Before each run the engine releases every model except those of the run's own steps and the resident Colour model (`release_models_except`).
- Colour stays loaded between patches only where the device has room: at least 10 GiB total and 2 GiB free (`COLOUR_RESIDENT_MIN_TOTAL`, `COLOUR_RESIDENT_MIN_FREE`). Otherwise it is released after the plan's colour planes are made.
- A job request, the idle release (600 s) and `patch_release` drop Low light's analyses and Reflections' tiles. `patch_release` also releases the Colour model; the host sends it when the setting becomes `off` or the patch is hidden (`switched_off`, called from `commands.rs`). The step cache stays until it is full.
- A new engine process knows no patch: `engine_started` ends runs that were under way.

## Tests

- `tests/test_patch_preview.py`: the PNG of the region, caches and prefixes, strength mixing without the model, region edges, the patch equals the same pixels of a job, masked and face skips, repair, Colour (planes, resident model, release), cancel and queued patches, video first frame, Low light (equals the job, analysis kept, out-of-memory fallback, release), Reflections (equals the job, tiles reused, no engine model loaded while the runtime runs). `tests/test_worker_protocol_contract.py` pins the message fields.
- `desktop/src-tauri/src/patch_preview/tests.rs`: refusal while a job runs or waits, the stages sent, video plans, stage limits, slot cancel, dispatch marks both slots busy, the PNG in the preview folder, the setting, the five-second rule, steps already shown, strength and Low light mixes, Kandinsky timing, mean of the last three timings, variant B, repair mask, Reflections waits and kept tiles. `desktop/src-tauri/src/preview_cache.rs` tests the `.png` confinement; `desktop/src-tauri/src/settings.rs` tests the setting's defaults.
- `desktop/src/lib/previewPatch.test.ts` (positions, region choice, chips, keys), the `Patch` suite in `desktop/src/PreviewPane.test.ts`, and `desktop/e2e/preview-patch.e2e.ts` (turning on, drag, keyboard, a job hiding the patch, waiting and Update preview, download, failure, Off, Try on this photo, video, Low light, Kandinsky).
