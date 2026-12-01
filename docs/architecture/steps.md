# Pipeline Step Registry

`src/localsr/core/steps.py` is the single source of truth for LocalSR's pipeline steps, fix kinds, ordering phases, limits, feature gates, and step parameters.

## Export and Sync

- Source of truth: `src/localsr/core/steps.py` (`PHASES`, `STEPS`, `LIMITS`).
- Export script: `scripts/export_desktop_steps.py` writes `desktop/src-tauri/resources/steps.json` (run with `--check` to verify sync).
- Python reads `localsr.core.steps` directly (`pipeline.py`, `request_validation.py`, `server.py`, `image_job.py`).
- Rust embeds `desktop/src-tauri/resources/steps.json` via `include_str!` in `desktop/src-tauri/src/steps.rs`.
- TypeScript imports `desktop/src-tauri/resources/steps.json` in `desktop/src/lib/steps.ts`.
- `tests/test_steps_registry.py` fails if the exported JSON drifts out of sync with `src/localsr/core/steps.py`.

## Step Fields

Each `StepDefinition` in `STEPS` declares:

- `id`: unique step identifier (e.g. `blur`, `jpeg`, `upscale`, `face_restore`, `deflicker`, `interpolate`).
- `media`: tuple of supported media kinds (`"image"`, `"video"`).
- `phase`: execution phase from `PHASES` (`audio`, `geometry`, `cleanup`, `restore`, `primary`, `face`, `temporal`, `grade`, `encode`).
- `order`: sort rank within the phase (and `fix_chip_order` for Fix chip display order).
- `needs_model`: whether the step requires a model/bundle checkpoint.
- `supports_mask`: whether stages for this step may carry a `mask_path` for linear compositing (`mask * stage_output + (1 - mask) * stage_input`).
- `requires_mask`: the step has nothing to do without a mask, so a stage of it must carry one (`The <id> stage needs a mask.`). The window never sends one: the host draws it from the photo's painted strokes (`repair_mask.rs`), names it on that photo's job and patch, and leaves the step out for a photo without paint; a `mask_path` the window sends on such a step is refused. Both planners leave the step out unless the open photo is listed in `masked_steps`. Only `repair` (Dust & scratches) sets it.
- `stage_kind` / `role` / `fix_kind`: protocol stage kind, pipeline role, and optional Fix chip id.
- `in_image_pipeline` / `in_recipe_stages`: whether the step appears in bounded image `stages[]` requests and saved `Recipe.stages`.
- `label` / `row_label` / `short_name` / `stage_label`: UI and worker status strings.
- `required_feature`: worker `engine_info.features` entry gating the step (`image_edit`, `video_interpolation`, `video_audio_denoise`, etc.).
- `dev_only`: the worker lists the step's `required_feature` and runs the step only when it was started with `LOCALSR_DEV_STEPS=1` (the desktop host passes its environment on). Only `grain` uses this gate; `remove_background` shipped with the Backgr. row, `deinterlace` with the Scan row, `stabilise` with the Stabilise row and `repair` with the Dust & scratches row.
- `model_task`: for a step stage that needs a model, the catalog `purposes` entry its models carry. A step with `needs_model=True` is a step stage only when it is not a fix and names one.
- `model_task` on a step with `needs_model=False` (`repair`, task `inpaint`): the step runs without a model and uses the catalog's model for the task when the host names it. Both planners (`job_plan.rs`, `plan.ts`) then give the plan row that model, with its download size while it is missing, but only when the engine lists the step's `required_feature` with `_model` appended (`image_repair_model`); without that feature or a catalog entry the row is the model-less row. The host puts `model_id` and the installed `model_path` on the stage of each painted photo's job when it queues it (a photo without paint has no stage, and a painted photo whose model is not installed is refused), and a queued job is sent with the path of the installed entry as it is at dispatch (`refresh_step_models`).
- A `repair` stage may also carry `model_id` `migan` and the model's `model_path` (engine feature `image_repair_model`). The engine checks the file against the catalog entry (purpose `inpaint`) and fills the painted marks wider than a hairline with it on ONNX Runtime, one window per group of nearby marks, reporting progress per window and stopping between windows on cancel (`core/repair.py`). Without a model the stage fills every mark with Telea, as before. `work_profile` leaves every stage's `mask_path` out of the timing key, so painted photos of the same plan share their measured times.
- `output_alpha`: the step's handler returns a matte that becomes the image's alpha; a photo job with such a step saves as PNG unless its format keeps alpha (PNG, TIFF, WebP).
- `native_bundle`: the step's models are bundles of the editing catalog (`src/localsr/core/edit_catalog.json`, entries of kind `step_model` whose `task` is the step's `model_task`) that the native editing runtime runs, not models the engine loads. The host lists them as `EditSetup.step_models`, a job's entry names one by `model_id`, the plan row carries it as `edit_model_id` (TypeScript `editModel`) so it downloads with the start like Quick's add-on, and the stage is sent with the bundle's folder as `model_path`, resolved at start and again at send time (`installed_step_bundle` in `commands.rs`). The engine lists the step's feature only when its own runtime can run it. Only `dereflect` sets it.
- `parameters`: `StepParameter` entries naming each parameter's type, default, choices, numeric bounds, `nullable`, and `required`.

## Step order

The registry orders steps by phase, in the order of `PHASES`, and then by `order` inside the phase. The host's Fix list sorts the same way (`fixRowOrder` in `desktop/src/lib/fixRows.ts`). Steps in the registry order:

| Phase | Steps (`order`) |
| --- | --- |
| `audio` | `audio_denoise` (10) |
| `geometry` | `deinterlace` (10), `stabilise` (20) |
| `cleanup` | `repair` (3), `dereflect` (4), `lowlight` (5), `remove_background` (6) |
| `restore` | `blur` (10), `jpeg` (20), `noise` (30), `colour` (40) |
| `primary` | `restore` (10), `upscale` (20), `video` (30), `edit` (40) |
| `face` | `face_restore` (10) |
| `temporal` | `deflicker` (10), `interpolate` (20) |
| `grade` | `text` (5), `grain` (10, `dev_only`) |
| `encode` | none |

`repair` is Dust & scratches, `dereflect` is Reflections, `lowlight` is Low light and `remove_background` is Remove background and `text` is Text (the `label` of each step). A step stage whose phase comes before `primary` runs before the fixes, and one whose phase comes after `face` runs after the primary and Faces (`image_pipeline_stages`).

The Fix list shows the steps that have a Fix row, in the same order (`fixRowOrder`, pinned in `desktop/src/lib/fixRows.test.ts`):

- A photo: Dust & scratches (`repair`), Reflections (`dereflect`), Low light (`lowlight`), Blur, JPEG artifacts, Noise, Colour.
- A video: Stabilise, Blur, Compression (`jpeg`), Noise, Colour, De-flicker.

Some of these rows appear only when the engine lists the step's `required_feature`. `remove_background`, `deinterlace` and `face_restore` have no Fix row. `DEFAULT_FIX_ORDER` lists the fix kinds by `order`: `blur`, `jpeg`, `noise`, `colour`. `fix_chip_order` is a second number on the same steps (`noise` 1, `blur` 2, `jpeg` 3, `colour` 4, `faces` 5), exported to `steps.json` for the Fix chips.

## Adding a New Step

1. Add a `StepDefinition` (and any `StepParameter` bounds/choices and `required_feature`) to `STEPS` in `src/localsr/core/steps.py`.
2. Run `.venv/bin/python scripts/export_desktop_steps.py` to regenerate `desktop/src-tauri/resources/steps.json`.
3. Implement the step's execution in the Python worker and add any new persisted UI/recipe fields or UI controls needed to configure it.
4. If the new step adds a `FixKind`, `StageKind`, `RecipeStage.kind`, or `PlanStage.kind` string literal in TypeScript, add that literal to the union types in `desktop/src/lib/types.ts` / `desktop/src/lib/plan.ts` (enforced by `desktop/src/lib/steps.test.ts`).

## Adding a Model-less or Masked Step

1. In `src/localsr/core/steps.py`, add the `StepDefinition` with `needs_model=False`, `in_image_pipeline=True`, `phase` placed where it runs (`geometry`, `cleanup`, `restore` before `primary`, or `grade` after `face`), and `supports_mask=True` if the step accepts a mask. Declare every parameter in `parameters` using `StepParameter(..., required=...)`; Python (`validate_step_params`), Rust (`StepRegistry::validate_stage_params`), and TypeScript (`validateStepParams`) all validate `params` from `steps.json` without per-step validators.
2. Re-export `desktop/src-tauri/resources/steps.json` with `.venv/bin/python scripts/export_desktop_steps.py`.
3. Register one implementation function in `IMAGE_STEP_HANDLERS` (`src/localsr/worker/image_job.py`) keyed by `step.id`. It receives `(runner, image, stage, index, data, progress, notes)` and returns an updated image dict (`stage.params` holds validated parameters).
4. Do not implement masking inside the step itself: `ImageJobRunner` reads any `stage.mask_path` as a single-channel 8- or 16-bit image, resizes it with bilinear resampling to the stage's output resolution, and composites `mask * stage_output + (1 - mask) * stage_input` once in `_apply_stage_mask`. Callers that want feathered edges supply an already-feathered mask.
5. In the Rust host, any stage carrying `params` or `mask_path` is gated behind `limits().stage_params_feature` (`stage_params_and_masks`) so older engines never receive them.
6. A job adds such a step by id through `step_stages` (`StepStageSelection {step, params?, mask_path?, model_id?}` in `UiSettings` and `StartBatchInput`, omitted when empty). The host plans it (`job_plan.rs` `active_step_stages`, `plan.ts` `activeStepStages`, same rules in the parity fixture), validates it on save and start (`commands.rs` `validate_step_stages`, `validate_step_stages_engine`, and every mask path must be a granted media file), and sends it as an ordinary `stages[]` entry: before the fixes when its phase comes before `primary`, after the primary and Faces when it comes after `face` (`image_pipeline_stages`). Each step runs at most once; `limits.max_step_stages` bounds the list. Settings load drops entries this version cannot run. Give a step that should stay hidden `dev_only=True` and a `required_feature`. Design: `docs/design/foundation-c.md`.

## Adding a Step with a Model or an Alpha Output

1. Give the `StepDefinition` `needs_model=True` and a `model_task` (a step stage cannot be a fix), and add its catalog models with that task in their `purposes`. Set `output_alpha=True` for a step whose result is a matte (photos only). Re-export `steps.json`.
2. A job names the model in `StepStageSelection.model_id`. The host requires it at start, resolves it as it resolves a fix's model (`installed_stage_model` in `commands.rs`: in the catalog, of the step's task, installed) and sends it as the stage's `model_id` and `model_path`; the worker checks the file against the catalog SHA-256 before reading it. The plan shows the model's row (download, needs a file, or missing) like a fix's, and settings load drops an entry whose model this catalog does not offer for the step.
3. Register the handler in `IMAGE_MODEL_STEP_HANDLERS` (`src/localsr/worker/image_job.py`). It receives `(runner, image, stage, index, data, progress, notes, model)`, where `model` is a `StepModel` (path, inspected info, the module the engine loaded, device, precision); the runner loads the model as a fix's is and releases it after the stage.
4. An `output_alpha` handler (with or without a model) returns a matte, height x width with values 0..1. The stage multiplies it into the image's alpha (a mask keeps the alpha outside it) and leaves the colour unchanged; the alpha follows later stages and is scaled with the image when it is saved. The host saves such a job as PNG when the chosen format is JPEG or HEIC, and the output line says so (`output_format_keeping_alpha` in `job_plan.rs`, `outputFormatKeepingAlpha` in `plan.ts`).
5. A job may consist of step stages alone: Restore with nothing picked, or Upscale at 1x, runs them without a main model.
6. `lowlight` (Low light, Labs, task `lowlight`, model `cidnet_lowlight`) is such a step: phase `cleanup`, order 5, after `repair` and `dereflect` and before `remove_background` (6), so it runs before the fixes. Its parameter `lowlight_strength` (0 to 1, default 0.5) is applied after the model's one analysis of the photo (`core/lowlight.py`), so the preview patch keeps the analysis per photo and analysis size and answers a new strength with `cached: true`; the host leaves the parameter out of the patch's step base (`step_base`) and of the timing key (`work_profile`). A queued job is sent with the model path installed at dispatch (`refresh_step_models`, which covers every step stage that names a catalog model). A result of Low light alone at Same size ends in `_brightened`.

7. `dereflect` (Reflections, Labs, task `dereflect`, `native_bundle`) is the step whose models run in the editing runtime: phase `cleanup`, order 4, after `repair` and before `lowlight` (5) and `remove_background` (6). Its three sizes (`windowseat_q4`, `windowseat_q3`, `windowseat_q2`) are WindowSeat merged into Qwen-Image-Edit-2509 (`core/dereflect.py`). The engine works on the photo in the authors' tiles (`tile_grid`, recorded in `tests/fixtures/dereflect_grid.json` by `scripts/export_dereflect_grid.py` and mirrored by `desktop/src-tauri/src/dereflect.rs`), runs one `sd-cli --cond-file … --one-step` per tile under the edit guard, and lists the feature `image_dereflect` only when its bundled runtime's `--help` lists those options (LocalSR's runtime patch) and, on a Mac, a size has a measured Mac memory budget (`UNIFIED_PEAKS`, the `--max-vram` a tile runs with: 4 GiB for Small and Medium). A job with the step is counted in its tiles (`work_profile`) and never joins a photo batch; the preview patch runs the job's tiles under the square, keeps them, and under Automatic waits for a click while a tile has to run. A result of Reflections alone at Same size ends in `_dereflected`.

8. `text` (Text, Labs) finds the lines of text in a photo and makes them again from the photo as the main model received it (`core/text_recovery.py`). It is a model-less step that runs after the main model: phase `grade`, order 5, after the primary and Faces, because its mask must map onto the finished picture. A job without a main model has nothing to protect the text from, so the step then does nothing. The text is remade by plain bicubic resampling: measured by the character error rate of a recogniser on lettering 4× enlarged from small sizes, every upscaler of the catalog read back worse than bicubic (see the numbers in `KNOWN_LIMITATIONS.md`), so the step carries no model. Its `mask_path` is the user's edit of the detected mask, not a compositing mask (`mask_edits_detection`): a single-channel picture of the photo's size where 0.5 leaves the detection alone, above 0.5 adds text and below 0.5 takes it out (`merge_edit`), so the generic mask blend after the handler is skipped. Parameters: `text_strength` (0 to 1, default 1, how much of the resampled text replaces the main model's result), `text_sensitivity` (0 to 1, default 0.5, moves the detector's two thresholds) and `text_grow` (0 to 32 px, default 2, how far the mask reaches beyond each line). The detector (PP-OCRv4 mobile DBNet on ONNX Runtime, CPU, `TEXT_DETECTOR_MODEL`) is not a catalog model the user picks: the engine fetches the 4.7 MB file on first use as it does the face detector. The detector is fetched and opened, and the mask is found, before the main model starts (`ImageJobRunner.prepare_text`), so a job that cannot have the detector (offline, a damaged file, a broken ONNX Runtime) ends at once with the reason and not after the main model's minutes; a job that does not need it (no main model, strength 0) never fetches it. A photo with a side above 2500 px is read a second time in overlapping 1920 px tiles at its own resolution, and only the small line-shaped boxes of that pass are kept (`TILE_MAX_SHORT`, `TILE_MIN_ASPECT`). Each line's mask feather is 0.3 of its short side, per box (so vertical or turned lines and mixed sizes get the right edge). The handler cuts one window per group of lines (12 px of the photo around the text), works on it in bands of at most 8 MP at the output's size, resamples each band to the main model's scale and mixes it into the output by the soft mask and `text_strength`; when Text is the first step after the main model it mixes straight into the output file's array (8 or 16 bit), so the whole output never becomes a float tensor. Where the photo had no colour (a grey photo the main model coloured) only the brightness is mixed, so the colour stays. Nothing outside the mask changes, and the photo it reads is the one after Dust & scratches, Reflections, Low light and the fixes. The engine lists the feature `image_text` only when ONNX Runtime is present. The preview patch skips the step with a note, because the patch sees too little of the photo to find its text. Colour keeps the photo's own luminance (`colorize_rgb_array` replaces only the two colour planes) and Low light takes the detail from the photo through a guided filter; on darkened text photos Low light left the recogniser's error rate at 1.4 % (1.6 % without it), so neither is kept out of the mask; Kandinsky ImageSR's result is replaced inside the mask. SeedVR2 is a video model and Edit rewrites the whole picture in its own task, with no stage list to carry the step, so those two cannot honour a text mask.

## Main-model parameters: Kandinsky ImageSR's creativity

The `upscale` step declares `creativity` (0 to 8, default 4), the one parameter of the main
model's stage, and only a photo bundle that lists it in its `parameters` (Kandinsky ImageSR 2.0,
Labs, catalog `photo_models`) takes it. The window keeps it in `UiSettings.primary_params`; both
planners copy it into `StartBatchInput.primary_params` in Upscale only (`build_start_input`,
`buildStartInput`); at start the host keeps the parameters the chosen model declares
(`keep_declared_primary_params`), so a saved value never reaches another upscaler, and sends them
as the main stage's `params`. The engine refuses `creativity` on any other main model. A photo
bundle runs at 1× in Upscale too (its x1 mode: `runs_at_1x` in `pipeline.py`,
`photo_model_runs_at_1x` in `catalog.rs`), runs only on engines that list `image_kandinsky_sr`,
and is sent with the bundle directory installed at dispatch (`refresh_photo_bundle`). The timing
key leaves `creativity`, the tile size and the halo out and counts the model's own 1024 px tiles
(`work_profile`): creativity picks the timestep of the one step, not the work.

## Adding a Video Step

1. Add or update the `StepDefinition` in `src/localsr/core/steps.py` with `"video"` in `media` (and `phase`, `order`, `needs_model`, `required_feature`, and any `StepParameter` entries), then run `.venv/bin/python scripts/export_desktop_steps.py` to keep `desktop/src-tauri/resources/steps.json` in sync.
2. Write a `VideoStreamStage` (`Iterator[StreamFrame] -> Iterator[StreamFrame]`) in `src/localsr/core/video_chain.py` plus a handler `(stage: VideoFixStage, step_ctx: VideoStepContext) -> VideoStreamStage` that reads `stage.params` and preserves per-frame side data on `StreamFrame`.
3. Register the handler in `VIDEO_STEP_HANDLERS` (`src/localsr/core/video_chain.py`) keyed by `step.id`. `WorkerServer._run_video_job` (`src/localsr/worker/server.py`) forwards `step_id` and `params` onto `VideoFixStage` and rejects any video stage carrying `mask_path`, any step whose `media` lacks `"video"`, any step stage that brings its own model, and any model-less stage after the main model (the frame chain runs them only before it).
