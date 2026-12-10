# Photo Bit Depth (`output_bit_depth`)

Images enter and leave LocalSR as 8-bit by default (`output_bit_depth = 8`), keeping all existing pixel and container outputs unchanged. When `output_bit_depth = 16` is requested (for PNG or TIFF outputs only), 16 bits per channel are preserved from source decode through output encode.

## Protocol, Feature Gate, and Settings

- **Schema & messages**: `protocol/worker-protocol.schema.json` (and its packaged copy in `src/localsr/protocol/`) defines `output_bit_depth` on `jobRequest` with `enum: [8, 16]` and default `8`.
- **Feature gate**: The worker lists `"image_16bit"` in `engine_info.features` (`src/localsr/worker/server.py`). In the Rust host (`desktop/src-tauri/src/commands.rs`), `validate_bit_depth_engine` refuses `output_bit_depth == 16` unless the active engine announces `"image_16bit"`.
- **Wire compatibility**: `ImageJobRequest` (`desktop/src-tauri/src/protocol.rs`) skips serializing `output_bit_depth` when it equals `8`, so older engines without `"image_16bit"` never see the field.
- **Format gate**: Both `commands.rs` (`validate_settings`, `validate_start_input`, `save_recipe_checked`) and Python (`validate_image_job` in `src/localsr/worker/request_validation.py`, `require_output_format` in `src/localsr/core/image_io.py`) reject `output_bit_depth == 16` for any format other than PNG or TIFF before inference begins.
- **Settings & recipes**: `UiSettings`, `Recipe`, and `StartBatchInput` (`desktop/src-tauri/src/types.rs`) include `output_bit_depth` with a serde default of `8` without bumping `SCHEMA_VERSION`.

## Pixel and Metadata Flow

1. **Decode (`src/localsr/core/image_io.py`, `image_io_16bit.py`)**:
   - With `bit_depth=16`, camera RAW develops via LibRaw (`rawpy.postprocess(..., output_bps=16)`), 16-bit PNGs (RGB, RGBA, grey, grey+alpha, including Adam7) decode through OpenCV (`read_png_16`, using `cv2.imdecode` with `IMREAD_UNCHANGED` after Pillow header checks and the pixel budget), and high-bit-depth TIFFs decode through `tifffile` (`read_tiff_16`).
   - Any 16-bit alpha channel is kept as an `I;16` Pillow image (`self.alpha_channel`).
   - **16-bit ICC rule**: A non-RAW source with a valid embedded ICC profile is **not** converted to sRGB; working pixels stay in the source's colour space (`float32` in `[0, 1]`) and the 16-bit output embeds the source's profile bytes unchanged, preserving wide-gamut spaces losslessly. Embedded profiles are validated with LittleCMS (`ImageCms.buildTransform`); an invalid or mode-mismatched profile emits the same `Invalid ICC profile` warning and sets `has_invalid_icc = True` as the 8-bit path, and is not embedded. RAW inputs developed at 16 bits still target sRGB and embed the sRGB profile. The 8-bit path is unchanged.
2. **Inference & memmap (`src/localsr/core/inference.py`, `output_writer.py`, `image_job.py`, `image_batch.py`)**:
   - `OutputWriter` allocates a `uint16` memmap when `output_bit_depth == 16` (and `uint8` for `8`).
   - Tile outputs (`_infer_tile`, `_process_ddcolor_image`, `process_frame_face_aware`, `ImageBatchRunner._Lane`, `_passthrough_1x`, `_run_postprocess`, `fill_unfinished`) quantize `[0, 1]` to `uint16` (`* 65535`).
   - Live JPEG tile previews (`src/localsr/core/live_preview.py`) shift `uint16` down to 8-bit (`>> 8`) before JPEG compression.
3. **Encode (`src/localsr/core/image_io.py`, `image_io_16bit.py`)**:
   - `save_from_writer` dispatches `output_bit_depth == 16` to `_save_16bit_from_writer`, which handles `output_scale < scale` per-channel float32 `"F"` mode Lanczos resizing (rounded/clipped to `uint16`), Rec. 601 grey-keeping, float32 `"F"` mode 16-bit alpha resizing, and allow-listed EXIF/ICC embedding.
   - 16-bit PNGs are written by `write_png_16` via `cv2.imencode(".png", ...)` with `iCCP` and `eXIf` chunks inserted directly after `IHDR` (Pillow 13 does not write 48/64-bit RGB/RGBA PNGs); 16-bit TIFFs are written by `write_tiff_16` via `tifffile` (`adobe_deflate`, `software=False`, `metadata=None`).

## Disk and Memory Sizing

- `src/localsr/core/disk_space.py` (`image_need`, `encoded_bound`) and its Rust mirror `desktop/src-tauri/src/disk_room.rs` double both the memmap scratch estimate and the lossless PNG/TIFF encoded bound when `output_bit_depth == 16`, verified against `tests/fixtures/disk_estimate_cases.json`.
- `src/localsr/worker/image_batch.py` (`save_bytes`) doubles the per-save encoder memory estimate for 16-bit outputs.

## DNG output (`output_format = "dng"`)

`dng` is a 16-bit-only format for camera RAW sources. The request must carry `output_bit_depth = 16` and a RAW `image_path` (`validate_image_job` refuses anything else in a sentence), the worker announces the feature `"image_dng"`, and the host refuses a DNG for an engine without it (`validate_bit_depth_engine`). The window offers it when the engine lists `"dng"` in `media.image_output`. A photo of a batch that is not a camera RAW is saved as a 16-bit TIFF by the host (`input_for_photo`, `job_plan::NOT_RAW_FORMAT`); a step that sets an alpha turns the job into a PNG (`output_format_keeping_alpha`; the PNG stays 16-bit), because a DNG holds no transparency. A result beyond 4 GB (about 700 megapixels) is refused before inference (`require_image_room`): the file uses 32-bit TIFF offsets, which is what LibRaw reads.

How the picture becomes a DNG (`core/raw_colour.py`, `core/dng_writer.py`, `core/dng_output.py`):

1. The steps work on the picture LibRaw develops (camera white balance, matrix to sRGB, automatic brightening, BT.709 curve), as for every format. Nothing in the pipeline tone-maps a RAW photo any further.
2. At save time LibRaw develops the source again, in three ways (half size, so the maths is exact): linear sRGB, camera RGB, and the picture's own curve. A least-squares fit of the first two gives `P`, the 3 × 3 matrix from the camera's values to linear sRGB with the white balance in it (the fit error is about 1e-5 of the range); the third gives `k`, LibRaw's brightening scale. LibRaw's own camera matrix and white balance are used for the DNG's `ColorMatrix1` and `AsShotNeutral` when they agree with the fit (`camera_matrix`), so an editor can use the camera's own profile; otherwise (DNG sources with two calibration illuminants, cameras LibRaw has no matrix for) the matrix is the picture's own colours and `UniqueCameraModel` says `(LocalSR)`, so no editor swaps in a matrix that does not fit.
   Cost: four LibRaw developments per photo at job start (two at half size, two full size, the full-size ones for `k`: LibRaw picks the brightening scale from the histogram of the whole developed photo). Measured on the nine sample files (CC0 RAW photos), `k` from half-size developments instead is off by up to 8.9 % (0.13 EV; Sony FX3 10.22 against 9.32, Canon R50 1.44 against 1.38), so the full-size pair stays; a half-size shortcut would change the brightness of the DNG.
3. The result is decoded to linear sRGB, divided by `k`, carried back through `P^-1` to the camera's values and written as 16-bit integers. `BaselineExposure` is log2(k), so an editor shows the picture's brightness while the data keeps the scene's own scale (and LibRaw's automatic brightening, which a LibRaw-based tool applies again, lands on the same picture).
4. The strips are uncompressed: tried with Deflate (allowed by the DNG specification), the LibRaw of rawpy 0.28 (LibRaw 0.22) fails on the file ("Corrupted data or unexpected EOF"; its Deflate decoder is for floating-point DNG), and it cannot read the 64-bit TIFF form at all. Adobe's writer uses lossless JPEG; LocalSR does not write it yet. A 24 MP photo is 145 MB.

What is lost compared with the RAW file, measured on seven CC0 photos (`Notes/070-work/dng/`): the picture's highlights above LibRaw's automatic exposure (0.7 to 1.9 % of the pixels are clipped in the picture and not in the sensor data), and colours outside sRGB (under 0.04 % of the pixels went out of range). The round trip through LibRaw's defaults differs from the picture by a mean CIEDE2000 of 0.015 to 0.07 (99th percentile under 0.35).

