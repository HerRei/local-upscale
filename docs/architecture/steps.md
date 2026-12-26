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

- `id`: unique step identifier (e.g. `blur`, `jpeg`, `upscale`, `faces`, `deflicker`, `interpolate`).
- `media`: tuple of supported media kinds (`"image"`, `"video"`).
- `phase`: execution phase from `PHASES` (`audio`, `geometry`, `cleanup`, `restore`, `primary`, `face`, `temporal`, `grade`, `encode`).
- `order`: sort rank within the phase (and `fix_chip_order` for Fix chip display order).
- `needs_model`: whether the step requires a model/bundle checkpoint.
- `supports_mask`: whether stages for this step may carry a `mask_path` for linear compositing (`mask * stage_output + (1 - mask) * stage_input`).
- `requires_mask`: the step has nothing to do without a mask, so a stage of it must carry one (`The <id> stage needs a mask.`). The window never sends one: the host draws it from the photo's painted strokes (`repair_mask.rs`), names it on that photo's job and patch, and leaves the step out for a photo without paint; a `mask_path` the window sends on such a step is refused. Both planners leave the step out unless the open photo is listed in `masked_steps`. `repair` (Dust & scratches) and `remove` (Remove objects) set it; each keeps its own paint per photo (table `step_paint`, one row per photo and step; commands `get_step_strokes` / `set_step_strokes` with the step id; `get_repair_strokes` / `set_repair_strokes` stay for Dust & scratches), and the host draws each step's mask into its own file (`step_mask_file_name`).
- `stage_kind` / `role` / `fix_kind`: protocol stage kind, pipeline role, and optional Fix chip id.
- `in_image_pipeline` / `in_recipe_stages`: whether the step appears in bounded image `stages[]` requests and saved `Recipe.stages`.
- `label` / `row_label` / `short_name` / `stage_label`: UI and worker status strings.
- `required_feature`: worker `engine_info.features` entry gating the step (`image_edit`, `video_interpolation`, `video_audio_denoise`, etc.).
- `dev_only`: the worker lists the step's `required_feature` and runs the step only when it was started with `LOCALSR_DEV_STEPS=1` (the desktop host passes its environment on). No step uses this gate now: `grain` was the only one until video grain shipped, and `remove_background` shipped with the Backgr. row, `deinterlace` with the Scan row, `stabilise` with the Stabilise row and `repair` with the Dust & scratches row. Photos have no Film grain row yet, so the step stays out of the window for them, but the engine takes it.
- `downloads`: ids of files the step fetches for itself at its first job (`model_catalog.STEP_DOWNLOADS`: the 3.8 MB face detector of Faces, the 4.7 MB text detector of Text). `steps.json` lists them with their names and sizes (`id`, `name`, `size_bytes`) so the window can name them before Start; they are not models to pick, and the host does not download them (the engine does, with the same size and hash checks as a catalog model).
- `model_task`: for a step stage that needs a model, the catalog `purposes` entry its models carry. A step with `needs_model=True` is a step stage only when it is not a fix and names one.
- `model_task` on a step with `needs_model=False` (`repair`, task `inpaint`): the step runs without a model and uses the catalog's model for the task when the host names it. Both planners (`job_plan.rs`, `plan.ts`) then give the plan row that model, with its download size while it is missing, but only when the engine lists the step's `required_feature` with `_model` appended (`image_repair_model`); without that feature or a catalog entry the row is the model-less row. The host puts `model_id` and the installed `model_path` on the stage of each painted photo's job when it queues it (a photo without paint has no stage, and a painted photo whose model is not installed is refused), and a queued job is sent with the path of the installed entry as it is at dispatch (`refresh_step_models`).
- A `repair` stage may also carry `model_id` `migan` and the model's `model_path` (engine feature `image_repair_model`). The engine checks the file against the catalog entry (purpose `inpaint`) and fills the painted marks wider than a hairline with it on ONNX Runtime, one window per group of nearby marks, reporting progress per window and stopping between windows on cancel (`core/repair.py`). Without a model the stage fills every mark with Telea, as before. `work_profile` leaves every stage's `mask_path` out of the timing key, so painted photos of the same plan share their measured times.
- The area of a step: any other step that takes a mask (`supports_mask`, neither `requires_mask` nor `mask_edits_detection`: Noise, Blur, JPEG, Colour, Low light, Dehalo, Natural sharpen, Film grain) keeps paint per photo too, as the area it works on. `get_step_strokes` / `set_step_strokes` take every such step (Text's mask edits its detection and keeps no paint). The host draws the photo's strokes with a soft edge (`repair_mask::draw_area_mask`: the hard stroke mask blurred by a Gaussian of an eighth of the median brush width, 1 to 48 px, with what was erased feathered on its own by the erase brush and taken out afterwards, so an erased hole stays clear; paint that reaches the photo's edge stays solid there), names the file on the photo's `fix_stages` or `step_stages` entry on Start and on the preview (`input_for_photo`), and the engine blends once in `_apply_stage_mask`, so the picture equals the step's own result where the mask is full, the input where it is empty and the linear mix between (`tests/test_step_areas.py`, measured to within one 8-bit level). A photo without paint for a step, or whose paint covers no pixel, runs the step on the whole photo. The media item carries `step_areas` (paint strokes per such step); Dust & scratches and Remove objects keep `repair_marks` and `remove_marks`. The window learns the host can do this from the host feature `step_areas` in `engine.features`, which the host adds when the engine lists `image_step_areas`; a photo with an area on an engine that lacks it is refused at Start and for the preview. Older (test) builds kept the paint of Dust & scratches and Remove objects in columns of the media table; opening such a queue copies it to `step_paint` unchanged (`copy_paint_to_step_paint`, revisions included) and leaves the old columns in place. A photo that already has a `step_paint` row keeps it, and the copy never overwrites paint, so edits made in an older test build after the upgrade are not carried back. A failing copy rolls back and is logged; it never moves the queue file aside. The masks of this table are named `paint-<photo>-<step>-<revision>.png`, a name no older build uses, so two builds never reuse each other's mask files. Videos take no paint: a video stage with a mask is refused by the engine.
- A photo's mask for a `requires_mask` step is its found marks (engine feature `dust_find`, `dust_find_request`, `core/dust_detect.py`) with the person's strokes drawn over them in order (`repair_mask::draw_mask_over`): found plus painted minus erased. The host keeps the found marks in a packed file of its own (`found_marks.rs`) and counts them in `repair_marks` (`repair_found` is the found part); a search bumps `repair_rev` like a stroke change, so the mask file is drawn again. `docs/dust-detection.md` has the method and the measured numbers.
- `output_alpha`: the step's handler returns a matte that becomes the image's alpha; a photo job with such a step saves as PNG unless its format keeps alpha (PNG, TIFF, WebP).
- `native_bundle`: the step's models are bundles of the editing catalog (`src/localsr/core/edit_catalog.json`, entries of kind `step_model` whose `task` is the step's `model_task`) that the native editing runtime runs, not models the engine loads. The host lists them as `EditSetup.step_models`, a job's entry names one by `model_id`, the plan row carries it as `edit_model_id` (TypeScript `editModel`) so it downloads with the start like Quick's add-on, and the stage is sent with the bundle's folder as `model_path`, resolved at start and again at send time (`installed_step_bundle` in `commands.rs`). The engine lists the step's feature only when its own runtime can run it. Only `dereflect` sets it.
- RAW denoise (`raw_denoise`, task `rawdenoise`, engine feature `image_raw_denoise`, a Labs row of the Fix list) is a model step whose models are ONNX files that the engine runs itself, so `_engine_model` leaves it out of the engine's model cache. It is not a stage on pixels: `ImageJobRunner.run` takes it out of the stage loop and hands it to `ImageManager.load`, which develops a camera RAW photo through it instead of LibRaw (`core/raw_denoise.py`) and keeps the ordinary develop, with a note, for any photo it cannot take. The stage's `model_id` names TreeNet (`rawdenoise_treenet`, for Quick and Best); The plan downloads both sensor graphs so the worker can use TreeNet X-Trans for Fujifilm X-Trans files when it reads the sensor layout. The host leaves the stage out of the start input of a photo that is not a camera RAW file (`input_for_photo` in `commands.rs`). Its one parameter, `iso`, is optional (the file's EXIF, else 3200). Design: `docs/design/raw-denoise.md`.
- `parameters`: `StepParameter` entries naming each parameter's type, default, choices, numeric bounds, `nullable`, and `required`.

## Step order

The registry orders steps by phase, in the order of `PHASES`, and then by `order` inside the phase. The host's Fix list sorts the same way (`fixRowOrder` in `desktop/src/lib/fixRows.ts`). Steps in the registry order:

| Phase | Steps (`order`) |
| --- | --- |
| `audio` | `audio_denoise` (10) |
| `geometry` | `deinterlace` (10), `stabilise` (20) |
| `cleanup` | `raw_denoise` (1), `remove` (2), `repair` (3), `dereflect` (4), `lowlight` (5), `remove_background` (6), `temporal_denoise` (7, video) |
| `restore` | `jpeg` (10), `noise` (20), `blur` (30), `colour` (40) |
| `primary` | `restore` (10), `upscale` (20), `video` (30), `edit` (40) |
| `face` | none (`face_restore` was removed; the host keeps `settings.rs` `drop_the_old_faces_step` to clean old saved settings) |
| `temporal` | `deflicker` (10), `interpolate` (20) |
| `grade` | `text` (1), `faces` (2), `dehalo` (3), `sharpen` (5), `grain` (10, photos and video), `sdr_to_hdr` (20) |
| `encode` | none |

`remove` is Remove objects, `repair` is Dust & scratches, `dereflect` is Reflections, `lowlight` is Low light, `remove_background` is Remove background, `faces` is Faces and `text` is Text (the `label` of each step). A step stage whose phase comes before `primary` runs before the fixes, and one whose phase comes after `primary` runs after the primary (`image_pipeline_stages`).

The Fix list shows the steps that have a Fix row, in the same order (`fixRowOrder`, pinned in `desktop/src/lib/fixRows.test.ts`):

- A photo: Dust & scratches (`repair`), Reflections (`dereflect`), Low light (`lowlight`), JPEG artifacts, Noise, Blur, Colour.
- A video: Stabilise, Temporal denoise, Compression (`jpeg`), Noise, Blur, Colour, De-flicker.

Some of these rows appear only when the engine lists the step's `required_feature`. `remove_background` and `deinterlace` have no Fix row. `DEFAULT_FIX_ORDER` lists the fix kinds by `order`: `jpeg`, `noise`, `blur`, `colour`. `fix_chip_order` is a second number on the same steps (`noise` 1, `blur` 2, `jpeg` 3, `colour` 4), exported to `steps.json` for the Fix chips.

## Adding a New Step

1. Add a `StepDefinition` (and any `StepParameter` bounds/choices and `required_feature`) to `STEPS` in `src/localsr/core/steps.py`.
2. Run `.venv/bin/python scripts/export_desktop_steps.py` to regenerate `desktop/src-tauri/resources/steps.json`.
3. Implement the step's execution in the Python worker and add any new persisted UI/recipe fields or UI controls needed to configure it.
4. If the new step adds a `FixKind`, `StageKind`, `RecipeStage.kind`, or `PlanStage.kind` string literal in TypeScript, add that literal to the union types in `desktop/src/lib/types.ts` / `desktop/src/lib/plan.ts` (enforced by `desktop/src/lib/steps.test.ts`).

## Adding a Model-less or Masked Step

1. In `src/localsr/core/steps.py`, add the `StepDefinition` with `needs_model=False`, `in_image_pipeline=True`, `phase` placed where it runs (`geometry`, `cleanup`, `restore` before `primary`, or `grade` after `primary`), and `supports_mask=True` if the step accepts a mask. Declare every parameter in `parameters` using `StepParameter(..., required=...)`; Python (`validate_step_params`), Rust (`StepRegistry::validate_stage_params`), and TypeScript (`validateStepParams`) all validate `params` from `steps.json` without per-step validators.
2. Re-export `desktop/src-tauri/resources/steps.json` with `.venv/bin/python scripts/export_desktop_steps.py`.
3. Register one implementation function in `IMAGE_STEP_HANDLERS` (`src/localsr/worker/image_job.py`) keyed by `step.id`. It receives `(runner, image, stage, index, data, progress, notes)` and returns an updated image dict (`stage.params` holds validated parameters).
4. Do not implement masking inside the step itself: `ImageJobRunner` reads any `stage.mask_path` as a single-channel 8- or 16-bit image, resizes it with bilinear resampling to the stage's output resolution, and composites `mask * stage_output + (1 - mask) * stage_input` once in `_apply_stage_mask`. Callers that want feathered edges supply an already-feathered mask.
5. In the Rust host, any stage carrying `params` or `mask_path` is gated behind `limits().stage_params_feature` (`stage_params_and_masks`) so older engines never receive them.
6. A job adds such a step by id through `step_stages` (`StepStageSelection {step, params?, mask_path?, model_id?}` in `UiSettings` and `StartBatchInput`, omitted when empty). The host plans it (`job_plan.rs` `active_step_stages`, `plan.ts` `activeStepStages`, same rules in the parity fixture), validates it on save and start (`commands.rs` `validate_step_stages`, `validate_step_stages_engine`, and every mask path must be a granted media file), and sends it as an ordinary `stages[]` entry: before the fixes when its phase comes before `primary`, after the primary when it comes after `primary` (`image_pipeline_stages`). Each step runs at most once; `limits.max_step_stages` bounds the list. Settings load drops entries this version cannot run. Give a step that should stay hidden `dev_only=True` and a `required_feature`. Design: `docs/design/foundation-c.md`.

## Adding a Step with a Model or an Alpha Output

1. Give the `StepDefinition` `needs_model=True` and a `model_task` (a step stage cannot be a fix), and add its catalog models with that task in their `purposes`. Set `output_alpha=True` for a step whose result is a matte (photos only). Re-export `steps.json`.
2. A job names the model in `StepStageSelection.model_id`. The host requires it at start, resolves it as it resolves a fix's model (`installed_stage_model` in `commands.rs`: in the catalog, of the step's task, installed) and sends it as the stage's `model_id` and `model_path`; the worker checks the file against the catalog SHA-256 before reading it. The plan shows the model's row (download, needs a file, or missing) like a fix's, and settings load drops an entry whose model this catalog does not offer for the step.
3. Register the handler in `IMAGE_MODEL_STEP_HANDLERS` (`src/localsr/worker/image_job.py`). It receives `(runner, image, stage, index, data, progress, notes, model)`, where `model` is a `StepModel` (path, inspected info, the module the engine loaded, device, precision); the runner loads the model as a fix's is and releases it after the stage.
4. An `output_alpha` handler (with or without a model) returns a matte, height x width with values 0..1. The stage multiplies it into the image's alpha (a mask keeps the alpha outside it) and leaves the colour unchanged; the alpha follows later stages and is scaled with the image when it is saved. The host saves such a job as PNG when the chosen format is JPEG or HEIC, and the output line says so (`output_format_keeping_alpha` in `job_plan.rs`, `outputFormatKeepingAlpha` in `plan.ts`).
5. A job may consist of step stages alone: Restore with nothing picked, or Upscale at 1x, runs them without a main model.
6. `lowlight` (Low light, Labs, task `lowlight`, model `cidnet_lowlight`) is such a step: phase `cleanup`, order 5, after `repair` and `dereflect` and before `remove_background` (6), so it runs before the fixes. Its parameter `lowlight_strength` (0 to 1, default 0.5) is applied after the model's one analysis of the photo (`core/lowlight.py`), so the preview patch keeps the analysis per photo and analysis size and answers a new strength with `cached: true`; the host leaves the parameter out of the patch's step base (`step_base`) and of the timing key (`work_profile`). A queued job is sent with the model path installed at dispatch (`refresh_step_models`, which covers every step stage that names a catalog model). A result of Low light alone at Same size ends in `_brightened`.

7. `dereflect` (Reflections, Labs, task `dereflect`, `native_bundle`) is the step whose models run in the editing runtime: phase `cleanup`, order 4, after `repair` and before `lowlight` (5) and `remove_background` (6). Its three sizes (`windowseat_q4`, `windowseat_q3`, `windowseat_q2`) are WindowSeat merged into Qwen-Image-Edit-2509 (`core/dereflect.py`). The engine works on the photo in the authors' tiles (`tile_grid`, recorded in `tests/fixtures/dereflect_grid.json` by `scripts/export_dereflect_grid.py` and mirrored by `desktop/src-tauri/src/dereflect.rs`), runs one `sd-cli --cond-file … --one-step` per tile under the edit guard, and lists the feature `image_dereflect` only when its bundled runtime's `--help` lists those options (LocalSR's runtime patch) and, on a Mac, a size has a measured Mac memory budget (`UNIFIED_PEAKS`, the `--max-vram` a tile runs with: 4 GiB for Small and Medium). A job with the step is counted in its tiles (`work_profile`) and never joins a photo batch; the preview patch runs the job's tiles under the square, keeps them, and under Automatic waits for a click while a tile has to run. A result of Reflections alone at Same size ends in `_dereflected`.

8. `text` (Text) finds the lines of text in a photo and makes them again from the photo as the main model received it (`core/text_recovery.py`). It is a model-less step that runs after the main model: phase `grade`, order 1 (before Faces, Dehalo and Natural sharpen, which then work on the picture with its lettering already protected, and so the first step after the main model, which the in-place route below needs, whether or not Faces is ticked), after the primary, because its mask must map onto the finished picture. A job without a main model has nothing to protect the text from, so the step then does nothing. The text is remade by plain bicubic resampling: measured by the character error rate of a recogniser on lettering 4× enlarged from small sizes, every upscaler of the catalog read back worse than bicubic (see the numbers in `docs/models/README.md`, Faces and other steps), so the step carries no model. Its `mask_path` is the user's edit of the detected mask, not a compositing mask (`mask_edits_detection`): a single-channel picture of the photo's size where 0.5 leaves the detection alone, above 0.5 adds text and below 0.5 takes it out (`merge_edit`), so the generic mask blend after the handler is skipped. Parameters: `text_strength` (0 to 1, default 1, how much of the resampled text replaces the main model's result), `text_sensitivity` (0 to 1, default 0.5, moves the detector's two thresholds) and `text_grow` (0 to 32 px, default 2, how far the mask reaches beyond each line). The detector (PP-OCRv4 mobile DBNet on ONNX Runtime, CPU, `TEXT_DETECTOR_MODEL`) is not a catalog model the user picks: the engine fetches the 4.7 MB file on first use as it does the face detector. The detector is fetched and opened, and the mask is found, before the main model starts (`ImageJobRunner.prepare_text`), so a job that cannot have the detector (offline, a damaged file, a broken ONNX Runtime) ends at once with the reason and not after the main model's minutes; a job that does not need it (no main model, strength 0) never fetches it. A photo with a side above 2500 px is read a second time in overlapping 1920 px tiles at its own resolution, and only the small line-shaped boxes of that pass are kept (`TILE_MAX_SHORT`, `TILE_MIN_ASPECT`). Each line's mask feather is 0.3 of its short side, per box (so vertical or turned lines and mixed sizes get the right edge). The handler cuts one window per group of lines (12 px of the photo around the text), works on it in bands of at most 8 MP at the output's size, resamples each band to the main model's scale and mixes it into the output by the soft mask and `text_strength`; when Text is the first step after the main model it mixes straight into the output file's array (8 or 16 bit), so the whole output never becomes a float tensor. Where the photo had no colour (a grey photo the main model coloured) only the brightness is mixed, so the colour stays. Nothing outside the mask changes, and the photo it reads is the one after Dust & scratches, Reflections, Low light and the fixes. The engine lists the feature `image_text` only when ONNX Runtime is present. The preview patch skips the step with a note, because the patch sees too little of the photo to find its text. Colour keeps the photo's own luminance (`colorize_rgb_array` replaces only the two colour planes) and Low light takes the detail from the photo through a guided filter; on darkened text photos Low light left the recogniser's error rate at 1.4 % (1.6 % without it), so neither is kept out of the mask; Kandinsky ImageSR's result is replaced inside the mask. SeedVR2 is a video model and Edit rewrites the whole picture in its own task, with no stage list to carry the step, so those two cannot honour a text mask.
9. `faces` (Faces, task `face_recovery`) is the step that runs after the main model (phase `grade`, order 2: after Text, which stays the first step after the main model so that its in-place route holds, and before Dehalo, Natural sharpen and grain) on photos and on SDR video. `core/faces/` finds each face (the BlazeFace detector and 478-point mesh of Google's Face Landmarker bundle, read with `cv2.dnn`, `landmarks.py`), aligns it to the 512 px template the face model was trained on (`align.py`), runs the model on the crops in blocks (`model.py`), and adds only the model's change back to the picture, feathered and tone matched (`paste.py`): a model that returns its crop returns the photo bit for bit, and a face larger than 512 px keeps its own detail. The parameter `strength` (0 to 1) multiplies that change inside the handler (`_strength_applied` tells the runner not to mix the whole picture a second time). Faces smaller than 20 px between the eyes are left alone and counted in the job's note, as are faces beyond the 24 largest. On a video (`faces` in `VideoJobConfig`, stage `_faces_stage` after the frame is resized to its output size) a tracker finds new faces every sixth frame, follows each by measuring its own mesh in between, steadies the alignment with a One-Euro filter on the fitted transform, fades a face in and out over six frames and keeps a third of the previous frame's change (`track.py`, `video.py`). HDR video is left out. The face model has a slot in the catalog code (`FACE_RECOVERY_SLOT`) and is listed nowhere until a file exists; the detector bundle is an auxiliary download (`FACE_DETECTOR_MODEL`) fetched on first use. The older fused `face_restore` stage was removed from the step registry, worker pipeline, and protocol schema.

## Sharpening steps: Dehalo and Natural sharpen

`dehalo` (Dehalo) and `sharpen` (Natural sharpen) are model-less step stages for photos and for frame-by-frame video, in phase `grade` so that they run after the main model and Faces, at the final size, in the order Dehalo (3), Natural sharpen (5), then Film grain (10); Text (2) runs before them. Their features are `image_dehalo` and `image_sharpen` (a video job uses the same features); both are advertised by every engine, with no developer flag. Each declares one parameter, `strength` (0 to 1: Dehalo defaults to 1, Natural sharpen to 0.5), and take a mask as the area they work on (see the area of a step above). Design and measurements: `docs/design/sharpen-and-dehalo.md`.

- The algorithms are `core/dehalo.py` and `core/natural_sharpen.py`, both numpy and OpenCV on the luma plane with the change added to the three channels (`core/luma_ops.py`), so the colour is untouched. `core/sharpen_steps.py` is what the runners call: `run_on_tensor` for a photo and `FrameFilter` for a video.
- A photo's handler (`_run_sharpening_stage` in `image_job.py`) computes the whole effect; the runner then blends it with the stage's input by `strength`, as for any step that declares it, and the preview patch does the same without running the step again for a new strength. At strength 0 the handler does not compute anything.
- A video's `FrameFilter` blends itself. The video chain runs the stages after the main model in `postprocess_stages` of `VideoJobConfig`, between `_resize_and_anchor_stage` and `_frame_complete_stage`, in registry order. The server sends these steps there whether or not the job has a main model (at Same size the pipeline lists them with its other stages, `after_main` in `_run_video_job`) and refuses any other step after the main model except SDR to HDR (below). The engine refuses them, and Film grain, with HDR preservation (`_run_video_job`; the host refuses it first, `refuse_finish_steps_on_preserved_hdr`), and temporal video engines get no step stages, as before.
- Natural sharpen's noise figure is measured on the picture (`luma_ops.noise_sigma`, the median response of a Laplacian-difference mask) and, for a video, smoothed over frames (`NOISE_SMOOTHING`), so a still scene is sharpened the same in every frame. Because the figure belongs to the whole picture, a preview patch of a crop can differ slightly from the job's pixels at the crop; Dehalo has no global figure and a crop with `reach` pixels of margin equals the whole picture exactly (`tests/test_sharpen_steps.py`).
- Both steps are placed after the main model on purpose (measured in the design doc): Dehalo gains 1.5 to 2 times as much after an upscaler as before it, and Natural sharpen gains nothing by running before one. The halo width Dehalo looks for follows the job's output scale (`output_scale` of the job; `core/dehalo.py` `default_radius`), so the handler reads it from the job data and a video chain from `ctx.output_scale`.

## Remove objects

`remove` (Remove objects) is a masked step without a model of its own: phase `cleanup`, order 2,
before Dust & scratches. The user paints over each object; the host keeps the strokes (`remove_*`
columns) and draws the mask as for Dust & scratches. Parameters: `remove_method` (`auto`,
`classic`, `gan`, `generative`; default `auto`), `remove_seed` (0 to 2^31-1) and
`remove_variations` (1 to 3). The engine (`core/remove_objects.py`) splits the paint into
objects and fills each in a window `CONTEXT` (2) times its longer side, at least the method's
working size, moved inside the photo; a long thin object (a cable, a mast) is cut into cells of
the working size at full resolution. Classic is the exemplar fill (`core/exemplar_fill.py`,
Wexler et al. with PatchMatch, written from the papers) at full resolution; GAN is MI-GAN at
512 px; Generative is a diffusion inpainting bundle of the editing catalog (kind `step_model`,
task `remove`) run in the editing runtime with `--mask` (`core/remove_generative.py`, admission
like Reflections'). A learned fill is enlarged back into the photo and fades over a band of a few
pixels outside the paint (`band_for`); the step sets `blends_mask_itself`, an engine-only
registry field, so the runner does not cut that band off again. `auto` picks Classic for objects
up to `AUTO_CLASSIC_THICKNESS` px thick and the stage's learned fill for thicker ones.

The stage carries one model: the host names none for Classic, MI-GAN for GAN (the optional-model
rule above, feature `image_remove_objects_model`), and for Generative the first installed fill
bundle and its folder (`removal_model` in `commands.rs`; the engine must list
`image_remove_objects_generative`). Auto takes an installed bundle when the engine can run it and
otherwise MI-GAN; it never downloads the bundle. A generative fill with variations makes one
picture per seed (`remove_seed`, `remove_seed + 1`, ...); the first continues through the job and
the others go out in the step's `stage_result` as `variations` (`{seed, image_path}`, files
`<stage_index>-v<n>.png` beside the step's picture). Running the job again with a variation's
seed and one variation reproduces it. A result of Remove objects alone at Same size ends in
`_removed`. The preview patch does not show the step yet (see the UI needs in the lane report).

0.7.0 ships no generative bundle (bake-off 2026-12-01, `Notes/070-work/objremove/bake/sheets`):
klein with the neutral prompt returns a blank patch, with "photo, natural surroundings, seamless
continuation of the surroundings, no objects" it paints a new scene; Flex.2 preview paints a new
object. The catalog has no `remove` bundle, so `image_remove_objects_generative` is not listed
and the window must not offer Generative or variations.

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

## Size: a factor or a target size

An Upscale photo job asks for its size one of two ways, never both: the factor `output_scale`
(2×, 3×, 4×; the step's parameter in the registry), or a target size, `UiSettings.target_size`
(`TargetSizeSetting`: a long edge, a width or a height in pixels, or a print size in cm or inches
with the PPI that turns it into pixels; `desktop/src-tauri/src/target_size.rs`, `lib/targetSize.ts`).
A target replaces the factor, which stays saved for when it is cleared. It is for photos only:
Restore has no size, and a video is sized by its model's factor or its `target_resolution`.

- The host turns the setting into a pixel box (`TargetBox`: `max_width`, `max_height`,
  `match_orientation` for a print size) and sends it as the job's `target_size`, with `output_ppi`,
  instead of `output_scale`, and only to an engine that lists `image_target_size` (a start with a
  target is refused on an older one). Both planners (`job_plan.rs`, `plan.ts`) show the Upscale row
  as `Upscale to 3000 px`, with one photo `Upscale ×3 to 3000 × 2250 px`, or `Resize to …` with no
  model row when no photo of the job is enlarged (`source_sizes`), and `build_start_input` /
  `buildStartInput` carry the setting; the parity fixture has the cases.
- The engine (`core/target_size.py`, `resolve_target` in `worker/image_job.py`) resolves the exact
  pixels from each photo's own oriented size, so every photo of a batch keeps its aspect and
  gets its own size. `tests/fixtures/target-size-cases.json` holds the resolution cases that
  Python, Rust and TypeScript all assert. A target at or under the photo's size runs no model; a
  larger one runs the main model at its own scale and the save resizes the result to the exact
  pixels (`target_pixels`); a main model with modes of its own (Kandinsky ImageSR) takes the
  smallest of x2 and x4 that reaches the factor. The photo batch lane of the Mac leaves such a job
  to the normal runner. docs/models/target-size.md has the measurements behind these choices.
- The file's name ends in the target (`_3000px`, `_w3000px`, `_h2000px`, `_30x20cm`), the plan
  and queue timing use the mode the engine will run, and the disk check uses the exact pixels.

## Adding a Video Step

1. Add or update the `StepDefinition` in `src/localsr/core/steps.py` with `"video"` in `media` (and `phase`, `order`, `needs_model`, `required_feature`, and any `StepParameter` entries), then run `.venv/bin/python scripts/export_desktop_steps.py` to keep `desktop/src-tauri/resources/steps.json` in sync.
2. Write a `VideoStreamStage` (`Iterator[StreamFrame] -> Iterator[StreamFrame]`) in `src/localsr/core/video_chain.py` plus a handler `(stage: VideoFixStage, step_ctx: VideoStepContext) -> VideoStreamStage` that reads `stage.params` and preserves per-frame side data on `StreamFrame`.
3. Register the handler in `VIDEO_STEP_HANDLERS` (`src/localsr/core/video_chain.py`) keyed by `step.id`. `WorkerServer._run_video_job` (`src/localsr/worker/server.py`) forwards `step_id` and `params` onto `VideoFixStage` and rejects any video stage carrying `mask_path`, any step whose `media` lacks `"video"`, any step stage that brings its own model, and any model-less stage after the main model other than Dehalo, Natural sharpen, Film grain and SDR to HDR (the frame chain runs the others only before it).

## Video steps decided before decoding: Deinterlace's film and detect, SDR to HDR

- `deinterlace` takes `mode` `frame`, `field`, `film` or `detect`. `film` is inverse telecine:
  FFmpeg's `fieldmatch` pairs each film frame's fields again, `bwdif` deinterlaces what it
  could not match, and `decimate` drops the repeated frame of every five (29.97 to 23.976 fps,
  `Deinterlace.frames_per_source_frame` 4/5, so the job's rate, frame count and trim indices
  follow). `detect` runs the scan check (`check_scan` in `core/video_normalization.py`: idet on
  the first 120 decoded frames, and again after fieldmatch in either field order) and runs
  `film`, `frame` in the order it found, or `keep`, with a note (`_scan_step` in
  `video_pipeline.py`). `keep` leaves every frame as decoded, also frames flagged interlaced
  that the decoder's default bwdif would otherwise rebuild. A repeated frame once in every
  five (a pulldown that was field-matched but not decimated) also counts as film. `film` runs
  only on frames at 29.97 or 30 fps, by the stream's rate and by the first packets'
  timestamps (`frame_rate_from_timestamps`); an explicit `film` elsewhere is refused, and
  `detect` then runs `match` (fieldmatch and bwdif, no decimate) instead. The job passes the
  resolved step to the frame chain, which refuses a `film`, `detect`, `match` or `keep` frame
  it did not decode itself. Both modes need FFmpeg's `fieldmatch`,
  `decimate` and `idet` (`packaging/ffmpeg/codec-policy.json`); the engine lists
  `video_inverse_telecine` only when its media runtime has them, and the same feature answers
  `scan_check_request` (protocol README) for the Scan row before a start
  (`desktop/src-tauri/src/scan_check.rs`, command `scan_check(media_id)`). The worker converts
  only the first 120 frames, without sound, of a video its runtime cannot decode, and stops
  the check after `SCAN_CHECK_SECONDS` (60 s, inside the host's 90 s wait).
- `sdr_to_hdr` (SDR to HDR, phase `grade`, order 20, video only, engine feature
  `video_sdr_to_hdr`) runs on the finished SDR frames, after the main model, Faces, De-flicker,
  added frames and slow motion, so every SDR-only step still sees SDR. The host sends it after
  the main stage (`StepPlacement::AfterPrimary`); the worker takes it out of the stage list into
  `VideoJobConfig.sdr_to_hdr`; with Dehalo, Natural sharpen and Film grain (`postprocess_stages`) it is one of the four steps a video job runs after the main model, and it comes last: the finishing steps and the grain are made on the SDR frames before the conversion, and SDR to HDR is not refused after them. Dehalo, Natural sharpen and Film grain are refused with HDR preservation as above: the grain is added to the signal, and at the same strength it is about twice as heavy in PQ as in the SDR gamma at mid-grey at strength 20 and four times at 100 (`tests/test_video_features_together.py`).
  Parameters: `format` `pq` (HDR10) or `hlg`, and `strength` 0 to 1 (0.5): where 100% SDR lands,
  332 cd/m2 (Report ITU-R BT.2446-1's own Method C curve) to 1 000 cd/m2, log-spaced; shadows,
  mid-tones and skin keep their level (`core/sdr_to_hdr.py`). The export must be 10-bit
  (Automatic picks one); a PQ export carries HDR10 static metadata (`HdrMetadata`): SVT-AV1 the
  mastering display, x265 and the macOS helper also the MaxCLL/MaxFALL measured while the
  lossless master was written. A source that is already HDR skips the step, with a note that
  says what is written: kept as HDR under `hdr_mode` `preserve`, saved as SDR otherwise; the
  Automatic format picks for that (`export_hdr_mode`). The worker finds the step by `step`
  or by `kind` (`_converts_to_hdr`).
  With the 10-bit SDR option (`video_bit_depth` 10) the decoder hands the chain float SDR frames
  (`VideoChainContext.high_depth_sdr`); Dehalo, Natural sharpen and SDR to HDR all take them, and
  an SDR-only delivery (ProRes 422 HQ, PNG16 or TIFF16 sequences) is refused with SDR to HDR before
  the first frame. Only frames of a preserved HDR source refuse Dehalo and Natural sharpen
  (`_require_sdr_for_finish`).

## Video steps that run before the fixes, and after the main model

## Video steps that run before the fixes, and after the main model

- `temporal_denoise` (Temporal denoise, video only, phase `cleanup`, order 7, feature `video_temporal_denoise`, parameter `strength` 0 to 100, default 75, `core/temporal_denoise.py`) averages each frame with the frames around it, lined up by DIS optical flow and weighted by how well they match (noise measured from the frames). It runs on the decoded frames in the chain's first group, after the geometry steps (Scan, Stabilise) and before frames are added, Colour, the fixes and the main model (`_runs_on_decoded_frames` in `core/video_chain.py`), so every later step sees the cleaned frame. It lags by up to four frames while it looks ahead, never averages across a scene cut, refuses HDR preservation, and the preview patch leaves it out (video-only steps are not run on one decoded picture).
- `grain` (Film grain) takes `strength` (0 to 100), `size` (1 to 8 px, 1 is one value per pixel), `colour` (mono or per-channel) and `seed`. On video it runs after the main model, De-flicker, frame interpolation and slow motion, on the frames the encoder gets: `VideoJobConfig.postprocess_stages`, built from the stages after the primary and Faces (`server.py`; Dehalo and Natural sharpen share the list and run earlier, between the resize and the frame report), dispatched in `build_video_stages` before SDR to HDR. The pattern of frame `n` is drawn from the seed and `n` (`add_grain_to_frame` in `core/grain.py`), so no two frames share a pattern and every frame has the same strength. A photo keeps one pattern per seed (`frame=None`, the stream it always had). Masks are for photos; the worker refuses one on a video stage.
