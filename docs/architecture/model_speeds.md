# Model speeds and time ratings

The model library shows a time beside each model, such as `≈ 12 s`, with a second line that says where the number comes from. This page describes how the engine's measured speeds, the host's finished jobs, the Benchmark and the catalog's `relative_time` combine into those times. The design is in `docs/design/library-examples-and-ratings.md`; the message is in `protocol/README.md`.

## Who owns what

- The engine (`src/localsr/core/speed_table.py`, `src/localsr/worker/job_progress.py`, `src/localsr/worker/model_speeds.py`) learns the speed of each image step from finished jobs and answers `model_speeds_request`.
- The host (`desktop/src-tauri/src/model_speeds.rs`, `queue_timing.rs`, `database.rs`) asks the engine, and reads its own table of finished jobs for the models the engine does not time per megapixel: video models, frame interpolation and edit models.
- The window (`desktop/src/lib/modelTime.ts`, `desktop/src/ModelLibrary.svelte`) combines the two answers with the Benchmark and the catalog into one time and one wording. `modelTime` serves the list row and the details, so they cannot disagree.
- `relative_time` is data in the catalog (`CatalogModel` in `src/localsr/core/model_catalog.py`, `desktop/src-tauri/src/types.rs`), measured by the scripts below and never changed at run time.

## Messages

- `model_speeds_request` (`request_id`, `device`, `precision`, `neural_engine`) and `model_speeds` (`request_id`, `speeds`) exist only for an engine that lists the feature `model_speeds` (`src/localsr/worker/server.py`). The host sends the request with the settings the next job would carry; the engine validates it against the schema (`validate_model_speeds_request`) and answers with an empty list for a bad request or a missing table, still with the request id.
- Each speed is `model_id`, `unit` (`megapixel`, or `run` for DDColor, which always works on one fixed-size picture), `seconds` per unit, `backend` and `updated`. There is one per catalog model, the newest when several backends ran it. A custom checkpoint and a model measured together with its face model are left out (`model_speeds` in `src/localsr/worker/model_speeds.py`).
- The Tauri command `model_speeds` (`model_speeds_for`) returns `ModelSpeedsAnswer`: `speeds` (the engine's list) and `runs` (the host's list below). The host waits at most 4 seconds (`ANSWER_TIMEOUT`). An engine without the feature, no worker, a failed send or no answer leaves `speeds` empty; it is never an error, and the library then shows the Benchmark's times and the runs only (`engine_speeds`).

## Where state lives

- The engine's speed table: `speeds.json` in the user's cache folder for LocalSR (`speed_table_path`; `LOCALSR_SPEED_TABLE` overrides it). Format version 1, at most 300 entries, the oldest dropped first. An entry is keyed by subject, backend and precision, and carries the `request` string `<device>|<precision>|<neural engine on or off>` the job asked for. Each new measurement moves the stored speed halfway toward itself (`SMOOTHING`). A missing, broken or foreign file reads as empty, and a table that cannot be written only learns nothing.
- The host's jobs table (the queue database, `jobs` joined with `media`): the request JSON of each completed job with its elapsed seconds. `finished_runs` reads the newest 400 (`RECENT_JOBS`). Nothing in it is kept for the library alone.
- The Benchmark's latest result (`snapshot.latest_benchmark`), kept by the host as before.

## How the engine learns a speed

`ImageJobProgress._learn_speed` runs when a step finishes. It records seconds per megapixel of the step's output (seconds per run for DDColor), measured over the tiles after the first when there are enough of them. A step that was cut short, restarted at a smaller tile size or did no tiled work leaves nothing. A primary model with a face stage is recorded as the two together, under a `model+face` subject, which `model_speeds` then leaves out. The same table also weighs the steps of the next job's progress bar. For a step it has not measured, the progress bar falls back on the catalog's `time_factor`, not on `relative_time` (`configure_work`).

## The host's runs

`model_runs` turns the finished jobs into one `ModelRun` (`model_id`, `unit`, `seconds`, `detail`) per video, interpolation and edit model.

- A job counts only for the device asked about (`data.device`), except an edit with a model that runs on the CPU, which counts for every device (see Mage below).
- The work key and units come from `queue_timing::work_profile`. For a video model that is not an image model, the unit is `frame` and the workload is the job's sizes and target resolution. Interpolation alone counts only for `x2` and `x4` jobs with no upscale, fix or face model, no de-flicker and at least two frames, in frames the model made (one between each pair at x2, three at x4). An edit is one unit, with the speed (`full` or `lightning`) kept as a variant.
- Runs of one model, unit, variant and work key form a group, in the order of their newest run. The first group of a model with a typical speed wins, so the newest workload with two runs decides (`typical_seconds_per_unit`).
- A model with fewer than two runs of one workload gets no entry. The window then says so (`No time yet. It appears after two jobs with this model.`).

## The work key and the typical speed

`work_profile(request, width, height, frames, hdr)` in `queue_timing.rs` returns a key (the request with everything that is not the work removed) and the work units. It is shared by the queue's cost line, the queued jobs' `seconds_per_unit`, `estimate_request_seconds`, and the runs above.

- The key drops job ids, file and folder paths, the frame range, the mask path of a painted step, and the parameters that do not change the work (Low light's strength, Kandinsky's creativity), and adds the source's HDR format. A job whose request cannot be read, whose source has no size, or a 1× job with no model and no stage has no key and no units.
- Units: tiles of the source (the tile size, 256 by default) times the frame count for a photo or an image-model video; frames for a temporal video model, where the source's shape is part of the key; the model's own 1024 px tiles for a photo bundle (Kandinsky ImageSR), with the tile size and halo left out of the key; Reflections' tiles when the job has that step. A 1× job that skips its upscale or temporal stage is keyed without them.
- An edit is one unit. Its key holds the model, speed, steps, device, output size (fitted to `max_dimension` and aligned to 32 px) and the Expert settings: the placements of the text encoder and the VAE, the memory limit and Any size. Absent means the automatic value.
- `typical_seconds_per_unit(runs)` takes the newest five finite runs, needs at least two, drops runs of less than a quarter of the largest, and returns the lower middle rate of the rest. The reason is that one run can be far off: the first loads the model, a small image is mostly fixed cost.

## How the window combines them

`modelTime` (`modelTime.ts`) returns a time for a job of `reference.megapixels`, in this order:

1. The model's own entry in the engine's `speeds`: seconds times megapixels, basis `jobs`. For `unit: run` (DDColor) the seconds stand for every photo, with `perRun` set.
2. The Benchmark's result for this model on the selected device (`seconds_per_input_mp` divided by the scale squared), basis `benchmark`.
3. An estimate, basis `estimate`: another model's measured speed times the ratio of the two `relative_time` values. The anchor is another model with a `megapixel` speed or a Benchmark result, a `relative_time` above 0, and the same Neural Engine setting as this model (`usesCoreMl`, `accelerator`); no estimate crosses it. Of several, the anchor whose `relative_time` is nearest wins, the newest first among equals, and the engine's own speeds are tried before the Benchmark's.
4. None, when the model has no `relative_time` (0 means not measured), is DDColor, or has no anchor.

The job a time is for comes from `referenceFor`: a 1 MP photo enlarged by the model's own scale (its scale squared in megapixels), 12 MP for a model with scale 1 (fixes), and the selected photo's own size when the library is opened from a job. A model that is too heavy for the device (`fitOf`) shows no time. `timeCell` rounds with `formatRoughDuration` (`format.ts`) and says `measured here` or `estimate`; `runCell` says `per frame` or `per edit`. The details' sentence is in `timeBasisText` and `runBasisText`.

`ModelLibrary.svelte` asks for the speeds when it opens and whenever the device, the edit GPU, the precision, the Neural Engine setting or the number of completed jobs changes. A stale answer is dropped. Edits are asked for on the edit GPU, which may differ from the chosen device.

## Mage and `cpu_only`

Mage-Flow-Edit-Turbo is the catalog bundle marked `cpu_only` (`src/localsr/core/edit_catalog.json`, `EditModel.cpu_only`; family `mage-flow-edit-turbo` in `CUSTOM_EDIT_FAMILIES`). The engine runs it on the CPU backend on every computer and ignores the GPU, the placement and the card's memory (`src/localsr/core/edit_memory.py`, `runs_on_cpu`). So its time does not depend on the GPU:

- `work_profile` keys its edits under device `cpu`, with automatic placements and no memory limit, so a changed GPU or Expert setting does not hide what earlier edits took (`edit_profile`).
- `model_runs` counts its jobs for any device (`editing::runs_on_cpu`, used by `workload`), so a library opened on another card still shows the time.
- The window asks `loadSpeeds` for the edit GPU too, and the row reads its edit time from that answer.

The host's `runs_on_cpu` knows catalog bundles only. For a bundle the user imported from their own files it answers false; the engine's own rule covers such a file by its family, but its edits are then keyed and counted per device.

## How `relative_time` is made

`relative_time` is a model's seconds per megapixel relative to Real-ESRGAN x4 (`realesrgan_x4plus`, 1.0).

- `scripts/make_model_examples.py --measure` runs each tiled model (stages `upscale`, `restore`, `deblock`, not DDColor) on its recipe's picture in a worker with its own speed table, prints the seconds per megapixel the table learned, and writes one JSON line per run with `--json-out`. `--repeat` sets the runs per model, `--wait-quiet` waits for a quiet machine, and `--neural-engine off` sends the setting so Core ML models run on PyTorch.
- `scripts/model_examples/combine_relative_time.py` takes that file from the AMD GPU and a Mac file (`relative_time_mac.json`, PyTorch on MPS with the Neural Engine off) and writes `scripts/model_examples/relative_time.json`. The value is the geometric mean of the two ratios to the reference, to two significant figures. A model measured on one device only, or whose two ratios differ by more than 2x, keeps 0 with the reason written beside it. Runs on the CPU do not count as a ROCm ratio.
- The values are copied into the catalog by hand; `tests/test_relative_time.py` keeps `model_catalog.py` and `relative_time.json` the same table and requires a value above 0 for each model with a megapixel speed unless the file lists a reason. `scripts/export_desktop_catalog.py` carries the field into `desktop/src-tauri/resources/model-catalog.json`; the Rust catalog defaults a missing field to 0.

## Limits

- No estimate across the Neural Engine, for DDColor, for a model with `relative_time` 0, or for a video, interpolation or edit model; those show measured times only.
- No "fast, medium, slow" fallback: with no measured time and no anchor the cell is empty.
- A time is one job's seconds on this computer, not a promise; the rounding is coarse by design.

## Tests

- `tests/test_model_speeds.py` (the answer, DDColor per run, unknown subjects, the newest backend, the schema, the feature), `tests/test_speed_progress.py` (what the table learns and how the progress bar uses it), `tests/test_relative_time.py`, `tests/test_model_library_catalog.py`.
- `desktop/src-tauri/src/model_speeds/tests.rs` (runs, variants, other devices, the CPU edit on any GPU, video and interpolation, the request and the timeout), `desktop/src-tauri/src/queue_timing.rs` tests (work profiles, the CPU edit key, the typical speed), `desktop/src-tauri/src/database/tests.rs`.
- `desktop/src/lib/modelTime.test.ts` (own, Benchmark, nearest anchor, no cross-backend estimate, DDColor, references, wording), `desktop/src/lib/format.test.ts`, `desktop/e2e/library.e2e.ts` and `desktop/e2e/video-engines.e2e.ts` with the fake host's `modelSpeeds` scenario.
