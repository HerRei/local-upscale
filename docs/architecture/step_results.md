# Step results

A photo job of two or more steps can show the picture each step before the main model finished with. During the job the viewer takes a JPEG of the newest step; after a lone job the step chips above the viewer compare any kept step with the original. This page says what is kept, where, for how long and who releases it. The messages are in `protocol/README.md`; the design is in `docs/design/previews-and-recipes.md` (sections 1 and 2).

## Who owns what

- The engine (`src/localsr/worker/image_job.py`) makes the pictures. `ImageJobRunner._run_stage` emits one `stage_result` after each step in `pipeline.preprocess_stages` (the steps that run before the main model), a skipped step included. `StageResult` is in `src/localsr/protocol/messages.py`.
- The host (`desktop/src-tauri/src/worker.rs`, `step_results.rs`) decides which job gets pictures, stores them, resolves comparison targets and releases everything. The path of a step file is built by the host from the job id and the index (`step_file`); the engine's `image_path` only says that a file was written.
- The window (`desktop/src/lib/workerEvents.ts`, `desktop/src/lib/jobSteps.ts`, `desktop/src/StepChips.svelte`) shows the live step states and, from `runtime.last_steps`, the chips. It never sees the step folder: `LastSteps.directory` is `#[serde(skip)]` (`desktop/src-tauri/src/types.rs`).

## Messages

- `job_request` carries two optional fields, both gated by the engine feature `stage_results` (`engine_info.features`). `stage_picture_max_dimension` (64 to 2048 in `protocol/worker-protocol.schema.json`) asks for a JPEG per step; `stage_results_directory` also asks for a full-size PNG per step.
- The host sets `stage_picture_max_dimension` to `RESULT_PREVIEW_MAX_DIMENSION` (2048) for a photo job of two or more stages on an engine with the feature, and removes it otherwise (`offer_stage_pictures`). An engine without the feature never sees either field.
- `stage_result` (`job_id`, `stage_index`, `stage_count`, `step`, `fix`, `skipped`, `note`, `width`, `height`, `jpeg_base64`, `preview_width`, `preview_height`, `image_path`) arrives before the next step's `stage_started`. A skipped step has `skipped: true`, a `note` and no picture. A step whose picture or file cannot be made does not stop the job; its `image_path` stays empty.
- The host stores `jpeg_base64` in the preview folder (`preview_cache::save_jpeg_base64`), puts the URL into `runtime.job_steps[stage_index].preview_url`, and forwards the message to the window without `jpeg_base64`, with `preview_url` instead (`worker.rs`, the `"stage_result"` arms). A message whose `stage_count` or `job_id` does not match the running job's steps is ignored (`job_step_index`).
- `stage_started` and `stage_completed` carry the optional `step` and `fix`; they move `job_steps[n].state` through `waiting`, `running`, `done` and `skipped`.

## Where state lives

- `runtime.job_steps` (`Vec<JobStep>`): the running job's steps. It exists only for a photo job of two or more stages (`job_steps_for`). Each `JobStep` has `kind`, `fix`, `model_id`, `state`, `note`, `preview_url` and `kept`.
- `<work_root>/steps/<job_id>/<index>.png`: the full-size files, one per kept step. They are 8-bit RGB (with alpha when the picture has it) in sRGB, written with PNG compression level 1, and are pictures to look at, never exports (`StepFiles` in `image_job.py`, `step_results.rs`). The engine writes each file to `<index>.png.part` and renames it, on one background thread so the next step starts at once.
- `runtime.step_files_run` (`StepFilesRun`): the folder the running job was asked to write; host only.
- `runtime.last_steps` (`LastSteps`): the steps and the folder of the last finished lone job, with `media_id`. Its `preview_url` fields are cleared, because the window takes the pictures from the files.
- The JPEGs of the running job live in `paths.preview_root` and are released through `cleanup_stale_previews` when the step list is cleared (`take_job_steps`).

## What is kept

- Only a lone photo job gets files: it is the one job sent, and at most one job is queued (`offer_step_files`: `jobs_sent == 1` and `queued_job_count() <= 1`). A batch, or a job with another queued behind it, gets no `stage_results_directory`, and a request queued for another engine loses the field. Its steps still get live JPEGs and states.
- `JobStep.kept` is true when the step is not skipped, the engine named a file in `image_path`, and the host had a `step_files_run` for the job.
- The last step is the main model. It has no step file; its chip stands for the finished result, addressed by the job id.
- When the job completes, `keep_run` moves the steps into `last_steps` if at least one is kept. Otherwise the folder is removed at once. A job stopped so that only its finished part is kept (`partial`) keeps no step pictures.
- The engine finishes the writer before `job_completed` (`StepFiles.finish`), so every file named in a `stage_result` exists when the host handles the completion. A cancelled or failed job removes the folder (`StepFiles.discard`).

## How a chip shows a step

- A comparison target `<job_id>#<index>` names a step; any other target is a result (`is_step_target`, `TARGET_SEPARATOR`). `compare::resolve_pair_target` sends a step target to `step_results::step_file`, which accepts only the last lone job of that media file, an index of a kept step, and a regular file (`symlink_metadata`). Anything else gives the error that the step's picture is no longer available. From there the existing comparison path (preview and regions) runs as for a result.
- `resultStepChips` (`desktop/src/lib/jobSteps.ts`) builds the chips when the last job had two or more steps and none of them is `edit` or `video`. The last chip is the finished result. A chip is disabled when its step was skipped or, for a step before the last, when it is not kept; the title says so. `App.svelte` shows the chips only while the shown result is that of `last_steps`, the media file matches and the job was not a batch.
- `validStepTarget` falls back to the default choice when a step target no longer points to a kept step of `last_steps`.

## How it is released

- `release_locked` removes `last_steps` and its folder. When the comparison pair shows a step it also clears the pair and returns the preview-folder URLs for the caller to release. With `only_media` it acts only on that media file; with `running` set it also removes the running job's folder.
- Callers: the next job being sent (`worker.rs`, with `running` set), `remove_media_checked` (for that file only), `clear_results_checked` and `clear_all_media_and_previews` in `commands.rs`. Removing another file keeps the steps.
- `release` is the same without a filter and releases the preview-folder pictures. `lib.rs` calls it on `RunEvent::Exit`, followed by `drop_run`.
- `drop_run` removes the running job's folder when the job is not going to be kept. It runs on `job_cancelled` and `job_failed`, and a dead or restarted engine removes the folder in the same place it ends the active job (`worker.rs`).
- `empty_at_start` removes `<work_root>/steps` when the state is created (`state.rs`), for a crash that left files.

## Limits

- Photos only, the last lone job only. Video, Edit and batches get no chips.
- No pictures when the engine lacks `stage_results`; the viewer then keeps the source as the base between steps.
- If a step file cannot be written, the engine logs it, sends an empty `image_path` and goes on; that chip is disabled.
- A 16-bit job writes 8-bit step pictures.

## Tests

- `tests/test_live_preview.py` (the step tests): a picture per step at viewer size, none without the field, a skipped step without picture, files complete before `job_completed`, an unwritable folder does not stop the job, no file for a skipped step, none after a cancel.
- `tests/test_worker_protocol_contract.py` `test_stage_results_are_an_engine_feature_with_an_additive_request_field_and_message` pins the feature, the bounds and the field order; `tests/test_request_validation.py` pins the size bound.
- `desktop/src-tauri/src/worker/tests.rs`: a lone job is offered the folder, a job with another queued is not, a completed lone job keeps `last_steps` without the folder in its serialised form, `resolve_pair_target` refuses what is not kept, and the folder goes with the next job, `clear_results`, `remove_media` and `clear_media` but not with another file's removal. A cancelled or failed job keeps nothing, and start-up empties the folder.
- `desktop/src/lib/jobSteps.test.ts`, `desktop/src/lib/workerEvents.test.ts`, `desktop/src/PreviewPane.test.ts` and `desktop/src/App.test.ts` (no chips for a video or a batch); `desktop/e2e/steps.e2e.ts` runs a four-step job through the fake host.
