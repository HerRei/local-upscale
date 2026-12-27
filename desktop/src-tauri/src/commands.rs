mod destinations;

use std::{
    collections::HashSet,
    fs,
    io::Write,
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};

use destinations::{Destinations, OutputSpace};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, State};
use uuid::Uuid;

use crate::{
    catalog,
    database::NewJob,
    downloads,
    error::{AppError, AppResult},
    integrations,
    launch::LaunchIntent,
    native_menu,
    output_names::ReservedOutputs,
    results::{MediaResults, ResultUi},
    state::{emit_state_changed, lock, AppState},
    types::{
        AppSnapshot, CatalogModel, CompareVideoSlot, CompareVideoSources, ComparisonPair,
        ComparisonSlot, Recipe, StartBatchInput, StartBenchmarkInput, UiSettings,
        VideoComparisonSources,
    },
    worker,
};

const IMAGE_EXTENSIONS: &[&str] = &[
    "jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp", "gif", "avif", "jp2", "j2k",
    // Camera RAW, developed by LibRaw.
    "dng", "cr2", "cr3", "nef", "nrw", "arw", "srf", "sr2", "raf", "orf", "rw2", "pef", "srw",
    "3fr", "iiq", "erf", "rwl", "mrw", "mef", "mos", "dcr", "kdc",
];
/// The camera RAW extensions in `IMAGE_EXTENSIONS`: the photos a DNG can be made from.
const RAW_EXTENSIONS: &[&str] = &[
    "dng", "cr2", "cr3", "nef", "nrw", "arw", "srf", "sr2", "raf", "orf", "rw2", "pef", "srw",
    "3fr", "iiq", "erf", "rwl", "mrw", "mef", "mos", "dcr", "kdc",
];
/// The FITS extensions supported when the engine advertises `image_fits` (C4/C6, W-04).
const FITS_EXTENSIONS: &[&str] = &["fits", "fit", "fts"];

/// Whether the file is a camera RAW photo, by its extension (as the engine decides it).
pub(crate) fn is_raw_photo(path: &str) -> bool {
    Path::new(path)
        .extension()
        .and_then(|extension| extension.to_str())
        .is_some_and(|extension| RAW_EXTENSIONS.contains(&extension.to_ascii_lowercase().as_str()))
}

/// Whether the file is a FITS photo, by its extension (as the engine decides it).
pub(crate) fn is_fits_photo(path: &str) -> bool {
    Path::new(path)
        .extension()
        .and_then(|extension| extension.to_str())
        .is_some_and(|extension| FITS_EXTENSIONS.contains(&extension.to_ascii_lowercase().as_str()))
}
/// HEIC/HEIF (HEVC inside) and JPEG XL are decoded by macOS, which licenses the
/// codec; LocalSR ships no decoder of its own for them.
#[cfg(target_os = "macos")]
const SYSTEM_IMAGE_EXTENSIONS: &[&str] = &["heic", "heif", "hif", "jxl"];
#[cfg(not(target_os = "macos"))]
const SYSTEM_IMAGE_EXTENSIONS: &[&str] = &[];
const VIDEO_EXTENSIONS: &[&str] = &[
    "mp4", "mov", "m4v", "mkv", "webm", "avi", "mpg", "mpeg", "mpe", "vob", "ts", "mts", "m2ts",
    "wmv", "asf", "flv", "f4v", "3gp", "3g2", "ogv", "divx",
];
const MAX_MEDIA_ITEMS: usize = 10_000;

/// Open an editing bundle's license or source page in the browser.
#[tauri::command]
pub fn open_edit_link(
    state: State<'_, Arc<AppState>>,
    model_id: String,
    link: String,
) -> AppResult<()> {
    let model = crate::editing::entries_in(&state.model_root())?
        .into_iter()
        .find(|m| m.model_id == model_id)
        .ok_or_else(|| AppError::Validation("Unknown editing model.".into()))?;
    let url = match link.as_str() {
        "license" => model.license_url,
        "source" => model.source_url,
        _ => return Err(AppError::Validation("Unknown link.".into())),
    };
    crate::host_open::that(url).map_err(|error| AppError::Validation(error.to_string()))?;
    Ok(())
}

#[tauri::command]
pub async fn preview_edit_memory(
    state: State<'_, Arc<AppState>>,
    device: String,
    candidates: Vec<Value>,
    runtime_path: String,
) -> AppResult<crate::editing::EditMemoryPreviewReply> {
    ensure_edit_can_start(&state)?;
    if !lock(&state.engine)?.as_ref().is_some_and(|engine| {
        engine
            .features
            .iter()
            .any(|feature| feature == crate::editing::EDIT_PREVIEW_FEATURE)
    }) {
        return Err(AppError::Worker(
            "This engine cannot check edit memory.".into(),
        ));
    }
    if !lock(&state.capabilities)?
        .devices
        .iter()
        .any(|entry| entry.id == device)
    {
        return Err(AppError::Validation(
            "The selected editing device is unavailable.".into(),
        ));
    }
    let native_runtime = edit_runtime(&state, &runtime_path).ok();
    let root = state.model_root();
    let (models, addons, _) = crate::editing::setup_entries_in(&root)?;
    let custom = lock(&state.settings)?.custom_edit_model.clone();
    let mut inputs = Vec::new();
    for mut input in candidates.into_iter().take(models.len() + 1) {
        let Some(id) = input.get("model_id").and_then(Value::as_str) else {
            continue;
        };
        let is_custom = id == crate::editing::CUSTOM_EDIT_MODEL_ID;
        if is_custom {
            let Some(spec) = crate::editing::find_family_spec(&custom.family) else {
                continue;
            };
            input["family"] = json!(custom.family);
            input["custom_files"] = json!(crate::editing::custom_role_entries(spec, &custom)
                .into_iter()
                .map(|(role, _, path)| (role, path))
                .collect::<std::collections::BTreeMap<_, _>>());
            input["missing_bytes"] = json!(0);
        } else {
            let Some(model) = models
                .iter()
                .find(|model| model.model_id == id && !model.is_coming_soon())
            else {
                continue;
            };
            let mut missing = crate::editing::missing_bytes(&root, model);
            if let Some(addon) = input
                .get("speed")
                .and_then(Value::as_str)
                .and_then(|speed| crate::editing::speed_addon(&addons, &model.family, speed))
            {
                missing += crate::editing::missing_bytes(&root, addon);
            }
            input["missing_bytes"] = json!(missing);
            if let Some(object) = input.as_object_mut() {
                object.remove("custom_files");
                object.remove("family");
            }
        }
        expand_preview_input(&state, &mut input)?;
        user_lora_preview_input(&state, &mut input, is_custom, &models)?;
        inputs.push(input);
    }
    let request_id = Uuid::new_v4().to_string();
    let (sender, receiver) = tokio::sync::oneshot::channel();
    lock(&state.edit_previews)?.insert(request_id.clone(), sender);
    let sent = worker::send(
        &state,
        &json!({
            "type": "edit_memory_preview_request",
            "data": {
            "request_id": request_id,
            "device": device,
            "runtime_path": native_runtime,
            "candidates": inputs
        }
        }),
    );
    let result = match sent {
        Ok(()) => tokio::time::timeout(Duration::from_secs(8), receiver)
            .await
            .ok()
            .and_then(Result::ok)
            .ok_or_else(|| {
                AppError::Worker("The engine did not answer the edit memory check.".into())
            }),
        Err(error) => Err(error),
    };
    lock(&state.edit_previews)?.remove(&request_id);
    let reply: crate::editing::EditMemoryPreviewReply = serde_json::from_value(result?)?;
    if reply.device != device {
        return Err(AppError::Worker(
            "Received memory readings for a different device.".into(),
        ));
    }
    Ok(reply)
}

#[tauri::command]
pub async fn start_edit(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    input: crate::editing::StartEditInput,
) -> AppResult<()> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        start_edit_checked(&state, input)?;
        worker::dispatch_next(&state, &app)?;
        emit_state_changed(&app);
        Ok(())
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not start the edit: {error}")))?
}

fn ensure_edit_can_start(state: &AppState) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    ensure_not_moving_models(state)?;
    if state
        .worker
        .shutting_down
        .load(std::sync::atomic::Ordering::SeqCst)
        || lock(&state.runtime)?.worker != "ready"
    {
        return Err(AppError::Validation(
            "Wait for the editing worker to become ready.".into(),
        ));
    }
    let edit_feature = crate::steps::registry()
        .required_feature("edit")
        .unwrap_or("image_edit");
    if !lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == edit_feature))
    {
        return Err(AppError::Validation(edit_unsupported_message(
            &crate::types::BuildInfo::current(),
        )));
    }
    Ok(())
}

pub(crate) fn start_edit_checked(
    state: &AppState,
    input: crate::editing::StartEditInput,
) -> AppResult<()> {
    ensure_edit_can_start(state)?;
    let (model, bundle_dir, custom_files) =
        if input.model_id == crate::editing::CUSTOM_EDIT_MODEL_ID {
            let custom = lock(&state.settings)?.custom_edit_model.clone();
            for path in custom.non_empty_paths() {
                state.grants.check_model_file(Path::new(path))?;
            }
            let model = crate::editing::custom_edit_model(&custom).ok_or_else(|| {
                AppError::coded(
                    "errors.host.chooseCustomEditFiles",
                    "Choose your custom editing model files first.",
                )
            })?;
            let mut files = std::collections::BTreeMap::new();
            for file in &model.files {
                let path = match file.role.as_str() {
                    "diffusion" => &custom.diffusion_path,
                    "text_encoder" => &custom.text_encoder_path,
                    "vision" => &custom.vision_path,
                    "vae" => &custom.vae_path,
                    _ => "",
                };
                files.insert(file.role.clone(), path.to_owned());
            }
            (model, String::new(), Some(files))
        } else {
            let model = crate::editing::catalog_in(&state.model_root())?
                .into_iter()
                .find(|model| model.model_id == input.model_id)
                .ok_or_else(|| AppError::Validation("Unknown editing model.".into()))?;
            if model.is_coming_soon() {
                return Err(AppError::Validation(
                    crate::types::coming_soon_error_message(&model.name),
                ));
            }
            let bundle_dir = state
                .model_root()
                .join(&model.family)
                .to_string_lossy()
                .into_owned();
            (model, bundle_dir, None)
        };
    crate::editing::validate(&input, &model).map_err(AppError::Validation)?;
    // Open and copy the references before acquiring the scheduler. Queue admission and
    // cleanup share the lock, and the reservation keeps an in-progress copy alive until then.
    let reference_originals = resolve_edit_reference_paths(state, &input.reference_ids, &model)?;
    let user_lora_entries = resolve_edit_user_loras(state, &input.user_loras, &model)?;
    let extra_lora_bytes: u64 = user_lora_entries.iter().map(|(_, size)| *size).sum();
    let user_loras: Vec<crate::protocol::EditLoraSpec> = user_lora_entries
        .into_iter()
        .map(|(spec, _)| spec)
        .collect();
    let snapshot = (!reference_originals.is_empty())
        .then(|| {
            state
                .reference_copies
                .snapshot(&state.paths.next_root, &reference_originals)
        })
        .transpose()?;
    let reference_paths = snapshot
        .as_ref()
        .map_or(&[][..], |copy| copy.paths.as_slice());
    let _scheduler = lock(&state.scheduler)?;
    ensure_edit_can_start(state)?;
    validate_edit_placement_engine(&input, lock(&state.engine)?.as_ref())?;
    // Checked now so a Quick edit without its file never queues; resolved again at send time.
    let lightning_lora = match input.speed.parse::<crate::protocol::EditSpeed>()? {
        crate::protocol::EditSpeed::Lightning => Some(lightning_lora_path(state, &model.family)?),
        crate::protocol::EditSpeed::Full => None,
    };
    // Expand (Labs) is refused here, not only hidden in the window: off means off.
    let expand_lora = match input.expand {
        Some(_) => Some(expand_lora_path(state, &model.family)?),
        None => None,
    };
    let (edit_vram_limit_mb, edit_allow_any_size, edit_allow_over_minimum) =
        edit_expert_options(state, &input)?;
    let capabilities = lock(&state.capabilities)?.clone();
    let device = capabilities
        .devices
        .iter()
        .find(|device| device.id == input.device)
        .cloned()
        .ok_or_else(|| {
            AppError::coded(
                "errors.host.editDeviceUnavailable",
                "The selected editing device is unavailable.",
            )
        })?;
    if device.is_integrated && device.id != "mps" && !model.cpu_only {
        return Err(AppError::Validation(
            "Editing on this device needs a CPU model. Use Mage-Flow or Upscale & restore.".into(),
        ));
    }
    validate_edit_expert(
        &device,
        edit_vram_limit_mb,
        edit_allow_any_size,
        edit_allow_over_minimum,
        lock(&state.engine)?.as_ref(),
    )?;
    let has_live_edit_plan = lock(&state.engine)?.as_ref().is_some_and(|engine| {
        engine
            .features
            .iter()
            .any(|feature| feature == crate::editing::EDIT_PREVIEW_FEATURE)
    });
    if !has_live_edit_plan {
        crate::editing::validate_edit_memory_with_loras(
            &model,
            &capabilities,
            &device,
            input.max_dimension,
            edit_allow_any_size,
            edit_allow_over_minimum,
            extra_lora_bytes,
        )
        .map_err(AppError::Validation)?;
    }
    let runtime = if model.runtime.as_deref() == Some("kandinsky5_i2i") {
        PathBuf::from("kandinsky5_i2i")
    } else {
        edit_runtime(state, &input.runtime_path)?
    };
    // Every photo is checked before anything is queued: one that cannot run refuses the batch.
    let photo_ids = input.photo_ids();
    let photos = edit_photos(state, &photo_ids)?;
    if let Some(expand) = &input.expand {
        for photo in &photos {
            expand
                .check_against_photo(photo.width, photo.height)
                .map_err(AppError::Validation)?;
        }
    }
    let (launch_bindings, launch_media_paths) =
        validate_launch_outputs(state, &photo_ids, &input.launch_ids)?;
    let destinations = Destinations::resolve(
        state,
        &photos,
        &launch_bindings,
        !input.launch_ids.is_empty(),
        false,
        &input.output_directory,
        input.ask_output_directory.as_deref(),
    )?;
    let output_name_pattern = lock(&state.settings)?.output_name_pattern.clone();
    let upscale = input
        .then_upscale
        .then(|| prepare_edit_upscale(state, photo_ids, input.then_scale.unwrap_or(2)))
        .transpose()?;
    let edit_date = crate::name_pattern::local_date_yyyy_mm_dd();
    let edit_model_slug = model_slug(&input.model_id);
    let edit_seed = input.seed.to_string();
    let edit_values = crate::name_pattern::PatternValues {
        task: "edit",
        scale: "",
        model: &edit_model_slug,
        date: &edit_date,
        seed: &edit_seed,
    };
    let mut checked = HashSet::new();
    for photo in &photos {
        let folder = &destinations.by_media[&photo.id].path;
        if checked.insert(folder) {
            check_edit_room_with_pattern(
                folder,
                &output_name_pattern,
                &edit_values,
                platform_path_limit(),
            )?;
            if let Some((input, _)) = &upscale {
                check_output_room_with_pattern(
                    folder,
                    input,
                    &output_name_pattern,
                    &edit_date,
                    platform_path_limit(),
                )?;
            }
        }
    }
    destinations.remember_picker_choice(state)?;
    let has_edit_mask = lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == EDIT_MASK_FEATURE));
    let mut mask_paths = std::collections::HashMap::with_capacity(photos.len());
    for media in &photos {
        if let Some(mask) = step_mask_path(state, &media.id, "edit", true)? {
            if !has_edit_mask {
                return Err(AppError::Validation(format!(
                    "{} has a painted edit mask, which this engine cannot run. Update LocalSR.",
                    media.name
                )));
            }
            mask_paths.insert(media.id.clone(), mask.to_string_lossy().into_owned());
        }
    }
    let mut admitted = Vec::with_capacity(photos.len());
    let engine = lock(&state.engine)?.clone();
    let launch_ui = ui_json(Some(&ResultUi {
        launch_folder: true,
        ..Default::default()
    }))?;
    // Admit the edits and their optional upscales together, reserving every output name.
    let admission = lock(&state.database).and_then(|database| {
        let queued = database.admit_jobs(|reserved| {
            let mut space = OutputSpace::default();
            for (reference, _) in &reference_originals {
                reserved.insert(reference);
            }
            let mut jobs = Vec::with_capacity(photos.len() * if upscale.is_some() { 2 } else { 1 });
            for media in &photos {
                let id = Uuid::new_v4().to_string();
                admitted.push((media.path.clone(), id.clone()));
                let launch_binding = launch_bindings.get(&media.id);
                let result_ui = if launch_binding.is_some_and(|binding| binding.folder.is_some()) {
                    launch_ui.clone()
                } else {
                    String::new()
                };
                let destination = &destinations.by_media[&media.id];
                let output = edit_output_path_with_pattern(
                    &destination.path,
                    &media.path,
                    &id,
                    &output_name_pattern,
                    &edit_values,
                    reserved,
                    platform_path_limit(),
                );
                let mut request = build_edit_request(
                    &id,
                    &media.path,
                    &output,
                    &model,
                    bundle_dir.clone(),
                    &runtime,
                    &input,
                    custom_files.clone(),
                    edit_vram_limit_mb,
                    edit_allow_any_size,
                    edit_allow_over_minimum,
                    lightning_lora.as_deref(),
                    mask_paths.get(&media.id).cloned(),
                    reference_paths.to_vec(),
                    input.expand.map(|expand| (expand, expand_lora.as_deref())),
                    user_loras.clone(),
                );
                if let crate::protocol::WorkerJobRequest::Edit(ref mut edit) = request {
                    edit.edit_exact_size = has_live_edit_plan;
                    edit.expected_output_dir_identity = Some(destination.identity);
                    edit.expected_source_file_identity = launch_binding
                        .and_then(|binding| binding.source_file_id)
                        .or_else(|| {
                            state
                                .verified_media_identities
                                .lock()
                                .ok()
                                .and_then(|map| map.get(&media.path).copied())
                        })
                        // The photo as it is now (EQ H-4): another file there later fails
                        // the edit when its turn comes (`queued_source_changed`).
                        .or_else(|| {
                            crate::verified_dir::regular_file_identity(Path::new(&media.path)).ok()
                        });
                }
                let request = serde_json::to_value(request)?;
                space.include(&request, media, 1);
                jobs.push(NewJob {
                    id: id.clone(),
                    media_id: media.id.clone(),
                    request_json: request.to_string(),
                    ui_json: result_ui.clone(),
                    chained_from: None,
                });
                if let Some((upscale_input, selection)) = &upscale {
                    let child_id = Uuid::new_v4().to_string();
                    let mut edited = media.clone();
                    edited.path = output.to_string_lossy().into_owned();
                    let (edit_width, edit_height) =
                        crate::disk_room::edit_request_output_dimensions(&request, media);
                    edited.width = edit_width;
                    edited.height = edit_height;
                    let child_output = section_output_path_with_pattern(
                        &destination.path,
                        &edited.path,
                        upscale_input,
                        reserved,
                        &child_id,
                        &output_name_pattern,
                        &edit_date,
                    );
                    let mut request = build_job_message_for_engine(
                        &child_id,
                        &edited,
                        &child_output,
                        &state.paths.work_root,
                        upscale_input,
                        selection,
                        engine.as_ref(),
                    )?;
                    request["data"]["expected_output_dir_identity"] =
                        serde_json::to_value(destination.identity)?;
                    // The upscaled file is a new file: it carries the AI-composite marker too.
                    if input.expand.is_some() {
                        request["data"]["composite_tag"] = serde_json::Value::Bool(true);
                    }
                    let ModelSelection::Image { native_scale, .. } = selection else {
                        return Err(AppError::Validation(
                            "Choose a photo model for the upscale.".into(),
                        ));
                    };
                    space.include(&request, &edited, u64::from(*native_scale));
                    admitted.push((media.path.clone(), child_id.clone()));
                    jobs.push(NewJob {
                        id: child_id,
                        media_id: media.id.clone(),
                        request_json: request.to_string(),
                        ui_json: result_ui,
                        chained_from: Some(id),
                    });
                }
            }
            space.check()?;
            Ok(jobs)
        })?;
        destinations.record(&database);
        Ok(queued)
    });
    let queued = admission?;
    if let Some(snapshot) = snapshot {
        snapshot.admit();
    }
    hold_queued_models(state, &queued);
    if !queued.is_empty() {
        crate::speed_probe::stop_for_start(state);
    }
    // Consume the launch plan ONLY after job admission succeeds, so failed checks never burn it.
    state
        .run_outputs
        .consume_for_media(&input.launch_ids, &launch_media_paths);
    // A launch's report covers the jobs its own start admitted.
    state.run_jobs.record(&input.launch_ids, &admitted);
    if lock(&state.runtime)?.active_job_id.is_empty() {
        worker::set_queue_paused_locked(state, false);
    }
    lock(&state.runtime)?.resumed_queued_jobs = 0;
    crate::stay_awake::sync(state);
    Ok(())
}

fn prepare_edit_upscale(
    state: &AppState,
    media_ids: Vec<String>,
    scale: u32,
) -> AppResult<(StartBatchInput, ModelSelection)> {
    if !matches!(scale, 2..=4) {
        return Err(AppError::Validation(
            "Choose 2×, 3× or 4× for the upscale after editing.".into(),
        ));
    }
    let settings = lock(&state.settings)?.clone();
    let mut input = preview_batch_input(state, &settings, None, "upscale")?;
    input.batch_mode = media_ids.len() > 1;
    input.media_ids = media_ids;
    input.output_scale = scale;
    input.target_size = None;
    // Destinations are resolved for the edit and reused by its upscale.
    input.output_directory.clear();
    if input.output_format == "dng" || input.output_format == "fits" {
        input.output_format = crate::job_plan::NOT_RAW_FORMAT.into();
        input.output_bit_depth = 16;
    }
    let steps = crate::steps::registry();
    input.step_stages.retain(|stage| {
        stage.step != "raw_denoise"
            && !steps
                .step_stage(&stage.step)
                .is_some_and(|(step, _)| step.requires_mask)
    });
    for stage in &mut input.fix_stages {
        stage.mask_path = None;
    }
    for stage in &mut input.step_stages {
        stage.mask_path = None;
    }
    prepare_start_input(state, &mut input, StartScope::Job)?;
    let selection = resolve_model_selection(state, &input)?;
    validate_checkpoint_engine(&selection, lock(&state.engine)?.as_ref())?;
    apply_effective_tile_size(state, &mut input, &selection)?;
    Ok((input, selection))
}

/// The photos an edit runs on, each checked as Start checks the items of a batch (with its
/// texts): media the user added, a photo, its preview ready and the file still there. A photo
/// whose other jobs wait or run is taken; the same edit twice is refused when it is admitted.
fn edit_photos(state: &AppState, ids: &[String]) -> AppResult<Vec<crate::types::MediaItem>> {
    if ids.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation("invalid batch size".into()));
    }
    let database = lock(&state.database)?;
    let mut photos = Vec::with_capacity(ids.len());
    for id in ids {
        let media = database.get_media(id)?.ok_or_else(|| {
            AppError::Validation("A selected media item no longer exists.".into())
        })?;
        state.grants.check_media_input(Path::new(&media.path))?;
        if media.probe_status == "failed" {
            return Err(AppError::Validation(format!(
                "{} could not be opened: {}",
                media.name, media.error
            )));
        }
        if media.probe_status != "ready" {
            return Err(AppError::Validation(format!(
                "the preview for {} is still being prepared",
                media.name
            )));
        }
        if !Path::new(&media.path).is_file() {
            return Err(AppError::Validation(format!(
                "{} is no longer available",
                media.name
            )));
        }
        if media.kind != "image" {
            return Err(AppError::Validation(
                "The chosen task does not match one or more media items.".into(),
            ));
        }
        photos.push(media);
    }
    if photos.is_empty() {
        return Err(AppError::Validation(
            "Choose at least one media item.".into(),
        ));
    }
    Ok(photos)
}

/// The run time of the edit Start would queue now, for the cost line, from earlier
/// finished edits of the same model, quality, steps, size and hardware. None means no
/// honest number: fewer than two such runs, or a photo that is not ready. A request
/// Start would refuse is an error.
#[tauri::command]
pub async fn estimate_edit(
    state: State<'_, Arc<AppState>>,
    input: crate::editing::StartEditInput,
    estimate_v1: Option<bool>,
) -> AppResult<Value> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        if estimate_v1 == Some(true) {
            return Ok(serde_json::to_value(estimate_edit_answer(&state, &input)?)?);
        }
        Ok(serde_json::to_value(estimate_edit_checked(
            &state, &input,
        )?)?)
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not estimate the edit: {error}")))?
}

pub(crate) fn estimate_edit_checked(
    state: &AppState,
    input: &crate::editing::StartEditInput,
) -> AppResult<Option<f64>> {
    let Some((request, photos)) = edit_estimate_items(state, input)? else {
        return Ok(None);
    };
    let items = photos
        .iter()
        .map(|media| (request.to_string(), media))
        .collect::<Vec<_>>();
    lock(&state.database)?.estimate_requests_seconds(&items)
}

fn estimate_edit_answer(
    state: &AppState,
    input: &crate::editing::StartEditInput,
) -> AppResult<Option<crate::estimate::Estimate>> {
    let Some((request, photos)) = edit_estimate_items(state, input)? else {
        return Ok(None);
    };
    let items = photos
        .iter()
        .map(|photo| (request.clone(), photo))
        .collect::<Vec<_>>();
    crate::estimate::for_jobs(state, &items, false)
}

fn edit_expert_options(
    state: &AppState,
    input: &crate::editing::StartEditInput,
) -> AppResult<(u64, bool, bool)> {
    let settings = lock(&state.settings)?;
    Ok((
        input
            .edit_vram_limit_mb
            .unwrap_or(settings.edit_vram_limit_mb),
        input
            .edit_allow_any_size
            .unwrap_or(settings.edit_allow_any_size),
        input
            .edit_allow_over_minimum
            .unwrap_or(settings.edit_allow_over_minimum),
    ))
}

pub(crate) fn edit_estimate_items(
    state: &AppState,
    input: &crate::editing::StartEditInput,
) -> AppResult<Option<(Value, Vec<crate::types::MediaItem>)>> {
    // Your own files differ from one run to the next under one id: no honest number.
    if input.model_id == crate::editing::CUSTOM_EDIT_MODEL_ID {
        return Ok(None);
    }
    let mut model = crate::editing::catalog_in(&state.model_root())?
        .into_iter()
        .find(|model| model.model_id == input.model_id)
        .ok_or_else(|| AppError::Validation("Unknown editing model.".into()))?;
    // Start downloads what is missing first; the estimate is for the edit after that.
    model.installed = true;
    crate::editing::validate(input, &model).map_err(AppError::Validation)?;
    let ids = input.photo_ids();
    if ids.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation("invalid batch size".into()));
    }
    let (edit_vram_limit_mb, edit_allow_any_size, edit_allow_over_minimum) =
        edit_expert_options(state, input)?;
    let database = lock(&state.database)?;
    let mut photos = Vec::with_capacity(ids.len());
    for id in &ids {
        match database.get_media(id)? {
            Some(media) if media.kind == "image" && media.probe_status == "ready" => {
                photos.push(media);
            }
            _ => return Ok(None),
        }
    }
    // The work profile uses the execution settings and the reference count. The paths are
    // placeholders, and a photo's own dimensions determine its work units.
    let reference_placeholders = vec!["reference".to_owned(); input.reference_ids.len()];
    let request = build_edit_request(
        "estimate",
        "",
        Path::new(""),
        &model,
        String::new(),
        Path::new(""),
        input,
        None,
        edit_vram_limit_mb,
        edit_allow_any_size,
        edit_allow_over_minimum,
        None,
        None,
        reference_placeholders,
        input.expand.map(|expand| (expand, None)),
        Vec::new(),
    );
    Ok(Some((serde_json::to_value(request)?, photos)))
}

#[allow(clippy::too_many_arguments)]
fn build_edit_request(
    job_id: &str,
    image_path: &str,
    output: &Path,
    model: &crate::editing::EditModel,
    bundle_dir: String,
    runtime: &Path,
    input: &crate::editing::StartEditInput,
    custom_files: Option<std::collections::BTreeMap<String, String>>,
    edit_vram_limit_mb: u64,
    edit_allow_any_size: bool,
    edit_allow_over_minimum: bool,
    lightning_lora: Option<&Path>,
    mask_path: Option<String>,
    reference_paths: Vec<String>,
    expand: Option<(crate::editing::ExpandInput, Option<&Path>)>,
    user_loras: Vec<crate::protocol::EditLoraSpec>,
) -> crate::protocol::WorkerJobRequest {
    crate::protocol::WorkerJobRequest::Edit(crate::protocol::EditJobRequest {
        job_id: job_id.to_owned(),
        image_path: image_path.to_owned(),
        output_path: output.to_string_lossy().into_owned(),
        model_id: model.model_id.clone(),
        bundle_dir,
        runtime_path: runtime.to_string_lossy().into_owned(),
        prompt: input.prompt.clone(),
        device: input.device.clone(),
        max_dimension: input.max_dimension,
        steps: input.steps,
        seed: input.seed,
        accepted_terms: input.accepted_terms,
        scratch_directory: None,
        output_temporary_directory: None,
        expected_output_dir_identity: None,
        expected_scratch_dir_identity: None,
        expected_source_file_identity: None,
        family: custom_files.as_ref().map(|_| model.family.clone()),
        custom_files,
        edit_text_encoder: input.edit_text_encoder.parse().unwrap_or_default(),
        edit_vae: input.edit_vae.parse().unwrap_or_default(),
        edit_vram_limit_mb,
        edit_allow_any_size,
        edit_allow_over_minimum,
        edit_exact_size: false,
        speed: input.speed.parse().unwrap_or_default(),
        lightning_lora_path: lightning_lora.map(|path| path.to_string_lossy().into_owned()),
        mask_path,
        reference_paths,
        expand: expand.map(|(expand, _)| expand),
        expand_lora_path: expand
            .and_then(|(_, path)| path)
            .map(|path| path.to_string_lossy().into_owned()),
        // Resolved when the job is sent (`use_current_programs`), like the add-on.
        expand_upscale_model_path: None,
        user_loras,
    })
}

/// The engine feature for `expand` and `expand_lora_path` on an edit request.
pub(crate) const EDIT_EXPAND_FEATURE: &str = "edit_expand";

/// The photo model that enlarges Expand's new area: the app's own small photo upscaler.
pub(crate) const EXPAND_PHOTO_MODEL_ID: &str = "localsr_quick_x4_v1";

/// Where LocalSR Photo S is installed, for Expand's new area; `None` when it is not (the engine
/// then enlarges the new area bicubically). The engine checks the file against the catalog.
pub(crate) fn expand_upscale_model_path(state: &AppState) -> AppResult<Option<String>> {
    Ok(lock(&state.catalog)?
        .models
        .iter()
        .find(|model| model.model_id == EXPAND_PHOTO_MODEL_ID && model.installed)
        .and_then(|model| model.installed_path.clone())
        .filter(|path| !path.is_empty()))
}

/// The memory check of an edit candidate: one that expands (the window sends `"expand": true`)
/// carries LocalSR Photo S's installed path, so the engine counts what the photo model needs;
/// any other candidate carries none, whatever the window sent.
pub(crate) fn expand_preview_input(state: &AppState, input: &mut Value) -> AppResult<()> {
    let expanding = input.get("expand").and_then(Value::as_bool) == Some(true);
    if let Some(object) = input.as_object_mut() {
        object.remove("expand");
        object.remove("expand_upscale_model_path");
        if expanding {
            if let Some(path) = expand_upscale_model_path(state)? {
                object.insert("expand_upscale_model_path".into(), json!(path));
            }
        }
    }
    Ok(())
}

/// Resolve host-owned user LoRA ids into validated `{path, filename, size_bytes, weight}`
/// descriptors for `preview_edit_memory`, stripping any untrusted `user_loras` from the webview.
fn user_lora_preview_input(
    state: &AppState,
    input: &mut Value,
    is_custom: bool,
    models: &[crate::editing::EditModel],
) -> AppResult<()> {
    let ids: Vec<String> = input
        .get("user_lora_ids")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    let is_kandinsky = !is_custom
        && input
            .get("model_id")
            .and_then(Value::as_str)
            .and_then(|id| models.iter().find(|model| model.model_id == id))
            .is_some_and(|model| model.runtime.as_deref() == Some("kandinsky5_i2i"));
    if let Some(object) = input.as_object_mut() {
        object.remove("user_lora_ids");
        object.remove("user_loras");
        if !ids.is_empty() && !is_kandinsky {
            let stored = lock(&state.edit_user_loras)?;
            let mut entries = Vec::new();
            for id in ids.into_iter().take(crate::editing::MAX_USER_LORAS) {
                let Some(entry) = stored.iter().find(|item| item.id == id) else {
                    continue;
                };
                if state
                    .grants
                    .check_model_file(&entry.canonical_path)
                    .is_err()
                {
                    continue;
                }
                let size_bytes = fs::metadata(&entry.canonical_path)
                    .ok()
                    .filter(|meta| meta.is_file() && meta.len() > 0)
                    .map(|meta| meta.len());
                match size_bytes {
                    Some(size) => entries.push(json!({
                        "path": entry.path,
                        "filename": entry.name,
                        "size_bytes": size,
                        "weight": entry.weight,
                    })),
                    None => entries.push(json!({
                        "path": entry.path,
                        "filename": entry.name,
                        "weight": entry.weight,
                    })),
                }
            }
            if !entries.is_empty() {
                object.insert("user_loras".into(), Value::Array(entries));
            }
        }
    }
    Ok(())
}

/// The installed Expand add-on for a model family. Refused while Settings › Labs › Expand is
/// off, on an engine without the feature, and when the add-on is not downloaded; the
/// host resolves it when the edit is queued and again when it is sent.
pub(crate) fn expand_lora_path(state: &AppState, family: &str) -> AppResult<PathBuf> {
    if !lock(&state.settings)?.expand {
        return Err(AppError::Validation(
            "Expand is off. Turn it on in Settings › Labs.".into(),
        ));
    }
    if !lock(&state.engine)?.as_ref().is_some_and(|engine| {
        engine
            .features
            .iter()
            .any(|feature| feature == EDIT_EXPAND_FEATURE)
    }) {
        return Err(AppError::Validation(
            "This engine cannot expand photos. Update LocalSR.".into(),
        ));
    }
    let model_root = state.model_root();
    let addons = crate::editing::task_addons_in(&model_root)?;
    let addon = crate::editing::expand_addon(&addons, family)
        .ok_or_else(|| AppError::Validation("Expand needs FLUX.2 klein 4B.".into()))?;
    crate::editing::addon_file(&model_root, addon).ok_or_else(|| {
        AppError::Validation(
            "Expand needs its add-on, which is not downloaded. Download it in the model library."
                .into(),
        )
    })
}

/// The installed Lightning LoRA for a model family, where a Quick edit loads it from. The
/// host resolves it when the edit is queued and again when it is sent, from the catalog
/// entry in the current model folder, never from a path the queue file holds. An error
/// says what is missing: the engine feature, an add-on for the family, or its file.
pub(crate) fn lightning_lora_path(state: &AppState, family: &str) -> AppResult<PathBuf> {
    if !lock(&state.engine)?.as_ref().is_some_and(|engine| {
        engine
            .features
            .iter()
            .any(|feature| feature == EDIT_LIGHTNING_FEATURE)
    }) {
        return Err(AppError::Validation(
            "This engine cannot run Lightning. Update LocalSR, or turn Lightning off.".into(),
        ));
    }
    let model_root = state.model_root();
    let addons = crate::editing::addons_in(&model_root)?;
    let addon = crate::editing::speed_addon(&addons, family, crate::editing::LIGHTNING_SPEED)
        .ok_or_else(|| {
            AppError::Validation(
                "Lightning is not available for this edit model. Turn Lightning off.".into(),
            )
        })?;
    crate::editing::addon_file(&model_root, addon).ok_or_else(|| {
        AppError::coded(
            "errors.host.editQuickNeedsLightning",
            "Lightning needs its add-on file, which is not downloaded. Download it in the model library, or turn Lightning off.",
        )
    })
}

/// The engine feature for `speed` and `lightning_lora_path` on an edit request.
pub(crate) const EDIT_LIGHTNING_FEATURE: &str = "edit_lightning";
/// The engine feature for `mask_path` on an edit request.
pub(crate) const EDIT_MASK_FEATURE: &str = "edit_mask";
/// The engine feature for `reference_paths` on an edit request.
pub(crate) const EDIT_REFERENCES_FEATURE: &str = "edit_references";
/// The engine feature for `user_loras` on an edit request.
pub(crate) const EDIT_USER_LORAS_FEATURE: &str = crate::editing::EDIT_USER_LORAS_FEATURE;

const EDIT_PLACEMENT_FEATURE: &str = "edit_placement";
const EDIT_EXPERT_FEATURE: &str = "edit_expert";
const EDIT_PLACEMENT_UNSUPPORTED: &str = "This engine does not support choosing where the text encoder or VAE run. Update LocalSR or leave them on Auto.";
const EDIT_EXPERT_UNSUPPORTED: &str = "This engine does not support edit memory or size overrides. Update LocalSR or leave them on automatic.";
const EDIT_EXPAND_UNSUPPORTED: &str = "This engine cannot expand photos. Update LocalSR.";
const EDIT_MASK_UNSUPPORTED: &str = "This engine cannot run a masked edit. Update LocalSR.";
const EDIT_REFERENCES_UNSUPPORTED: &str =
    "This engine cannot use reference images. Update LocalSR.";
const EDIT_USER_LORAS_UNSUPPORTED: &str = "This engine cannot load user LoRAs. Update LocalSR.";

#[derive(Clone, Debug, serde::Serialize, PartialEq, Eq)]
pub struct AddEditReferencesResult {
    pub added: usize,
    pub skipped: usize,
}

fn resolve_edit_reference_paths(
    state: &AppState,
    reference_ids: &[String],
    model: &crate::editing::EditModel,
) -> AppResult<Vec<(PathBuf, fs::File)>> {
    if reference_ids.is_empty() {
        return Ok(Vec::new());
    }
    if !lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == EDIT_REFERENCES_FEATURE))
    {
        return Err(AppError::Validation(EDIT_REFERENCES_UNSUPPORTED.into()));
    }
    let limit = crate::editing::model_reference_limit(model);
    if reference_ids.len() > limit {
        let message = if limit == 0 {
            "This model takes no references. Remove them first.".to_string()
        } else {
            let phrase = if limit == 1 {
                "1 reference".to_string()
            } else {
                format!("{limit} references")
            };
            format!("This model takes {phrase}. Remove one first.")
        };
        return Err(AppError::Validation(message));
    }
    let refs = lock(&state.edit_references)?;
    let mut paths = Vec::with_capacity(reference_ids.len());
    for (index, id) in reference_ids.iter().enumerate() {
        let Some(entry) = refs.iter().find(|entry| &entry.id == id) else {
            return Err(AppError::Validation(
                "A chosen reference image is no longer available. Add it again.".into(),
            ));
        };
        if entry.status == "failed" {
            return Err(AppError::Validation(format!(
                "Image {} could not be read. Remove it first.",
                index + 2
            )));
        }
        if entry.status != "ready" {
            return Err(AppError::Validation("A reference is still loading.".into()));
        }
        let (path, file) =
            crate::reference_copies::open_original(Path::new(&entry.path)).map_err(|error| {
                if error.kind() == std::io::ErrorKind::NotFound {
                    AppError::Validation(format!(
                        "{} is no longer where it was. Remove it or add it again.",
                        entry.name
                    ))
                } else {
                    AppError::Validation(format!(
                        "Could not copy the reference {}: {error}",
                        entry.name
                    ))
                }
            })?;
        state.grants.check_resolved_media_input(&path)?;
        paths.push((path, file));
    }
    Ok(paths)
}

pub(crate) fn add_edit_references_checked(
    state: &AppState,
    paths: Vec<String>,
) -> AppResult<(AddEditReferencesResult, Vec<String>)> {
    crate::updates::ensure_not_installing(state)?;
    // References change while a queue runs (EQ H-3): a queued edit reads its own copies.
    if paths.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation(
            "too many media files were selected".into(),
        ));
    }
    let normalized = normalize_media_paths_checked(paths, &state.grants)?;
    if !normalized.is_empty() && normalized.iter().all(|(_, kind)| *kind != "image") {
        return Err(AppError::Validation(
            "Reference images must be photos.".into(),
        ));
    }
    let max_refs = crate::editing::max_catalog_references();
    let mut refs = lock(&state.edit_references)?;
    let mut added = 0;
    let mut skipped = 0;
    let mut granted = Vec::new();
    let mut to_probe = Vec::new();
    for (path, kind) in normalized {
        if kind != "image" {
            skipped += 1;
            continue;
        }
        let encoded = path.to_string_lossy().into_owned();
        if refs.iter().any(|existing| existing.path == encoded) || refs.len() >= max_refs {
            skipped += 1;
            continue;
        }
        let name = path
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("Reference")
            .to_owned();
        refs.push(crate::editing::StoredEditReference {
            id: Uuid::new_v4().to_string(),
            path: encoded.clone(),
            name,
            width: 0,
            height: 0,
            preview_data_url: String::new(),
            status: "pending".into(),
            error: String::new(),
        });
        granted.push(path);
        to_probe.push(encoded);
        added += 1;
    }
    state.grants.grant_media_files(&granted);
    Ok((AddEditReferencesResult { added, skipped }, to_probe))
}

pub(crate) fn remove_edit_references_checked(state: &AppState, ids: &[String]) -> AppResult<()> {
    if ids.is_empty() {
        return Ok(());
    }
    let id_set: HashSet<&str> = ids.iter().map(String::as_str).collect();
    let mut stale = Vec::new();
    {
        let mut refs = lock(&state.edit_references)?;
        refs.retain(|entry| {
            if id_set.contains(entry.id.as_str()) {
                if !entry.preview_data_url.is_empty() {
                    stale.push(entry.preview_data_url.clone());
                }
                false
            } else {
                true
            }
        });
    }
    crate::worker::cleanup_stale_previews(state, stale)?;
    Ok(())
}

#[tauri::command]
pub fn add_edit_references(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    paths: Vec<String>,
) -> AppResult<AddEditReferencesResult> {
    let (result, to_probe) = add_edit_references_checked(&state, paths)?;
    for encoded in to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
    }
    emit_state_changed(&app);
    Ok(result)
}

#[tauri::command]
pub fn remove_edit_references(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    ids: Vec<String>,
) -> AppResult<()> {
    remove_edit_references_checked(&state, &ids)?;
    emit_state_changed(&app);
    Ok(())
}

fn photo_dialog_extensions() -> Vec<&'static str> {
    IMAGE_EXTENSIONS
        .iter()
        .chain(SYSTEM_IMAGE_EXTENSIONS.iter())
        .copied()
        .collect()
}

#[tauri::command]
pub async fn choose_edit_references(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<()> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(());
    };
    let extensions = photo_dialog_extensions();
    let strings = state.native_strings_snapshot();
    let dialog = app
        .dialog()
        .file()
        .set_title(strings.get(
            "native.dialog.addReferenceImagesTitle",
            "Add reference images",
        ))
        .add_filter(
            strings.get("native.dialog.photosFilter", "Photos"),
            &extensions,
        );
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_files())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(());
    };
    let mut paths = Vec::with_capacity(picked.len());
    for entry in picked {
        paths.push(
            entry.into_path().map_err(|error| {
                AppError::Validation(format!("that is not a file path: {error}"))
            })?,
        );
    }
    state.grants.grant_media_files(&paths);
    let encoded: Vec<String> = paths
        .into_iter()
        .map(|path| path.to_string_lossy().into_owned())
        .collect();
    let (_, to_probe) = add_edit_references_checked(&state, encoded)?;
    for path in to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &path));
    }
    emit_state_changed(&app);
    Ok(())
}

fn edit_run_is_active(state: &AppState) -> bool {
    lock(&state.runtime).is_ok_and(|runtime| {
        !runtime.active_job_id.is_empty() || !runtime.active_batch_job_ids.is_empty()
    })
}

fn clamp_lora_weight(weight: f64) -> AppResult<f64> {
    if !weight.is_finite()
        || !(crate::editing::MIN_USER_LORA_WEIGHT..=crate::editing::MAX_USER_LORA_WEIGHT)
            .contains(&weight)
    {
        return Err(AppError::Validation(
            "LoRA strength must be between 0 and 2.".into(),
        ));
    }
    Ok((weight * 100.0).round() / 100.0)
}

fn resolve_edit_user_loras(
    state: &AppState,
    requested: &[crate::editing::StartEditLoraInput],
    model: &crate::editing::EditModel,
) -> AppResult<Vec<(crate::protocol::EditLoraSpec, u64)>> {
    if requested.is_empty() {
        return Ok(Vec::new());
    }
    if !lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == EDIT_USER_LORAS_FEATURE))
    {
        return Err(AppError::Validation(EDIT_USER_LORAS_UNSUPPORTED.into()));
    }
    if model.runtime.as_deref() == Some("kandinsky5_i2i") {
        return Err(AppError::Validation(
            "LoRAs are unavailable for this model.".into(),
        ));
    }
    if requested.len() > crate::editing::MAX_USER_LORAS {
        return Err(AppError::Validation(format!(
            "You can add up to {} LoRAs.",
            crate::editing::MAX_USER_LORAS
        )));
    }
    let stored = lock(&state.edit_user_loras)?;
    let mut seen = HashSet::new();
    let mut out = Vec::with_capacity(requested.len());
    for item in requested {
        let weight = clamp_lora_weight(item.weight)?;
        let Some(entry) = stored.iter().find(|candidate| candidate.id == item.id) else {
            return Err(AppError::Validation(
                "A chosen LoRA is no longer available. Add it again.".into(),
            ));
        };
        let resolved = state.grants.check_model_file(&entry.canonical_path)?;
        if !seen.insert(resolved.clone()) {
            return Err(AppError::Validation(format!(
                "{} is already added.",
                entry.name
            )));
        }
        let Ok(mut file) = fs::File::open(&resolved) else {
            return Err(AppError::Validation(format!(
                "Can\u{2019}t find {}. Remove it and add it again.",
                entry.name
            )));
        };
        let Ok(meta) = file.metadata() else {
            return Err(AppError::Validation(format!(
                "Can\u{2019}t read {}.",
                entry.name
            )));
        };
        if !meta.is_file() || meta.len() == 0 || !is_readable_safetensors(&mut file, meta.len()) {
            return Err(AppError::Validation(format!(
                "{} isn\u{2019}t a valid LoRA.",
                entry.name
            )));
        }
        out.push((
            crate::protocol::EditLoraSpec {
                path: resolved.to_string_lossy().into_owned(),
                weight,
            },
            meta.len(),
        ));
    }
    Ok(out)
}

pub(crate) fn add_edit_user_loras_checked(
    state: &AppState,
    paths: Vec<PathBuf>,
) -> AppResult<crate::editing::AddEditUserLorasResult> {
    crate::updates::ensure_not_installing(state)?;
    if edit_run_is_active(state) {
        return Err(AppError::Validation(
            "Wait for the active edit to finish before changing LoRAs.".into(),
        ));
    }
    let mut stored = lock(&state.edit_user_loras)?;
    let mut added = Vec::new();
    let mut errors = Vec::new();
    for path in paths {
        let name = path
            .file_name()
            .and_then(|value| value.to_str())
            .filter(|value| !value.is_empty())
            .unwrap_or("LoRA")
            .to_owned();
        if stored.len() >= crate::editing::MAX_USER_LORAS {
            errors.push(crate::editing::EditUserLoraError {
                code: "over_limit".into(),
                name,
            });
            continue;
        }
        let has_ext = path
            .extension()
            .and_then(|ext| ext.to_str())
            .is_some_and(|ext| ext.eq_ignore_ascii_case("safetensors"));
        if !has_ext {
            errors.push(crate::editing::EditUserLoraError {
                code: "wrong_extension".into(),
                name,
            });
            continue;
        }
        let Ok(canonical) = fs::canonicalize(&path) else {
            errors.push(crate::editing::EditUserLoraError {
                code: "missing".into(),
                name,
            });
            continue;
        };
        if !canonical
            .extension()
            .and_then(|ext| ext.to_str())
            .is_some_and(|ext| ext.eq_ignore_ascii_case("safetensors"))
        {
            errors.push(crate::editing::EditUserLoraError {
                code: "wrong_extension".into(),
                name,
            });
            continue;
        }
        if stored
            .iter()
            .any(|existing| existing.canonical_path == canonical)
        {
            errors.push(crate::editing::EditUserLoraError {
                code: "duplicate".into(),
                name,
            });
            continue;
        }
        let Ok(mut file) = fs::File::open(&canonical) else {
            errors.push(crate::editing::EditUserLoraError {
                code: "unreadable".into(),
                name,
            });
            continue;
        };
        let Ok(meta) = file.metadata() else {
            errors.push(crate::editing::EditUserLoraError {
                code: "unreadable".into(),
                name,
            });
            continue;
        };
        if !meta.is_file() {
            errors.push(crate::editing::EditUserLoraError {
                code: "unreadable".into(),
                name,
            });
            continue;
        }
        let size_bytes = meta.len();
        if size_bytes == 0 || !is_readable_safetensors(&mut file, size_bytes) {
            errors.push(crate::editing::EditUserLoraError {
                code: "invalid".into(),
                name,
            });
            continue;
        }
        state.grants.grant_model_file(&canonical);
        let entry = crate::editing::StoredEditUserLora {
            id: Uuid::new_v4().to_string(),
            path: canonical.to_string_lossy().into_owned(),
            canonical_path: canonical,
            name,
            size_bytes,
            weight: 1.0,
        };
        added.push(entry.to_public());
        stored.push(entry);
    }
    Ok(crate::editing::AddEditUserLorasResult { added, errors })
}

pub(crate) fn remove_edit_user_lora_checked(state: &AppState, id: &str) -> AppResult<()> {
    if edit_run_is_active(state) {
        return Err(AppError::Validation(
            "Wait for the active edit to finish before changing LoRAs.".into(),
        ));
    }
    let mut stored = lock(&state.edit_user_loras)?;
    stored.retain(|entry| entry.id != id);
    Ok(())
}

pub(crate) fn set_edit_user_lora_weight_checked(
    state: &AppState,
    id: &str,
    weight: f64,
) -> AppResult<()> {
    if edit_run_is_active(state) {
        return Err(AppError::Validation(
            "Wait for the active edit to finish before changing LoRAs.".into(),
        ));
    }
    let clamped = clamp_lora_weight(weight)?;
    let mut stored = lock(&state.edit_user_loras)?;
    if let Some(entry) = stored.iter_mut().find(|entry| entry.id == id) {
        entry.weight = clamped;
    }
    Ok(())
}

#[tauri::command]
pub async fn choose_edit_user_loras(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<crate::editing::AddEditUserLorasResult> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(crate::editing::AddEditUserLorasResult {
            added: Vec::new(),
            errors: Vec::new(),
        });
    };
    let strings = state.native_strings_snapshot();
    let dialog = app
        .dialog()
        .file()
        .set_title(strings.get("native.dialog.addLorasTitle", "Add LoRAs"))
        .add_filter(
            strings.get("native.dialog.loraWeightsFilter", "LoRA weights"),
            &["safetensors"],
        );
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_files())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(crate::editing::AddEditUserLorasResult {
            added: Vec::new(),
            errors: Vec::new(),
        });
    };
    let mut paths = Vec::with_capacity(picked.len());
    for entry in picked {
        paths.push(
            entry.into_path().map_err(|error| {
                AppError::Validation(format!("that is not a file path: {error}"))
            })?,
        );
    }
    let state_arc = state.inner().clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        add_edit_user_loras_checked(&state_arc, paths)
    })
    .await
    .map_err(|error| AppError::Config(format!("could not read LoRA files: {error}")))??;
    if !result.added.is_empty() {
        emit_state_changed(&app);
    }
    Ok(result)
}

#[tauri::command]
pub fn remove_edit_user_lora(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    id: String,
) -> AppResult<()> {
    remove_edit_user_lora_checked(&state, &id)?;
    emit_state_changed(&app);
    Ok(())
}

#[tauri::command]
pub fn set_edit_user_lora_weight(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    id: String,
    weight: f64,
) -> AppResult<()> {
    set_edit_user_lora_weight_checked(&state, &id, weight)?;
    emit_state_changed(&app);
    Ok(())
}

fn validate_edit_placement_engine(
    input: &crate::editing::StartEditInput,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    let uses_override = input.edit_text_encoder != "auto" || input.edit_vae != "auto";
    if uses_override
        && !engine.is_some_and(|engine| engine.features.iter().any(|f| f == EDIT_PLACEMENT_FEATURE))
    {
        return Err(AppError::Validation(EDIT_PLACEMENT_UNSUPPORTED.into()));
    }
    Ok(())
}

fn validate_edit_expert(
    device: &crate::types::DeviceInfo,
    vram_limit_mb: u64,
    allow_any_size: bool,
    allow_over_minimum: bool,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if vram_limit_mb != 0 {
        if vram_limit_mb < 1024 {
            return Err(AppError::Validation(
                "Edit VRAM limit must be 0 (automatic) or at least 1024 MiB.".into(),
            ));
        }
        let total_vram_mb = device.total_memory / (1024 * 1024);
        if total_vram_mb > 0 && vram_limit_mb > total_vram_mb {
            return Err(AppError::Validation(format!(
                "Edit VRAM limit ({vram_limit_mb} MiB) exceeds this device's memory ({total_vram_mb} MiB)."
            )));
        }
    }
    if (vram_limit_mb != 0 || allow_any_size || allow_over_minimum)
        && !engine.is_some_and(|engine| engine.features.iter().any(|f| f == EDIT_EXPERT_FEATURE))
    {
        return Err(AppError::Validation(EDIT_EXPERT_UNSUPPORTED.into()));
    }
    Ok(())
}

/// The editing program to run: the one the host found at start-up or one the user
/// picked in the host's own file dialog. The web view may repeat such a path but
/// cannot name another.
fn edit_runtime(state: &AppState, requested: &str) -> AppResult<PathBuf> {
    let missing = || AppError::Validation("Choose the native editing runtime.".into());
    let found = lock(&state.edit_runtime)?.clone();
    let found = if found.is_empty() {
        None
    } else {
        fs::canonicalize(found).ok().filter(|path| path.is_file())
    };
    if requested.is_empty() {
        return found.ok_or_else(missing);
    }
    let requested_real = fs::canonicalize(requested)
        .ok()
        .filter(|path| path.is_file());
    match requested_real {
        Some(real) if found.as_ref() == Some(&real) || state.edit_programs.check(requested).is_ok() => {
            Ok(real)
        }
        _ => Err(AppError::Validation(
            "Only an editing runtime LocalSR found itself or that you chose in its file dialog can be used.".into(),
        )),
    }
}

async fn snapshot_async(state: Arc<AppState>) -> AppResult<AppSnapshot> {
    tauri::async_runtime::spawn_blocking(move || state.snapshot())
        .await
        .map_err(|error| AppError::Config(format!("Could not read snapshot: {error}")))?
}

#[tauri::command]
pub async fn bootstrap(state: State<'_, Arc<AppState>>) -> AppResult<AppSnapshot> {
    snapshot_async(Arc::clone(&state)).await
}

#[tauri::command]
pub async fn get_snapshot(state: State<'_, Arc<AppState>>) -> AppResult<AppSnapshot> {
    snapshot_async(Arc::clone(&state)).await
}

/// The window's state as changes since a revision it holds (0 for none): only the parts and
/// the media and job items that differ cross to the window (`snapshot_changes.rs`).
#[tauri::command]
pub async fn get_snapshot_changes(
    state: State<'_, Arc<AppState>>,
    since: u64,
) -> AppResult<crate::snapshot_changes::SnapshotChanges> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        // One answer at a time, so revisions follow the order of the states they describe.
        let mut ledger = lock(&state.snapshot_ledger)?;
        let snapshot = state.snapshot()?;
        ledger.changes(&snapshot, since)
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not read snapshot: {error}")))?
}

#[tauri::command]
pub fn take_launch_intents(state: State<'_, Arc<AppState>>) -> AppResult<Vec<LaunchIntent>> {
    Ok(std::mem::take(&mut *lock(&state.launch_intents)?))
}

#[derive(serde::Serialize)]
pub struct FolderScan {
    pub paths: Vec<String>,
    pub results_left_out: usize,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub queue_running: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub output_directory: Option<PathBuf>,
}

#[derive(serde::Serialize)]
#[serde(untagged)]
pub enum FolderScanReply {
    Paths(Vec<String>),
    Details(FolderScan),
}

#[tauri::command]
pub fn scan_media_folder(
    state: State<'_, Arc<AppState>>,
    path: String,
    with_details: Option<bool>,
) -> AppResult<FolderScanReply> {
    let result = scan_media_folder_details(&state, &path)?;
    Ok(if with_details == Some(true) {
        FolderScanReply::Details(result)
    } else {
        FolderScanReply::Paths(result.paths)
    })
}

#[cfg(test)]
pub(crate) fn scan_media_folder_checked(state: &AppState, path: &str) -> AppResult<Vec<String>> {
    Ok(scan_media_folder_details(state, path)?.paths)
}

fn scan_media_folder_details(state: &AppState, path: &str) -> AppResult<FolderScan> {
    use crate::types::OutputLocation;

    state.grants.check_media_folder(Path::new(path))?;
    let directory = canonical_directory(path)?;
    let mode = lock(&state.settings)?.output_location.unwrap_or_default();
    let (results, queue_running) = {
        let database = lock(&state.database)?;
        (
            if mode == OutputLocation::Beside {
                database.completed_output_paths()?
            } else {
                HashSet::new()
            },
            database.has_inflight_jobs()?,
        )
    };
    let mut paths = Vec::new();
    let mut results_left_out = 0;
    for entry in fs::read_dir(&directory)? {
        let path = entry?.path();
        // A name that is not valid text cannot be sent to the window and back.
        let Some(text) = path.to_str() else {
            continue;
        };
        if path.is_file() && media_kind(&path).is_some() {
            if let Ok(source) = state.grants.check_media_input(&path) {
                if results.contains(source.to_string_lossy().as_ref()) {
                    results_left_out += 1;
                } else if paths.len() < MAX_MEDIA_ITEMS {
                    paths.push(text.to_owned());
                }
            }
        }
    }
    paths.sort_by_key(|path| path.to_lowercase());
    Ok(FolderScan {
        paths,
        results_left_out,
        queue_running,
        output_directory: (mode == OutputLocation::Folder && !queue_running)
            .then(|| directory.join("LocalSR Results")),
    })
}

const FOLDER_SEQUENCE_MIN_FRAMES: usize = 8;

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
#[serde(untagged)]
pub enum AddFolderReply {
    Question {
        question: &'static str,
        count: usize,
        first: String,
        last: String,
        folder: String,
    },
    Added(AddFolderAdded),
}

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub struct AddFolderAdded {
    pub media_ids: Vec<String>,
    pub mode: String,
    pub results_left_out: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub output_directory: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct DetectedSequence {
    pub count: usize,
    pub first: String,
    pub last: String,
    pub first_frame_path: PathBuf,
    pub single_numbered_group: bool,
}

fn numbered_sequence_key(path: &Path) -> Option<((String, String), u64, String)> {
    let ext = path.extension()?.to_str()?.to_ascii_lowercase();
    if !matches!(ext.as_str(), "png" | "tif" | "tiff") {
        return None;
    }
    let stem = path.file_stem()?.to_str()?;
    let digit_start = stem
        .bytes()
        .rposition(|b| !b.is_ascii_digit())
        .map_or(0, |idx| idx + 1);
    if digit_start >= stem.len() {
        return None;
    }
    let prefix = stem[..digit_start].to_owned();
    let digits = &stem[digit_start..];
    let number: u64 = digits.parse().ok()?;
    let name = path.file_name()?.to_str()?.to_owned();
    Some(((prefix, ext), number, name))
}

fn read_png_dimensions(header: &[u8]) -> Option<(u32, u32)> {
    if header.len() < 24 || &header[0..8] != b"\x89PNG\r\n\x1a\n" || &header[12..16] != b"IHDR" {
        return None;
    }
    let w = u32::from_be_bytes([header[16], header[17], header[18], header[19]]);
    let h = u32::from_be_bytes([header[20], header[21], header[22], header[23]]);
    (w > 0 && h > 0).then_some((w, h))
}

fn read_tiff_dimensions(path: &Path) -> Option<(u32, u32)> {
    use std::io::{Read, Seek, SeekFrom};

    let mut file = fs::File::open(path).ok()?;
    let mut header = [0u8; 8];
    file.read_exact(&mut header).ok()?;
    let little = match &header[0..2] {
        b"II" => true,
        b"MM" => false,
        _ => return None,
    };
    let read_u16 = |b: &[u8]| -> u16 {
        if little {
            u16::from_le_bytes([b[0], b[1]])
        } else {
            u16::from_be_bytes([b[0], b[1]])
        }
    };
    let read_u32 = |b: &[u8]| -> u32 {
        if little {
            u32::from_le_bytes([b[0], b[1], b[2], b[3]])
        } else {
            u32::from_be_bytes([b[0], b[1], b[2], b[3]])
        }
    };
    let magic = read_u16(&header[2..4]);
    if magic != 42 {
        return None;
    }
    let ifd_offset = u64::from(read_u32(&header[4..8]));
    file.seek(SeekFrom::Start(ifd_offset)).ok()?;
    let mut count_buf = [0u8; 2];
    file.read_exact(&mut count_buf).ok()?;
    let entry_count = usize::from(read_u16(&count_buf)).min(256);
    let mut width = None;
    let mut height = None;
    let mut entry = [0u8; 12];
    for _ in 0..entry_count {
        file.read_exact(&mut entry).ok()?;
        let tag = read_u16(&entry[0..2]);
        let field_type = read_u16(&entry[2..4]);
        let value = match field_type {
            3 => u32::from(read_u16(&entry[8..10])),
            4 => read_u32(&entry[8..12]),
            _ => continue,
        };
        match tag {
            256 => width = Some(value),
            257 => height = Some(value),
            _ => {}
        }
        if let (Some(w), Some(h)) = (width, height) {
            return (w > 0 && h > 0).then_some((w, h));
        }
    }
    None
}

fn image_frame_dimensions(path: &Path) -> Option<(u32, u32)> {
    use std::io::Read;

    let ext = path.extension()?.to_str()?.to_ascii_lowercase();
    if ext == "png" {
        let mut file = fs::File::open(path).ok()?;
        let mut header = [0u8; 24];
        file.read_exact(&mut header).ok()?;
        read_png_dimensions(&header)
    } else if matches!(ext.as_str(), "tif" | "tiff") {
        read_tiff_dimensions(path)
    } else {
        None
    }
}

/// Detect >= 8 consecutive same-size numbered PNG/TIFF frames in `directory` (C17 / W-21).
pub(crate) fn detect_folder_sequence(directory: &Path) -> Option<DetectedSequence> {
    type SequenceFrames = Vec<(u64, String, PathBuf)>;
    let mut groups: std::collections::BTreeMap<(String, String), SequenceFrames> =
        std::collections::BTreeMap::new();
    for entry in fs::read_dir(directory).ok()? {
        let Ok(entry) = entry else { continue };
        let path = entry.path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() || !meta.is_file() {
            continue;
        }
        if let Some((group, number, name)) = numbered_sequence_key(&path) {
            groups.entry(group).or_default().push((number, name, path));
        }
    }
    let total_groups = groups.len();
    let mut best: Option<DetectedSequence> = None;
    for (_, mut frames) in groups {
        if frames.len() < FOLDER_SEQUENCE_MIN_FRAMES {
            continue;
        }
        frames.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
        let consecutive = frames.windows(2).all(|pair| pair[1].0 == pair[0].0 + 1);
        if !consecutive {
            continue;
        }
        let Some(first_dims) = image_frame_dimensions(&frames[0].2) else {
            continue;
        };
        let same_size = frames
            .iter()
            .skip(1)
            .all(|(_, _, path)| image_frame_dimensions(path) == Some(first_dims));
        if !same_size {
            continue;
        }
        let candidate = DetectedSequence {
            count: frames.len(),
            first: frames[0].1.clone(),
            last: frames[frames.len() - 1].1.clone(),
            first_frame_path: frames[0].2.clone(),
            single_numbered_group: total_groups == 1,
        };
        if best
            .as_ref()
            .is_none_or(|prev| candidate.count > prev.count)
        {
            best = Some(candidate);
        }
    }
    best
}

pub(crate) fn add_folder_checked(
    state: &AppState,
    folder: &str,
    replace: bool,
) -> AppResult<(AddFolderReply, Vec<String>)> {
    crate::updates::ensure_not_installing(state)?;
    let folder_path = Path::new(folder);
    if let Err(error) = state.grants.check_media_folder(folder_path) {
        if state
            .grants
            .check_media_input(folder_path)
            .is_ok_and(|canonical| canonical.is_file())
        {
            return Err(AppError::Validation(
                "selected path is not a directory".into(),
            ));
        }
        return Err(error);
    }
    let directory = canonical_directory(folder)?;
    let folder_frames = lock(&state.settings)?.folder_frames.clone();
    if folder_frames != "photos" {
        if let Some(seq) = detect_folder_sequence(&directory) {
            if folder_frames == "ask" {
                return Ok((
                    AddFolderReply::Question {
                        question: "sequence",
                        count: seq.count,
                        first: seq.first,
                        last: seq.last,
                        folder: directory.to_string_lossy().into_owned(),
                    },
                    Vec::new(),
                ));
            }
            let (added, to_probe) =
                add_folder_as_checked(state, folder, "sequence", false, replace)?;
            return Ok((AddFolderReply::Added(added), to_probe));
        }
    }
    let (added, to_probe) = add_folder_as_checked(state, folder, "photos", false, replace)?;
    Ok((AddFolderReply::Added(added), to_probe))
}

pub(crate) fn add_folder_as_checked(
    state: &AppState,
    folder: &str,
    mode: &str,
    remember: bool,
    replace: bool,
) -> AppResult<(AddFolderAdded, Vec<String>)> {
    crate::updates::ensure_not_installing(state)?;
    if !matches!(mode, "sequence" | "photos") {
        return Err(AppError::Validation(
            "Folder mode must be 'sequence' or 'photos'.".into(),
        ));
    }
    state.grants.check_media_folder(Path::new(folder))?;
    let directory = canonical_directory(folder)?;
    if remember {
        apply_preference(state, "folder_frames", &Value::String(mode.to_owned()))?;
    }
    if mode == "sequence" {
        let target = match detect_folder_sequence(&directory) {
            Some(seq) if !seq.single_numbered_group => seq.first_frame_path,
            _ => directory,
        };
        let (id, encoded) = insert_image_sequence_for_folder(state, &target)?;
        return Ok((
            AddFolderAdded {
                media_ids: vec![id],
                mode: "sequence".into(),
                results_left_out: 0,
                output_directory: None,
            },
            vec![encoded],
        ));
    }
    let scan = scan_media_folder_details(state, folder)?;
    let (to_probe, media_ids) = add_media_with_ids(state, scan.paths, replace, false)?;
    Ok((
        AddFolderAdded {
            media_ids,
            mode: "photos".into(),
            results_left_out: scan.results_left_out,
            output_directory: scan
                .output_directory
                .map(|path| path.to_string_lossy().into_owned()),
        },
        to_probe,
    ))
}

/// Add a granted folder, returning `{ question: 'sequence', count, first, last, folder }` when
/// >= 8 consecutive same-size numbered frames are found and `folder_frames == 'ask'` (C17).
#[tauri::command]
pub fn add_folder(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    folder: String,
    replace: Option<bool>,
) -> AppResult<AddFolderReply> {
    let _scheduler = lock(&state.scheduler)?;
    let (reply, to_probe) = add_folder_checked(&state, &folder, replace.unwrap_or(false))?;
    for encoded in to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
    }
    if matches!(reply, AddFolderReply::Added(_)) {
        emit_state_changed(&app);
    }
    Ok(reply)
}

/// Add a granted folder explicitly as `'sequence'` or `'photos'`, optionally saving the choice (C17).
#[tauri::command]
pub fn add_folder_as(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    folder: String,
    mode: String,
    remember: bool,
    replace: Option<bool>,
) -> AppResult<AddFolderAdded> {
    let _scheduler = lock(&state.scheduler)?;
    let (added, to_probe) =
        add_folder_as_checked(&state, &folder, &mode, remember, replace.unwrap_or(false))?;
    for encoded in to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
    }
    emit_state_changed(&app);
    Ok(added)
}

#[tauri::command]
pub fn add_media(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    paths: Vec<String>,
    replace: bool,
) -> AppResult<AddMediaReply> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    let (reply, to_probe) = add_media_reply_checked(&state, paths, replace)?;
    for encoded in to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
    }
    emit_state_changed(&app);
    Ok(reply)
}

/// Adds the files of a trusted request file: photos that are regular files, nothing else (no
/// video, no folder). When `launch_id` is supplied, verifies every path against the pre-resolved
/// source approved at launch intake (never re-resolving a retargeted symlink) and binds the
/// admitted media IDs directly to the launch's approved output destinations.
#[tauri::command]
pub fn add_request_media(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    paths: Vec<String>,
    launch_id: Option<String>,
) -> AppResult<Vec<String>> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    let (to_probe, ids) = add_request_media_checked(&state, paths, launch_id.as_deref())?;
    for encoded in to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
    }
    emit_state_changed(&app);
    Ok(ids)
}

pub(crate) fn add_request_media_checked(
    state: &AppState,
    paths: Vec<String>,
    launch_id: Option<&str>,
) -> AppResult<(Vec<String>, Vec<String>)> {
    let (to_probe, ids) = if let Some(lid) = launch_id {
        let mut verified_with_id: Vec<(PathBuf, crate::verified_dir::FileIdentity)> =
            Vec::with_capacity(paths.len());
        let mut fallback_paths: Vec<String> = Vec::new();
        for raw in paths {
            let Some((approved_canonical, expected_id)) =
                state.run_outputs.approved_source(lid, &raw)
            else {
                return Err(AppError::Validation(
                    "The requested photo does not match the file approved for this plugin launch."
                        .into(),
                ));
            };
            if let Some(expected_id) = expected_id {
                let approved_path = Path::new(&approved_canonical);
                let Some(parent) = approved_path.parent() else {
                    return Err(AppError::Validation(
                        "The photo approved for this plugin launch is no longer available as a plain local file."
                            .into(),
                    ));
                };
                let Some(file_name) = approved_path.file_name().and_then(|name| name.to_str())
                else {
                    return Err(AppError::Validation(
                        "The photo approved for this plugin launch is no longer available as a plain local file."
                            .into(),
                    ));
                };
                let parent_dir = crate::verified_dir::VerifiedDirHandle::open_existing(parent)
                    .map_err(|_| {
                        AppError::Validation(
                            "The photo approved for this plugin launch is no longer available as a plain local file."
                                .into(),
                        )
                    })?;
                let (file, live_id, _meta) = parent_dir
                    .open_regular_file_ro(file_name, false)
                    .map_err(|_| {
                        AppError::Validation(
                            "The photo approved for this plugin launch is no longer available as a plain local file."
                                .into(),
                        )
                    })?;
                if live_id != expected_id {
                    return Err(AppError::Validation(
                        "The photo changed after this plugin launch arrived; start it again from the plugin."
                            .into(),
                    ));
                }
                let canonical = parent_dir
                    .canonical_path_of_open_file(file_name, &file)
                    .map_err(|_| {
                        AppError::Validation(
                            "The photo approved for this plugin launch is no longer available as a plain local file."
                                .into(),
                        )
                    })?;
                if !crate::grants::is_local_volume(&canonical)
                    || media_kind(&canonical) != Some("image")
                {
                    return Err(AppError::Validation(format!(
                        "A request file can only add photos: {raw} is not one."
                    )));
                }
                verified_with_id.push((canonical, live_id));
            } else {
                fallback_paths.push(approved_canonical);
            }
        }
        if fallback_paths.is_empty() {
            insert_verified_request_media(state, verified_with_id)?
        } else {
            let mut combined = verified_with_id
                .into_iter()
                .map(|(path, _)| path.to_string_lossy().into_owned())
                .collect::<Vec<_>>();
            combined.extend(fallback_paths);
            add_media_with_ids(state, combined, false, true)?
        }
    } else {
        add_media_with_ids(state, paths, false, true)?
    };
    if let Some(lid) = launch_id {
        let database = lock(&state.database)?;
        for id in &ids {
            if let Some(media) = database.get_media(id)? {
                state.run_outputs.bind_media(lid, id, &media.path);
            }
        }
    }
    Ok((to_probe, ids))
}

/// Explicitly approve an unsigned `.localsr-run` request after user confirmation: validates
/// volume locality and plain regular photo files through open verified handles, pins each
/// file's identity for media probing and job execution without re-resolving pathnames, and
/// grants ONLY those verified files.
#[tauri::command]
pub fn approve_untrusted_launch_request(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    request_id: String,
) -> AppResult<Vec<String>> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    let (to_probe, ids) = approve_untrusted_launch_request_checked(&state, &request_id)?;
    for encoded in to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
    }
    emit_state_changed(&app);
    Ok(ids)
}

pub(crate) fn approve_untrusted_launch_request_checked(
    state: &AppState,
    request_id: &str,
) -> AppResult<(Vec<String>, Vec<String>)> {
    let candidates = {
        let mut pending = lock(&state.pending_untrusted_requests)?;
        pending.remove(request_id).map(|(files, _)| files)
    }
    .ok_or_else(|| {
        AppError::Validation("This unsigned request has already been handled or expired.".into())
    })?;
    let mut verified_files: Vec<(PathBuf, crate::verified_dir::FileIdentity)> = Vec::new();
    for raw in candidates {
        if crate::launch::has_parent_traversal(&raw) || !crate::launch::plain_path(&raw) {
            continue;
        }
        let path = Path::new(&raw);
        if !crate::grants::is_local_volume(path) {
            continue;
        }
        let Some(parent) = path.parent() else {
            continue;
        };
        let Some(file_name) = path.file_name().and_then(|name| name.to_str()) else {
            continue;
        };
        // Pin the verified non-symlink parent directory handle and open the candidate file
        // strictly relative to it, deriving its canonical path and identity from the open handle
        // so neither granting nor admission re-resolves the pathname on disk.
        let Ok(parent_dir) = crate::verified_dir::VerifiedDirHandle::open_existing(parent) else {
            continue;
        };
        let Ok((file, file_id, _meta)) = parent_dir.open_regular_file_ro(file_name, false) else {
            continue;
        };
        let Ok(verified_path) = parent_dir.canonical_path_of_open_file(file_name, &file) else {
            continue;
        };
        if !crate::grants::is_local_volume(&verified_path)
            || media_kind(&verified_path) != Some("image")
        {
            continue;
        }
        if verified_path.to_str().is_some() {
            verified_files.push((verified_path, file_id));
        }
    }
    if verified_files.is_empty() {
        return Err(AppError::Validation(
            "None of the local photos named in this request file could be opened.".into(),
        ));
    }
    insert_verified_request_media(state, verified_files)
}

/// Admit already-opened, identity-verified request photos directly into grants, the verified
/// identity map (consumed by `media_probe_request` and job dispatch), and the queue database
/// without calling `fs::canonicalize` or `grants::resolve_path` on pathnames again.
fn insert_verified_request_media(
    state: &AppState,
    verified: Vec<(PathBuf, crate::verified_dir::FileIdentity)>,
) -> AppResult<(Vec<String>, Vec<String>)> {
    crate::updates::ensure_not_installing(state)?;
    if verified.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation(
            "too many media files were selected".into(),
        ));
    }
    if lock(&state.database)?.has_inflight_jobs()? {
        let database = lock(&state.database)?;
        let mut seen = HashSet::new();
        let mut ids = Vec::with_capacity(verified.len());
        for (canonical_path, _) in &verified {
            if !seen.insert(canonical_path.clone()) {
                continue;
            }
            let encoded = canonical_path.to_string_lossy();
            let Some(existing) = database.get_media_by_path(&encoded)? else {
                return Err(AppError::Validation(
                    "wait for the current queue to finish or cancel it before changing media"
                        .into(),
                ));
            };
            ids.push(existing.id);
        }
        return Ok((Vec::new(), ids));
    }
    let mut seen = HashSet::new();
    let mut to_probe = Vec::new();
    let mut ids = Vec::with_capacity(verified.len());
    for (canonical_path, file_id) in verified {
        if !seen.insert(canonical_path.clone()) {
            continue;
        }
        let encoded = canonical_path.to_string_lossy().into_owned();
        let name = canonical_path
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("Media")
            .to_owned();
        state.grants.grant_verified_media_file(&canonical_path);
        if let Ok(mut identities) = state.verified_media_identities.lock() {
            identities.insert(encoded.clone(), file_id);
        }
        let id = Uuid::new_v4().to_string();
        let database = lock(&state.database)?;
        if database.insert_media(&id, &encoded, &name, "image")? {
            to_probe.push(encoded);
            ids.push(id);
        } else if let Some(existing) = database.get_media_by_path(&encoded)? {
            ids.push(existing.id);
        }
    }
    Ok((to_probe, ids))
}

/// Dismiss an unsigned `.localsr-run` request without touching or granting any of its paths.
#[tauri::command]
pub fn dismiss_untrusted_launch_request(
    state: State<'_, Arc<AppState>>,
    request_id: String,
) -> AppResult<()> {
    lock(&state.pending_untrusted_requests)?.remove(&request_id);
    Ok(())
}

#[cfg(test)]
pub(crate) fn add_media_checked(
    state: &AppState,
    paths: Vec<String>,
    replace: bool,
) -> AppResult<Vec<String>> {
    Ok(add_media_reply_checked(state, paths, replace)?.1)
}

/// What `add_media` answers: the ids as `add_media_with_ids` returns them, and the files it
/// left out because LocalSR cannot read them (R1-02: the readable files of a drop are added).
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize)]
pub struct AddMediaReply {
    pub ids: Vec<String>,
    /// The left-out files by name, every one of them.
    pub skipped: Vec<String>,
    /// One sentence for the screen: three names and "and N more".
    pub skipped_message: String,
    /// The same sentence with every name, for Details.
    pub skipped_detail: String,
}

pub(crate) fn add_media_reply_checked(
    state: &AppState,
    paths: Vec<String>,
    replace: bool,
) -> AppResult<(AddMediaReply, Vec<String>)> {
    let os = std::env::consts::OS;
    if paths.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation(
            "too many media files were selected".into(),
        ));
    }
    let selection = normalize_media_selection_for_os(paths, &state.grants, os)?;
    if selection.media.is_empty() && !selection.skipped.is_empty() {
        return Err(unsupported_media_error(&selection.skipped, os));
    }
    let (to_probe, ids) = add_normalized_media(state, selection.media, replace)?;
    let reply = AddMediaReply {
        ids,
        skipped: selection
            .skipped
            .iter()
            .map(|path| file_display_name(path))
            .collect(),
        skipped_message: if selection.skipped.is_empty() {
            String::new()
        } else {
            unsupported_media_message(&selection.skipped, os)
        },
        skipped_detail: if selection.skipped.is_empty() {
            String::new()
        } else {
            unsupported_media_detail(&selection.skipped, os)
        },
    };
    Ok((reply, to_probe))
}

/// Adds the media and returns the paths to probe and the ids of every added or already listed
/// item, in order: the window starts a launch's files by these ids, never by comparing the
/// paths it sent with the canonical paths the list keeps.
fn add_media_with_ids(
    state: &AppState,
    paths: Vec<String>,
    replace: bool,
    request: bool,
) -> AppResult<(Vec<String>, Vec<String>)> {
    crate::updates::ensure_not_installing(state)?;
    if paths.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation(
            "too many media files were selected".into(),
        ));
    }
    let normalized = if request {
        normalize_request_paths_checked(paths, &state.grants)?
    } else {
        normalize_media_paths_checked(paths, &state.grants)?
    };
    add_normalized_media(state, normalized, replace)
}

fn add_normalized_media(
    state: &AppState,
    normalized: Vec<(PathBuf, &'static str)>,
    replace: bool,
) -> AppResult<(Vec<String>, Vec<String>)> {
    crate::updates::ensure_not_installing(state)?;
    if replace {
        if lock(&state.database)?.has_inflight_jobs()? {
            return Err(AppError::Validation(
                "wait for the current queue to finish or cancel it before changing media".into(),
            ));
        }
        clear_all_media_and_previews(state)?;
    }

    let mut granted = Vec::with_capacity(normalized.len());
    let mut batch = Vec::with_capacity(normalized.len());
    for (path, kind) in normalized {
        let encoded = path.to_string_lossy().into_owned();
        let name = path
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("Media")
            .to_owned();
        batch.push((Uuid::new_v4().to_string(), encoded, name, kind));
        granted.push(path);
    }
    let (to_probe, ids) = lock(&state.database)?.insert_media_batch(&batch)?;
    if let Some(mut timing) = state
        .photo_timings
        .as_ref()
        .and_then(|timing| timing.lock().ok())
    {
        let selected_at = Instant::now();
        for id in &ids {
            timing.select(id, selected_at);
        }
    }
    if replace {
        state.grants.replace_media_files(&granted);
    } else {
        state.grants.grant_media_files(&granted);
    }
    Ok((to_probe, ids))
}

/// Adds a finished result as a new input and selects it. The result is named the way Reveal
/// and Open name it (a recorded, completed output that still exists and is no link), so the
/// window never passes a path of its own choosing. A file already in the list is only selected.
/// Returns the input's id and, when it is new, the path the engine has to probe.
fn add_result_as_input(state: &AppState, requested: &str) -> AppResult<(String, Option<String>)> {
    let authorized = authorized_result(state, requested)?;
    let sequence = crate::results::is_sequence_result(&authorized);
    let kind = if sequence {
        "video"
    } else {
        media_kind(&authorized).ok_or_else(|| {
            AppError::Validation("this file type cannot be used as an input".into())
        })?
    };
    let encoded = authorized.to_string_lossy().into_owned();
    let database = lock(&state.database)?;
    let (id, to_probe) = match database.get_media_by_path(&encoded)? {
        Some(existing) => (existing.id, None),
        None => {
            let id = Uuid::new_v4().to_string();
            let name = authorized
                .file_name()
                .and_then(|value| value.to_str())
                .unwrap_or("Media")
                .to_owned();
            if sequence {
                let folder =
                    crate::grants::beside_parent(&authorized, false).and_then(Path::to_str);
                database.insert_image_sequence(&id, &encoded, &name, None, folder)?;
            } else {
                database.insert_media(&id, &encoded, &name, kind)?;
            }
            (id, Some(encoded))
        }
    };
    database.select_media(&id)?;
    if let Some(mut timing) = state
        .photo_timings
        .as_ref()
        .and_then(|timing| timing.lock().ok())
    {
        timing.select(&id, Instant::now());
    }
    state.grants.grant_media_file(&authorized);
    Ok((id, to_probe))
}

#[tauri::command]
pub fn use_result_as_input(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    path: String,
) -> AppResult<String> {
    native_menu::set_comparison_labels(&app, false);
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    crate::updates::ensure_not_installing(&state)?;
    let (id, to_probe) = add_result_as_input(&state, &path)?;
    if let Some(encoded) = to_probe {
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
    }
    emit_state_changed(&app);
    Ok(id)
}

#[tauri::command]
pub fn select_media(state: State<'_, Arc<AppState>>, app: AppHandle, id: String) -> AppResult<()> {
    let selected_at = Instant::now();
    native_menu::set_comparison_labels(&app, false);
    crate::updates::ensure_not_installing(&state)?;
    let photo = {
        let _scheduler = lock(&state.scheduler)?;
        crate::updates::ensure_not_installing(&state)?;
        let database = lock(&state.database)?;
        database.select_media(&id)?;
        if let Some(mut timing) = state
            .photo_timings
            .as_ref()
            .and_then(|timing| timing.lock().ok())
        {
            timing.select(&id, selected_at);
        }
        database
            .get_media(&id)?
            .is_some_and(|media| media.kind == "image")
    };
    emit_state_changed(&app);
    if photo {
        // Only a head start for the job, which loads the model itself otherwise.
        if let Err(error) = prepare_next_photo_job(&state) {
            eprintln!("Could not ask the engine to prepare the model: {error}");
        }
    }
    Ok(())
}

#[tauri::command]
pub fn remove_media(state: State<'_, Arc<AppState>>, app: AppHandle, id: String) -> AppResult<()> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    remove_media_checked(&state, &id)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn remove_media_checked(state: &AppState, id: &str) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    // The scheduler lock keeps the dispatcher from sending this picture's job meanwhile. The
    // batch the engine already holds is not removed from under it.
    let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
    let (existing, stale) = {
        let database = lock(&state.database)?;
        let existing = database.get_media(id)?;
        database.remove_media_guarded(id, &engine_jobs)?;
        lock(&state.skip_reasons)?.remove(id);
        let mut runtime = lock(&state.runtime)?;
        let mut stale = Vec::new();
        if let Some(media) = &existing {
            stale.push(media.preview_data_url.clone());
            if !media.thumbnail_data_url.is_empty() {
                stale.push(media.thumbnail_data_url.clone());
            }
        }
        if runtime.active_job_id.is_empty()
            && !runtime.last_output_path.is_empty()
            && !database.is_completed_output(&runtime.last_output_path)?
        {
            stale.push(std::mem::take(&mut runtime.result_preview_data_url));
            clear_completed_result_locked(&mut runtime);
        }
        if runtime.comparison_media_id == id {
            runtime.comparison_media_id.clear();
            runtime.comparison_output_path.clear();
            runtime.comparison_error.clear();
            stale.push(std::mem::take(&mut runtime.comparison_preview_data_url));
        }
        if runtime.comparison_pair.media_id == id {
            let pair = runtime.comparison_pair.clear();
            stale.push(pair.showing.preview_data_url);
            stale.push(pair.against.preview_data_url);
            if let Some(region) = pair.showing.region {
                stale.push(region.data_url);
            }
            if let Some(region) = pair.against.region {
                stale.push(region.data_url);
            }
        }
        if runtime.preview_original.media_id == id {
            let previous = runtime.preview_original.clear();
            if let Some(region) = previous.region {
                stale.push(region.data_url);
            }
        }
        // Step pictures of this file go with it.
        stale.extend(crate::step_results::release_locked(
            &mut runtime,
            Some(id),
            false,
        ));
        for slot in &runtime.compare.slots {
            stale.push(slot.preview_data_url.clone());
            if let Some(region) = &slot.region {
                stale.push(region.data_url.clone());
            }
        }
        crate::compare::refresh(&database, &mut runtime.compare)?;
        let refs: Vec<&str> = stale.iter().map(String::as_str).collect();
        crate::preview_cache::remove_if_unreferenced(
            &state.paths.preview_root,
            &database,
            Some(&runtime),
            &refs,
        )?;
        (existing, stale)
    };
    let _ = stale;
    if let Some(media) = existing {
        state.grants.revoke_media_file(Path::new(&media.path));
        #[cfg(any(target_os = "linux", target_os = "macos"))]
        if let Ok(server) = state.media_server.lock() {
            if let Some(server) = server.as_ref() {
                server.revoke_path(Path::new(&media.path));
            }
        }
        state.run_outputs.forget(&media.path);
        if let Ok(mut identities) = state.verified_media_identities.lock() {
            identities.remove(&media.path);
        }
        crate::repair_mask::remove_masks_of(
            &crate::repair_mask::masks_root(&state.paths.next_root),
            &media.id,
            None,
        );
        crate::found_marks::remove_found_of(
            &crate::found_marks::found_root(&state.paths.next_root),
            &media.id,
        );
    }
    // A playback copy still being built for this item is no longer wanted.
    crate::sequence_proxy::cancel_sequence_proxy_checked(state, id)?;
    worker::tidy_before_dispatch(state);
    Ok(())
}

/// Clear in the Outputs list: every result leaves the list, no file is touched.
#[tauri::command]
pub fn clear_results(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    clear_results_checked(&state)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn clear_results_checked(state: &AppState) -> AppResult<()> {
    let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
    let database = lock(&state.database)?;
    database.hide_all_results(&engine_jobs)?;
    let mut runtime = lock(&state.runtime)?;
    crate::compare::refresh(&database, &mut runtime.compare)?;
    runtime.comparison_media_id.clear();
    runtime.comparison_output_path.clear();
    runtime.comparison_preview_data_url.clear();
    runtime.comparison_error.clear();
    runtime.comparison_pair.clear();
    crate::step_results::release_locked(&mut runtime, None, false);
    if runtime.active_job_id.is_empty() {
        runtime.last_output_path.clear();
        runtime.result_preview_data_url.clear();
    }
    let extra = state.edit_reference_preview_urls();
    crate::preview_cache::sweep_unreferenced_with_extras(
        &state.paths.preview_root,
        &database,
        Some(&runtime),
        &extra,
    )?;
    drop(runtime);
    drop(database);
    worker::tidy_before_dispatch(state);
    Ok(())
}

fn result_paths_match(candidate: &str, recorded: &str, canonical: &Path) -> bool {
    if candidate.is_empty() {
        return false;
    }
    if candidate == recorded {
        return true;
    }
    let path = Path::new(candidate);
    if path == canonical {
        return true;
    }
    if canonical.is_dir() && path.starts_with(canonical) {
        return true;
    }
    if same_file::is_same_file(path, canonical).unwrap_or(false) {
        return true;
    }
    if canonical.is_dir()
        && path
            .parent()
            .is_some_and(|parent| same_file::is_same_file(parent, canonical).unwrap_or(false))
    {
        return true;
    }
    false
}

fn is_result_in_use(
    state: &AppState,
    job_id: &str,
    recorded_output: &str,
    canonical: &Path,
) -> AppResult<bool> {
    let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
    if engine_jobs.iter().any(|id| id == job_id) {
        return Ok(true);
    }
    let database = lock(&state.database)?;
    for media_path in database.list_media_paths()? {
        if result_paths_match(&media_path, recorded_output, canonical) {
            return Ok(true);
        }
    }
    for pending in database.unfinished_jobs(false)? {
        if pending.chained_from.as_deref() == Some(job_id) {
            return Ok(true);
        }
        let Ok(request) = serde_json::from_str::<Value>(&pending.request_json) else {
            continue;
        };
        let data = &request["data"];
        for field in ["image_path", "video_path"] {
            if let Some(path) = data[field].as_str() {
                if result_paths_match(path, recorded_output, canonical) {
                    return Ok(true);
                }
            }
        }
        if let Some(refs) = data["reference_paths"].as_array() {
            for entry in refs {
                if let Some(path) = entry.as_str() {
                    if result_paths_match(path, recorded_output, canonical) {
                        return Ok(true);
                    }
                }
            }
        }
    }
    Ok(false)
}

fn cleanup_runtime_after_hide_result(
    state: &AppState,
    database: &crate::database::Database,
    job_id: &str,
    output_path: &str,
) -> AppResult<()> {
    let mut runtime = lock(&state.runtime)?;
    crate::compare::refresh(database, &mut runtime.compare)?;
    if !output_path.is_empty() && runtime.comparison_output_path == output_path {
        runtime.comparison_media_id.clear();
        runtime.comparison_output_path.clear();
        runtime.comparison_preview_data_url.clear();
        runtime.comparison_error.clear();
    }
    if runtime.comparison_pair.showing.target_id == job_id
        || runtime.comparison_pair.against.target_id == job_id
    {
        runtime.comparison_pair.clear();
    }
    if runtime.active_job_id.is_empty()
        && !output_path.is_empty()
        && runtime.last_output_path == output_path
    {
        runtime.last_output_path.clear();
        runtime.result_preview_data_url.clear();
    }
    let extra = state.edit_reference_preview_urls();
    crate::preview_cache::sweep_unreferenced_with_extras(
        &state.paths.preview_root,
        database,
        Some(&runtime),
        &extra,
    )?;
    Ok(())
}

/// Remove a single finished result row from Outputs without touching any file on disk (C26).
#[tauri::command]
pub fn hide_result(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_id: String,
) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    hide_result_checked(&state, &job_id)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn hide_result_checked(state: &AppState, job_id: &str) -> AppResult<()> {
    let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
    let database = lock(&state.database)?;
    let hidden_output = database.hide_result(job_id, &engine_jobs)?;
    cleanup_runtime_after_hide_result(
        state,
        &database,
        job_id,
        hidden_output.as_deref().unwrap_or(""),
    )?;
    drop(database);
    worker::tidy_before_dispatch(state);
    Ok(())
}

fn main_window_hwnd(app: &AppHandle) -> usize {
    #[cfg(target_os = "windows")]
    {
        app.get_webview_window("main")
            .and_then(|window| window.hwnd().ok())
            .map(|hwnd| hwnd.0 as usize)
            .unwrap_or(0)
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = app;
        0
    }
}

/// Move a single recorded output to the OS Trash, looked up strictly by `job_id` (C26).
#[tauri::command]
pub async fn trash_result(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_id: String,
) -> AppResult<crate::types::TrashResult> {
    let state = Arc::clone(&state);
    let owner_hwnd = main_window_hwnd(&app);
    let result = tauri::async_runtime::spawn_blocking(move || {
        let _scheduler = lock(&state.scheduler)?;
        trash_result_with(&state, &job_id, |path| {
            crate::trash::move_to_trash(path, owner_hwnd)
        })
    })
    .await
    .map_err(|error| AppError::Config(format!("trash task failed: {error}")))??;
    if matches!(
        result.code,
        crate::types::TrashCode::Moved | crate::types::TrashCode::Deleted
    ) {
        emit_state_changed(&app);
    }
    Ok(result)
}

pub(crate) fn trash_result_with(
    state: &AppState,
    job_id: &str,
    move_fn: impl FnOnce(&Path) -> crate::trash::TrashOutcome,
) -> AppResult<crate::types::TrashResult> {
    let recorded = lock(&state.database)?
        .completed_job_output(job_id)?
        .ok_or_else(|| AppError::Validation("output path was not authorized".into()))?;
    match fs::symlink_metadata(&recorded) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            return Ok(crate::types::TrashResult {
                code: crate::types::TrashCode::Missing,
            });
        }
        Err(error) => return Err(error.into()),
        Ok(_) => {}
    }
    let canonical = authorized_result(state, &recorded)?;
    if is_result_in_use(state, job_id, &recorded, &canonical)? {
        return Ok(crate::types::TrashResult {
            code: crate::types::TrashCode::Blocked,
        });
    }
    match move_fn(&canonical) {
        outcome @ (crate::trash::TrashOutcome::Moved | crate::trash::TrashOutcome::Deleted) => {
            let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
            let database = lock(&state.database)?;
            let _ = database.hide_result(job_id, &engine_jobs)?;
            cleanup_runtime_after_hide_result(state, &database, job_id, &recorded)?;
            Ok(crate::types::TrashResult {
                code: match outcome {
                    crate::trash::TrashOutcome::Deleted => crate::types::TrashCode::Deleted,
                    _ => crate::types::TrashCode::Moved,
                },
            })
        }
        crate::trash::TrashOutcome::NoTrash => Ok(crate::types::TrashResult {
            code: crate::types::TrashCode::NoTrash,
        }),
        crate::trash::TrashOutcome::InUse => Ok(crate::types::TrashResult {
            code: crate::types::TrashCode::InUse,
        }),
        crate::trash::TrashOutcome::Failed(message) => Err(AppError::Validation(message)),
    }
}

/// Move the requested eligible listed results (present on disk and not blocked) to the OS Trash (C26).
#[tauri::command]
pub async fn trash_all_results(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_ids: Vec<String>,
) -> AppResult<crate::types::TrashAllResult> {
    let state = Arc::clone(&state);
    let owner_hwnd = main_window_hwnd(&app);
    let summary = tauri::async_runtime::spawn_blocking(move || {
        let _scheduler = lock(&state.scheduler)?;
        trash_all_results_with_batch(&state, &job_ids, |paths| {
            crate::trash::move_batch_to_trash(paths, owner_hwnd)
        })
    })
    .await
    .map_err(|error| AppError::Config(format!("trash-all task failed: {error}")))??;
    if summary.moved > 0 || summary.deleted > 0 {
        emit_state_changed(&app);
    }
    Ok(summary)
}

#[cfg(test)]
pub(crate) fn trash_all_results_with(
    state: &AppState,
    job_ids: &[String],
    mut move_fn: impl FnMut(&Path) -> crate::trash::TrashOutcome,
) -> AppResult<crate::types::TrashAllResult> {
    trash_all_results_with_batch(state, job_ids, |paths| {
        paths.iter().map(|path| move_fn(path)).collect()
    })
}

pub(crate) fn trash_all_results_with_batch(
    state: &AppState,
    job_ids: &[String],
    move_batch_fn: impl FnOnce(&[&Path]) -> Vec<crate::trash::TrashOutcome>,
) -> AppResult<crate::types::TrashAllResult> {
    let requested: HashSet<&str> = job_ids.iter().map(String::as_str).collect();
    let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
    let outputs = {
        let database = lock(&state.database)?;
        if database.has_active_jobs(&engine_jobs)? {
            return Err(AppError::Validation(
                crate::database::CANNOT_REMOVE_RUNNING.into(),
            ));
        }
        if requested.is_empty() {
            Vec::new()
        } else {
            database
                .list_visible_completed_outputs()?
                .into_iter()
                .filter(|(job_id, _)| requested.contains(job_id.as_str()))
                .collect()
        }
    };
    let mut moved = 0u64;
    let mut deleted = 0u64;
    let mut stayed = 0u64;
    let mut eligible: Vec<(String, String, PathBuf)> = Vec::new();
    for (job_id, recorded) in outputs {
        match fs::symlink_metadata(&recorded) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
            Err(_) => {
                stayed += 1;
                continue;
            }
            Ok(_) => {}
        }
        let Ok(canonical) = authorized_result(state, &recorded) else {
            stayed += 1;
            continue;
        };
        if is_result_in_use(state, &job_id, &recorded, &canonical)? {
            continue;
        }
        eligible.push((job_id, recorded, canonical));
    }
    if !eligible.is_empty() {
        let path_refs: Vec<&Path> = eligible.iter().map(|(_, _, p)| p.as_path()).collect();
        let outcomes = move_batch_fn(&path_refs);
        for ((job_id, recorded, _), outcome) in
            eligible
                .into_iter()
                .zip(outcomes.into_iter().chain(std::iter::repeat(
                    crate::trash::TrashOutcome::Failed("missing batch trash outcome".into()),
                )))
        {
            match outcome {
                crate::trash::TrashOutcome::Moved => {
                    let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
                    let database = lock(&state.database)?;
                    let _ = database.hide_result(&job_id, &engine_jobs)?;
                    cleanup_runtime_after_hide_result(state, &database, &job_id, &recorded)?;
                    moved += 1;
                }
                crate::trash::TrashOutcome::Deleted => {
                    let engine_jobs = lock(&state.runtime)?.active_batch_job_ids.clone();
                    let database = lock(&state.database)?;
                    let _ = database.hide_result(&job_id, &engine_jobs)?;
                    cleanup_runtime_after_hide_result(state, &database, &job_id, &recorded)?;
                    deleted += 1;
                }
                crate::trash::TrashOutcome::NoTrash
                | crate::trash::TrashOutcome::InUse
                | crate::trash::TrashOutcome::Failed(_) => {
                    stayed += 1;
                }
            }
        }
    }
    Ok(crate::types::TrashAllResult {
        moved,
        deleted,
        stayed,
    })
}

#[tauri::command]
pub fn clear_media(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    clear_media_checked(&state)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn clear_media_checked(state: &AppState) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    ensure_queue_idle(state)?;
    clear_all_media_and_previews(state)?;
    lock(&state.skip_reasons)?.clear();
    state.grants.clear_media();
    #[cfg(any(target_os = "linux", target_os = "macos"))]
    if let Ok(server) = state.media_server.lock() {
        if let Some(server) = server.as_ref() {
            server.clear();
        }
    }
    state.run_outputs.clear();
    crate::repair_mask::remove_all_masks(&crate::repair_mask::masks_root(&state.paths.next_root));
    crate::found_marks::remove_all_found(&crate::found_marks::found_root(&state.paths.next_root));
    Ok(())
}

/// Gives one photo or video its own Enhance settings (`Some`), or takes them away so it uses
/// the shared ones again (`None`). A job queued before the change keeps what it was queued with.
#[tauri::command]
pub async fn set_media_settings(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    settings: Option<crate::types::EnhanceSettings>,
) -> AppResult<()> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        set_media_settings_checked(&state, &media_id, settings.as_ref())?;
        emit_state_changed(&app);
        Ok(())
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not save the settings: {error}")))?
}

pub(crate) fn set_media_settings_checked(
    state: &AppState,
    media_id: &str,
    settings: Option<&crate::types::EnhanceSettings>,
) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    if let Some(own) = settings {
        // The same checks the saved settings go through, on the shared settings with these
        // laid over them.
        let shared = lock(&state.settings)?.clone();
        validate_settings(&own.over_settings(&shared))?;
    }
    // Start reads each file's own settings under this lock.
    let _scheduler = lock(&state.scheduler)?;
    if !lock(&state.database)?.set_own_settings(media_id, settings)? {
        return Err(AppError::Validation(
            "that file is no longer in the queue".into(),
        ));
    }
    Ok(())
}

/// The input and model of one file that has its own settings, checked as Start checks the
/// shared ones. An error blocks this file only.
fn own_start_input(
    state: &AppState,
    shared: &StartBatchInput,
    own: &crate::types::EnhanceSettings,
) -> AppResult<(StartBatchInput, ModelSelection)> {
    let mut input = own.over_input(shared);
    prepare_start_input(state, &mut input, StartScope::Job)?;
    let selection = resolve_model_selection(state, &input)?;
    validate_checkpoint_engine(&selection, lock(&state.engine)?.as_ref())?;
    Ok((input, selection))
}

/// The reason a file is left out, as one sentence for the media list: the first clause of the
/// refusal, capitalised, with a full stop.
fn skip_reason_sentence(reason: &str) -> String {
    let clause = reason
        .split(';')
        .next()
        .unwrap_or(reason)
        .split(", and this one")
        .next()
        .unwrap_or(reason)
        .trim()
        .trim_end_matches('.');
    let mut characters = clause.chars();
    match characters.next() {
        Some(first) => format!("{}{}.", first.to_uppercase(), characters.as_str()),
        None => String::new(),
    }
}

/// The strokes painted on a photo for Dust & scratches.
#[tauri::command]
pub async fn get_repair_strokes(
    state: State<'_, Arc<AppState>>,
    media_id: String,
) -> AppResult<Vec<crate::repair_mask::RepairStroke>> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || get_repair_strokes_checked(&state, &media_id))
        .await
        .map_err(|error| AppError::Config(format!("Could not read the marks: {error}")))?
}

pub(crate) fn get_repair_strokes_checked(
    state: &AppState,
    media_id: &str,
) -> AppResult<Vec<crate::repair_mask::RepairStroke>> {
    get_step_strokes_checked(state, media_id, "repair")
}

/// The strokes painted on a photo for one step that takes paint: `repair` (Dust & scratches),
/// `remove` (Remove objects) or the area of any other step that takes a mask. Each step keeps
/// its own paint.
#[tauri::command]
pub async fn get_step_strokes(
    state: State<'_, Arc<AppState>>,
    media_id: String,
    step: String,
) -> AppResult<Vec<crate::repair_mask::RepairStroke>> {
    // Read and parsed off the window's thread: a long stroke list is a large payload.
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || get_step_strokes_checked(&state, &media_id, &step))
        .await
        .map_err(|error| AppError::Config(format!("Could not read the marks: {error}")))?
}

pub(crate) fn get_step_strokes_checked(
    state: &AppState,
    media_id: &str,
    step: &str,
) -> AppResult<Vec<crate::repair_mask::RepairStroke>> {
    if !crate::repair_mask::keeps_paint(step) {
        return Err(AppError::Validation(format!("{step} keeps no paint")));
    }
    let stored = lock(&state.database)?
        .step_strokes(media_id, step)?
        .ok_or_else(|| AppError::Validation("that photo is no longer in the queue".into()))?;
    if stored.is_empty() {
        return Ok(Vec::new());
    }
    Ok(serde_json::from_str(&stored)?)
}

/// Keeps a photo's whole list of strokes; the window sends it again after every change.
#[tauri::command]
pub async fn set_repair_strokes(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    strokes: Vec<crate::repair_mask::RepairStroke>,
) -> AppResult<()> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        set_repair_strokes_checked(&state, &media_id, &strokes)?;
        emit_state_changed(&app);
        Ok(())
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not save the marks: {error}")))?
}

pub(crate) fn set_repair_strokes_checked(
    state: &AppState,
    media_id: &str,
    strokes: &[crate::repair_mask::RepairStroke],
) -> AppResult<()> {
    set_step_strokes_checked(state, media_id, "repair", strokes)
}

/// Keeps a photo's whole list of strokes for one step that takes paint (see
/// `get_step_strokes`).
#[tauri::command]
pub async fn set_step_strokes(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    step: String,
    strokes: Vec<crate::repair_mask::RepairStroke>,
) -> AppResult<()> {
    // Saving waits for a job being admitted and writes the database, so it runs off the
    // window's thread, as Start does.
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        set_step_strokes_checked(&state, &media_id, &step, &strokes)?;
        emit_state_changed(&app);
        Ok(())
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not save the marks: {error}")))?
}

pub(crate) fn set_step_strokes_checked(
    state: &AppState,
    media_id: &str,
    step: &str,
    strokes: &[crate::repair_mask::RepairStroke],
) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    if !crate::repair_mask::keeps_paint(step) {
        return Err(AppError::Validation(format!("{step} keeps no paint")));
    }
    crate::repair_mask::validate_strokes_for_step(step, strokes).map_err(AppError::Validation)?;
    // Start reads every step's paint under this lock; a save in between would give a job
    // marks that never existed together.
    let _scheduler = lock(&state.scheduler)?;
    let database = lock(&state.database)?;
    let media = database
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("that photo is no longer in the queue".into()))?;
    if media.kind != "image" || media.probe_status != "ready" {
        return Err(AppError::Validation(
            "Marks can be painted on a photo that has been opened.".into(),
        ));
    }
    // Paint changes also while jobs wait or run (EQ H-5): a queued job keeps the mask of the
    // revision it was queued with (`step_mask_path` keeps a mask while a job names it).
    let json = if strokes.is_empty() {
        String::new()
    } else {
        serde_json::to_string(strokes)?
    };
    let mut marks = crate::repair_mask::count_marks_for_step(step, strokes);
    if marks > 0
        && crate::steps::registry()
            .step(step)
            .is_some_and(crate::steps::StepDefinition::takes_area)
        && media.width > 0
        && media.height > 0
        && !crate::repair_mask::has_painted_pixels(strokes, media.width, media.height)
    {
        marks = 0;
    }
    let largest_share = if step == REMOVE_STEP && marks > 0 && media.width > 0 && media.height > 0 {
        crate::repair_mask::largest_component_share(strokes, media.width, media.height)
    } else {
        0.0
    };
    database.set_step_strokes_with_share(media_id, step, &json, marks, largest_share)?;
    Ok(())
}

/// The mask file of a photo's paint for one painted step, drawn on first use when `draw`;
/// `None` for a photo without that paint. It lives in the host's folder, so every job and
/// patch of the photo reads one file and the worker never opens a path the window chose. The
/// time estimate only names it.
pub(crate) fn step_mask_path(
    state: &AppState,
    media_id: &str,
    step: &str,
    draw: bool,
) -> AppResult<Option<PathBuf>> {
    let (media, paint) = {
        let database = lock(&state.database)?;
        let Some(media) = database.get_media(media_id)? else {
            return Ok(None);
        };
        let paint = database.step_paint(media_id, step)?.unwrap_or_default();
        (media, paint)
    };
    let stored = paint.strokes;
    // The marks the engine found belong to Dust & scratches only (found_marks.rs); the other
    // steps have strokes alone.
    let found_marks = if step == "repair" {
        media.repair_found
    } else {
        0
    };
    // Strokes and found marks both make a mask; a photo with neither has none.
    if paint.marks == 0 && found_marks == 0 {
        return Ok(None);
    }
    let step_def = crate::steps::registry().step(step);
    let area = step_def.is_some_and(crate::steps::StepDefinition::takes_area);
    let edit_mask = step_def.is_some_and(|definition| definition.mask_edits_detection);
    let root = crate::repair_mask::masks_root(&state.paths.next_root);
    let name = crate::repair_mask::step_mask_file_name(step, media_id, paint.rev);
    let path = root.join(&name);
    if !draw {
        return Ok(Some(path));
    }
    if !path.is_file() {
        let strokes: Vec<crate::repair_mask::RepairStroke> = if stored.is_empty() {
            Vec::new()
        } else {
            serde_json::from_str(&stored)?
        };
        if edit_mask {
            if !crate::repair_mask::write_text_edit_mask(
                &path,
                &strokes,
                media.width,
                media.height,
            )? {
                return Ok(None);
            }
        } else if area {
            // The area a step works on, with a soft edge; paint that covers nothing is no area.
            if !crate::repair_mask::write_area_mask(&path, &strokes, media.width, media.height)? {
                return Ok(None);
            }
        } else {
            // Marks the photo counts but whose file is gone (the folder was cleaned, the photo
            // was replaced) must not become a step that fills nothing without a word.
            let found = if found_marks > 0 {
                Some(
                    crate::found_marks::found_base(state, media_id, media.width, media.height)
                        .ok_or_else(|| {
                            AppError::Validation(crate::found_marks::FOUND_LOST.into())
                        })?,
                )
            } else {
                None
            };
            crate::repair_mask::write_mask_over(&path, found, &strokes, media.width, media.height)?;
        }
    }
    // A failed job can be retried on CPU from its stored request, and a queued or running one
    // (the preview patch draws without the scheduler lock) is about to read its mask: the request
    // names the mask it was started with, and that file stays until the job is gone.
    let retained: Vec<String> = lock(&state.database)?
        .retained_job_requests(media_id)?
        .iter()
        .filter_map(|request| serde_json::from_str::<Value>(request).ok())
        .flat_map(|request| {
            let stage_masks = request["data"]["stages"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|stage| stage["mask_path"].as_str());
            let edit_mask = request["data"]["mask_path"].as_str().into_iter();
            stage_masks
                .chain(edit_mask)
                .filter_map(|mask| Path::new(mask).file_name()?.to_str().map(str::to_owned))
                .collect::<Vec<_>>()
        })
        .collect();
    let keep: Vec<&str> = std::iter::once(name.as_str())
        .chain(retained.iter().map(String::as_str))
        .collect();
    crate::repair_mask::remove_step_masks_except(&root, step, media_id, &keep);
    Ok(Some(path))
}

fn clear_all_media_and_previews(state: &AppState) -> AppResult<()> {
    let database = lock(&state.database)?;
    database.clear_media()?;
    if let Ok(mut identities) = state.verified_media_identities.lock() {
        identities.clear();
    }
    let mut runtime = lock(&state.runtime)?;
    runtime.comparison_media_id.clear();
    runtime.comparison_output_path.clear();
    runtime.comparison_preview_data_url.clear();
    runtime.comparison_error.clear();
    runtime.comparison_pair.clear();
    runtime.preview_original.clear();
    runtime.compare.slots.clear();
    crate::step_results::release_locked(&mut runtime, None, false);
    clear_completed_result_locked(&mut runtime);
    let extra = state.edit_reference_preview_urls();
    crate::preview_cache::sweep_unreferenced_with_extras(
        &state.paths.preview_root,
        &database,
        Some(&runtime),
        &extra,
    )?;
    drop(runtime);
    drop(database);
    worker::tidy_before_dispatch(state);
    Ok(())
}

#[tauri::command]
pub fn save_settings(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    settings: UiSettings,
    only_if_queue_idle: Option<bool>,
) -> AppResult<()> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    if only_if_queue_idle == Some(true) && lock(&state.database)?.has_inflight_jobs()? {
        return Ok(());
    }
    let pins_before = lock(&state.settings)?.recipe_pins.clone();
    let stretch_before = lock(&state.settings)?.fits_stretch.clone();
    save_settings_checked(&state, settings)?;
    // The Presets menu gives its shortcuts to the pins.
    if lock(&state.settings)?.recipe_pins != pins_before {
        native_menu::reconcile(&app);
    }
    if lock(&state.settings)?.fits_stretch != stretch_before {
        let linear_fits: Vec<String> = lock(&state.database)?
            .list_media()?
            .into_iter()
            .filter(|item| item.fits.is_some_and(|fits| fits.linear))
            .map(|item| item.path)
            .collect();
        for path in linear_fits {
            let _ = worker::send(&state, &worker::media_probe_request(&state, &path));
        }
    }
    Ok(())
}

/// Settings are saved also while jobs wait or run (EQ H-5): a queued job's request was
/// built when it was queued and does not read them again.
pub(crate) fn save_settings_checked(state: &AppState, settings: UiSettings) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    validate_settings(&settings)?;
    {
        let edit_entries = crate::editing::bundled_entries()?;
        let catalog = lock(&state.catalog)?;
        refuse_if_coming_soon(&catalog, edit_entries, &settings.selected_model_id)?;
        refuse_if_coming_soon(&catalog, edit_entries, &settings.selected_video_model_id)?;
        refuse_if_coming_soon(&catalog, edit_entries, &settings.edit_model_id)?;
        refuse_if_coming_soon(&catalog, edit_entries, &settings.video_audio_model)?;
        for stage in &settings.fix_stages {
            refuse_if_coming_soon(&catalog, edit_entries, &stage.model_id)?;
        }
        for stage in &settings.step_stages {
            if let Some(model_id) = stage.chosen_model() {
                refuse_if_coming_soon(&catalog, edit_entries, model_id)?;
            }
        }
        for model_id in settings.preset_pins.values() {
            refuse_if_coming_soon(&catalog, edit_entries, model_id)?;
        }
    }
    state.programs.check(&settings.external_ffmpeg_path)?;
    let engine_roots = crate::settings::state_engine_roots(state);
    crate::settings::validate_user_folders_against_engine(&settings, &engine_roots)?;
    if !settings.output_directory.trim().is_empty() {
        state
            .grants
            .check_output_folder(Path::new(&settings.output_directory))?;
    }
    if !settings.custom_model_path.trim().is_empty() {
        state
            .grants
            .check_model_file(Path::new(&settings.custom_model_path))?;
    }
    for model in &settings.custom_models {
        state.grants.check_model_file(Path::new(&model.path))?;
    }
    for path in settings.custom_edit_model.non_empty_paths() {
        state.grants.check_model_file(Path::new(path))?;
    }
    replace_settings(state, settings)
}

/// Make `settings` the current ones and write them. When the write fails the
/// previous settings stay, so the window never uses what the file does not hold.
fn replace_settings(state: &AppState, mut settings: UiSettings) -> AppResult<()> {
    let io = lock(&state.settings_io)?;
    // Taken before the settings guard: resolve_device holds the capabilities, then the settings.
    let capabilities = lock(&state.capabilities)?.clone();
    let previous = {
        // Read and replace under one guard, so a switch saved in between is kept.
        let mut current = lock(&state.settings)?;
        keep_update_switches(&current, &mut settings);
        crate::device_identity::carry_device_identity(&current, &mut settings, &capabilities);
        state.resolve_portable_output_mode(&current, &mut settings);
        std::mem::replace(&mut *current, settings)
    };
    if let Err(error) = state.write_settings() {
        *lock(&state.settings)? = previous;
        return Err(error);
    }
    drop(io);
    crate::autopilot::settings_saved(state);
    reconcile_persisted_grants(state)
}

fn reconcile_persisted_grants(state: &AppState) -> AppResult<()> {
    let (output_directory, custom_model_path, custom_models, custom_edit_model) = {
        let current = lock(&state.settings)?;
        (
            current.output_directory.clone(),
            current.custom_model_path.clone(),
            current.custom_models.clone(),
            current.custom_edit_model.clone(),
        )
    };
    let recipes = lock(&state.recipes)?.clone();
    state.grants.reconcile_outputs(&output_directory);
    state.grants.reconcile_models(
        &custom_model_path,
        &custom_models,
        &custom_edit_model,
        &recipes,
    );
    Ok(())
}

/// Write the settings and recipes; on a failed write run `restore` to put the
/// previous values back.
fn persist_or_restore(state: &AppState, restore: impl FnOnce(&AppState)) -> AppResult<()> {
    let written = state.persist_settings();
    if written.is_err() {
        restore(state);
    }
    written
}

/// Preferences changed via set_preference (and host flags) are preserved across a
/// full settings save, which may carry an older copy from the window.
fn keep_update_switches(current: &UiSettings, incoming: &mut UiSettings) {
    // A save from before hardware detection must not undo the host's migration.
    if current.automatic_device_migrated && !incoming.automatic_device_migrated {
        incoming.device_id.clone_from(&current.device_id);
        incoming.automatic_device = current.automatic_device;
    } else if current.automatic_device_migrated
        && current.automatic_device
        && incoming.automatic_device
    {
        // The engine owns the resolved Automatic device. A full save from an older
        // window snapshot must keep the choice from the latest capabilities report.
        incoming.device_id.clone_from(&current.device_id);
    }
    incoming.automatic_device_migrated = current.automatic_device_migrated;
    incoming.trusted_checkpoint_sha256 = current.trusted_checkpoint_sha256.clone();
    incoming.appearance = current.appearance.clone();
    incoming.preserved_appearance = current.preserved_appearance.clone();
    for (key, value) in &current.extra {
        incoming.extra.insert(key.clone(), value.clone());
    }
    incoming.colour_blind_palette = current.colour_blind_palette;
    incoming.contrast = current.contrast.clone();
    incoming.viewer_background = current.viewer_background.clone();
    incoming.accent = current.accent.clone();
    incoming.accent_custom = current.accent_custom.clone();
    incoming.interface_scale = current.interface_scale;
    incoming.interface_font = current.interface_font.clone();
    incoming.folder_frames = current.folder_frames.clone();
    incoming.language = current.language.clone();
    incoming.check_updates_at_launch = current.check_updates_at_launch;
    incoming.anonymous_update_count = current.anonymous_update_count;
    incoming.privacy_choice_made = current.privacy_choice_made;
    incoming.crash_reports = current.crash_reports;
    incoming.low_priority = current.low_priority;
    incoming.show_in_menu_bar = current.show_in_menu_bar;
    incoming.notify_on_finish = current.notify_on_finish;
    incoming.completion_sound = current.completion_sound;
    incoming.menu_bar_icon_monochrome = current.menu_bar_icon_monochrome;
    incoming.auto_cache_cleanup = current.auto_cache_cleanup;
    incoming.keep_awake = current.keep_awake;
    incoming.stopped_job_result = current.stopped_job_result.clone();
    incoming.confirm_trash_output = current.confirm_trash_output;
    incoming.preview_patch = current.preview_patch.clone();
    incoming.preview_patch_shown = current.preview_patch_shown;
    incoming.preview_patch_size = current.preview_patch_size;
    incoming.suggestions = current.suggestions;
    incoming.photo_recover = current.photo_recover;
    incoming.photo_flash = current.photo_flash;
    incoming.live_video = current.live_video;
    incoming.expand = current.expand;
    incoming.hardware_video_encode = current.hardware_video_encode;
    incoming.hardware_video_decode = current.hardware_video_decode;
    incoming.auto_detect_content = current.auto_detect_content;
    incoming.hardware_aware_presets = current.hardware_aware_presets;
    incoming.video_compare_webgl = current.video_compare_webgl;
    incoming.open_output_on_finish = current.open_output_on_finish;
    incoming.auto_recipe_on_open = current.auto_recipe_on_open;
    incoming.festive_snow = current.festive_snow;
    incoming.skipped_update_version = current.skipped_update_version.clone();
    incoming.model_directory = current.model_directory.clone();
    incoming.gpu_download_notice_dismissed = current.gpu_download_notice_dismissed;
    incoming.linux_menu_prompt_dismissed = current.linux_menu_prompt_dismissed;
}

fn persist_host_flag(
    state: &AppState,
    app: &AppHandle,
    mutate: impl FnOnce(&mut UiSettings) -> bool,
    restore: impl FnOnce(&mut UiSettings, bool),
) -> AppResult<()> {
    {
        let _io = lock(&state.settings_io)?;
        let previous = {
            let mut settings = lock(&state.settings)?;
            mutate(&mut settings)
        };
        if let Err(error) = state.write_settings() {
            if let Ok(mut settings) = lock(&state.settings) {
                restore(&mut settings, previous);
            }
            return Err(error);
        }
    }
    emit_state_changed(app);
    Ok(())
}

#[tauri::command]
pub fn dismiss_gpu_download_notice(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
) -> AppResult<()> {
    // The same Not now turns down the offer of a moved portable folder's engine.
    crate::engine_manager::end_engine_after_move(&state.paths.next_root, None);
    persist_host_flag(
        &state,
        &app,
        |settings| std::mem::replace(&mut settings.gpu_download_notice_dismissed, true),
        |settings, previous| settings.gpu_download_notice_dismissed = previous,
    )
}

#[tauri::command]
pub fn dismiss_linux_menu_prompt(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    persist_host_flag(
        &state,
        &app,
        |settings| std::mem::replace(&mut settings.linux_menu_prompt_dismissed, true),
        |settings, previous| settings.linux_menu_prompt_dismissed = previous,
    )
}

#[tauri::command]
pub fn install_linux_menu(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    integrations::install_linux_menu()?;
    persist_host_flag(
        &state,
        &app,
        |settings| std::mem::replace(&mut settings.linux_menu_prompt_dismissed, true),
        |settings, previous| settings.linux_menu_prompt_dismissed = previous,
    )?;
    native_menu::reconcile(&app);
    Ok(())
}

#[tauri::command]
pub fn uninstall_linux_menu(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    integrations::uninstall_linux_menu()?;
    persist_host_flag(
        &state,
        &app,
        |settings| std::mem::replace(&mut settings.linux_menu_prompt_dismissed, true),
        |settings, previous| settings.linux_menu_prompt_dismissed = previous,
    )?;
    native_menu::reconcile(&app);
    Ok(())
}

/// Map an appearance value to native OS window chrome (`black` and `christmas` use dark chrome, K-3).
pub(crate) fn native_window_theme(appearance: &str) -> Option<tauri::Theme> {
    match appearance {
        "light" => Some(tauri::Theme::Light),
        "dark" | "black" | "christmas" => Some(tauri::Theme::Dark),
        _ => None,
    }
}

/// Set one app-wide preference. It may change while jobs run: it does not touch them.
#[tauri::command]
pub fn set_preference(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    name: String,
    value: Value,
) -> AppResult<()> {
    apply_preference(&state, &name, &value)?;
    if name == "appearance" {
        if let Some(appearance) = value.as_str() {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.set_theme(native_window_theme(appearance));
            }
        }
    }
    if name == "show_in_menu_bar" && value.as_bool() == Some(false) {
        let _scheduler = lock(&state.scheduler)?;
        worker::dispatch_next_locked(&state, &app)?;
    }
    emit_state_changed(&app);
    Ok(())
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct SetupChoices {
    appearance: String,
    colour_blind_palette: bool,
    contrast: String,
    check_at_launch: bool,
    anonymous_count: bool,
    crash_reports: bool,
    show_in_menu_bar: Option<bool>,
    completion_sound: bool,
}

/// Save the first-launch choices together, even while processing is active.
#[tauri::command]
pub(crate) fn set_privacy_choice(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    choices: SetupChoices,
) -> AppResult<()> {
    apply_privacy_choice(&state, choices)?;
    emit_state_changed(&app);
    Ok(())
}

fn apply_privacy_choice(state: &AppState, choices: SetupChoices) -> AppResult<()> {
    if !matches!(
        choices.appearance.as_str(),
        "dark" | "black" | "light" | "system" | "christmas"
    ) {
        return Err(AppError::Validation("unknown appearance".into()));
    }
    if !matches!(choices.contrast.as_str(), "system" | "standard" | "high") {
        return Err(AppError::Validation("unknown contrast".into()));
    }
    let _io = lock(&state.settings_io)?;
    let previous = {
        let mut settings = lock(&state.settings)?;
        let previous = settings.clone();
        settings.appearance = choices.appearance;
        settings.preserved_appearance = None;
        settings.colour_blind_palette = choices.colour_blind_palette;
        settings.contrast = choices.contrast;
        settings.check_updates_at_launch = choices.check_at_launch;
        settings.anonymous_update_count = choices.anonymous_count;
        settings.crash_reports = choices.crash_reports;
        settings.completion_sound = choices.completion_sound;
        if let Some(show) = choices.show_in_menu_bar {
            settings.show_in_menu_bar = show;
        }
        if choices.completion_sound {
            settings.notify_on_finish = true;
        }
        settings.privacy_choice_made = true;
        previous
    };
    if let Err(error) = state.write_settings() {
        if let Ok(mut settings) = lock(&state.settings) {
            *settings = previous;
        }
        return Err(error);
    }
    let enabled = lock(&state.settings)?.crash_reports;
    crate::crash_reports::configure_hook(&state.paths, enabled);
    Ok(())
}

/// Change one preference and write it, as one step: other writers wait, so two quick
/// changes apply in order and no older copy of the settings lands after this one.
pub(crate) fn apply_preference(state: &AppState, name: &str, value: &Value) -> AppResult<()> {
    let _io = lock(&state.settings_io)?;
    let mut unpaused_for_hidden_tray = false;
    let previous = {
        let mut settings = lock(&state.settings)?;
        let previous = settings.clone();
        let bool_value = || {
            value
                .as_bool()
                .ok_or_else(|| AppError::Validation(format!("expected boolean for {name}")))
        };
        match name {
            "check_updates_at_launch" => settings.check_updates_at_launch = bool_value()?,
            "anonymous_update_count" => settings.anonymous_update_count = bool_value()?,
            "crash_reports" => settings.crash_reports = bool_value()?,
            "low_priority" => settings.low_priority = bool_value()?,
            "show_in_menu_bar" => {
                let shown = bool_value()?;
                settings.show_in_menu_bar = shown;
                if !shown {
                    unpaused_for_hidden_tray = true;
                }
            }
            "notify_on_finish" => settings.notify_on_finish = bool_value()?,
            "completion_sound" => settings.completion_sound = bool_value()?,
            "menu_bar_icon_monochrome" => settings.menu_bar_icon_monochrome = bool_value()?,
            "colour_blind_palette" => settings.colour_blind_palette = bool_value()?,
            "auto_cache_cleanup" => settings.auto_cache_cleanup = bool_value()?,
            "keep_awake" => settings.keep_awake = bool_value()?,
            "stopped_job_result" => {
                let choice = value
                    .as_str()
                    .filter(|s| matches!(*s, "ask" | "keep" | "discard"))
                    .ok_or_else(|| AppError::Validation("unknown stopped job result".into()))?;
                settings.stopped_job_result = choice.into();
            }
            "confirm_trash_output" => settings.confirm_trash_output = bool_value()?,
            "preview_patch" => {
                let choice = value
                    .as_str()
                    .filter(|s| matches!(*s, "auto" | "live" | "manual" | "off"))
                    .ok_or_else(|| AppError::Validation("unknown preview patch setting".into()))?;
                settings.preview_patch = choice.into();
            }
            "preview_patch_shown" => {
                settings.preview_patch_shown = value.as_bool().ok_or_else(|| {
                    AppError::Validation("preview_patch_shown must be true or false".into())
                })?;
            }
            "preview_patch_size" => {
                let size = value
                    .as_u64()
                    .and_then(|n| u32::try_from(n).ok())
                    .filter(|&n| crate::types::is_valid_preview_patch_size(n))
                    .ok_or_else(|| {
                        AppError::Validation(
                            "preview_patch_size must be 192, 256, 384, 512 or 768".into(),
                        )
                    })?;
                settings.preview_patch_size = size;
            }
            "suggestions" => settings.suggestions = bool_value()?,
            "photo_recover" => settings.photo_recover = bool_value()?,
            "photo_flash" => settings.photo_flash = bool_value()?,
            "live_video" => settings.live_video = bool_value()?,
            "expand" => settings.expand = bool_value()?,
            "hardware_video_encode" => settings.hardware_video_encode = bool_value()?,
            "hardware_video_decode" => settings.hardware_video_decode = bool_value()?,
            "auto_detect_content" => settings.auto_detect_content = bool_value()?,
            "hardware_aware_presets" => settings.hardware_aware_presets = bool_value()?,
            "video_compare_webgl" => settings.video_compare_webgl = bool_value()?,
            "open_output_on_finish" => settings.open_output_on_finish = bool_value()?,
            "auto_recipe_on_open" => settings.auto_recipe_on_open = bool_value()?,
            "festive_snow" => settings.festive_snow = bool_value()?,
            "appearance" => {
                let appearance = value
                    .as_str()
                    .filter(|s| crate::types::is_known_appearance(s))
                    .ok_or_else(|| AppError::Validation("unknown appearance".into()))?;
                settings.appearance = appearance.into();
                settings.preserved_appearance = None;
            }
            "interface_font" => {
                let font = value
                    .as_str()
                    .filter(|s| matches!(*s, "plex" | "legible" | "lexend"))
                    .ok_or_else(|| AppError::Validation("unknown interface font".into()))?;
                settings.interface_font = font.into();
            }
            "folder_frames" => {
                let mode = value
                    .as_str()
                    .filter(|s| matches!(*s, "ask" | "sequence" | "photos"))
                    .ok_or_else(|| AppError::Validation("unknown folder frames setting".into()))?;
                settings.folder_frames = mode.into();
            }
            "language" => {
                let language = value
                    .as_str()
                    .filter(|s| matches!(*s, "system" | "en" | "zh-CN" | "de" | "ja"))
                    .ok_or_else(|| AppError::Validation("unknown language".into()))?;
                settings.language = language.into();
            }
            "contrast" => {
                let contrast = value
                    .as_str()
                    .filter(|s| matches!(*s, "system" | "standard" | "high"))
                    .ok_or_else(|| AppError::Validation("unknown contrast".into()))?;
                settings.contrast = contrast.into();
            }
            "viewer_background" => {
                let background = value
                    .as_str()
                    .filter(|s| matches!(*s, "checker" | "black" | "grey" | "white"))
                    .ok_or_else(|| AppError::Validation("unknown viewer background".into()))?;
                settings.viewer_background = background.into();
            }
            "accent" => {
                let accent = value
                    .as_str()
                    .filter(|s| matches!(*s, "system" | "localsr" | "custom"))
                    .ok_or_else(|| AppError::Validation("unknown accent".into()))?;
                settings.accent = accent.into();
            }
            "accent_custom" => {
                let hex = value
                    .as_str()
                    .and_then(crate::types::normalize_accent_hex)
                    .ok_or_else(|| {
                        AppError::Validation("accent colour must be a #rrggbb hex value".into())
                    })?;
                settings.accent_custom = hex;
            }
            "interface_scale" => {
                let scale = value
                    .as_u64()
                    .and_then(|n| u32::try_from(n).ok())
                    .filter(|n| matches!(*n, 100 | 110 | 125 | 150))
                    .ok_or_else(|| {
                        AppError::Validation(
                            "interface scale must be 100, 110, 125, or 150 percent".into(),
                        )
                    })?;
                settings.interface_scale = scale;
            }
            _ => {
                return Err(AppError::Validation(format!("unknown preference: {name}")));
            }
        }
        previous
    };
    if let Err(error) = state.write_settings() {
        // Shown and used must match what is on disk.
        if let Ok(mut settings) = lock(&state.settings) {
            *settings = previous;
        }
        return Err(error);
    }
    if name == "crash_reports" {
        let enabled = lock(&state.settings)?.crash_reports;
        crate::crash_reports::configure_hook(&state.paths, enabled);
    } else if name == "low_priority" {
        // A new default also ends the choice made in Advanced for this session.
        *lock(&state.run_low_priority)? = None;
        let enabled = lock(&state.settings)?.low_priority;
        crate::worker::apply_low_priority(state, enabled);
    } else if name == "keep_awake" {
        crate::stay_awake::sync(state);
    } else if name == "preview_patch" || name == "preview_patch_shown" {
        let settings = lock(&state.settings)?;
        if settings.preview_patch == "off" || !settings.preview_patch_shown {
            drop(settings);
            crate::patch_preview::switched_off(state);
        }
    } else if name == "suggestions" && !lock(&state.settings)?.suggestions {
        crate::autopilot::switched_off(state);
    } else if unpaused_for_hidden_tray {
        crate::worker::set_queue_paused_locked(state, false);
        crate::stay_awake::sync(state);
    }
    Ok(())
}

/// Store localized labels from the frontend for native menus, tray, dialogs, and notifications,
/// then refresh the menu bar and system tray when anything changed.
#[tauri::command]
pub fn set_native_strings(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    strings: std::collections::HashMap<String, String>,
) -> AppResult<()> {
    let changed = lock(&state.native_strings)?.update(strings);
    if changed {
        crate::native_menu::reconcile(&app);
        crate::tray::sync(&app);
    }
    Ok(())
}

/// Low priority for the work of this session, running and waiting jobs alike, without
/// changing the saved default.
#[tauri::command]
pub fn set_run_low_priority(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    enabled: bool,
) -> AppResult<()> {
    set_run_low_priority_checked(&state, enabled);
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn set_run_low_priority_checked(state: &AppState, enabled: bool) {
    if let Ok(mut choice) = state.run_low_priority.lock() {
        *choice = Some(enabled);
    }
    crate::worker::apply_low_priority(state, enabled);
}

#[tauri::command]
pub fn save_recipe(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    recipe: Recipe,
) -> AppResult<()> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    save_recipe_checked(&state, recipe)?;
    rebuild_presets_menu(&state, &app)?;
    emit_state_changed(&app);
    Ok(())
}

fn rebuild_presets_menu(state: &AppState, app: &AppHandle) -> AppResult<()> {
    let pins = lock(&state.settings)?.recipe_pins.clone();
    native_menu::rebuild(app, &lock(&state.recipes)?, &pins).map_err(|error| {
        AppError::Config(format!(
            "could not refresh the native presets menu: {error}"
        ))
    })
}

pub(crate) fn save_recipe_checked(state: &AppState, mut recipe: Recipe) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    recipe.name = recipe.name.trim().chars().take(60).collect();
    {
        let edit_entries = crate::editing::bundled_entries()?;
        let catalog = lock(&state.catalog)?;
        refuse_if_coming_soon(&catalog, edit_entries, &recipe.model_id)?;
        refuse_if_coming_soon(&catalog, edit_entries, &recipe.video_model_id)?;
        refuse_if_coming_soon(&catalog, edit_entries, &recipe.video_audio_model)?;
        if let Some(edit_id) = recipe.edit_model_id.as_deref() {
            refuse_if_coming_soon(&catalog, edit_entries, edit_id)?;
        }
        for stage in &recipe.stages {
            refuse_if_coming_soon(&catalog, edit_entries, &stage.model_id)?;
        }
        for stage in &recipe.step_stages {
            if let Some(model_id) = stage.chosen_model() {
                refuse_if_coming_soon(&catalog, edit_entries, model_id)?;
            }
        }
    }
    if recipe.task == "edit" && !recipe.name.is_empty() {
        let recipe = edit_recipe_checked(recipe)?;
        return store_recipe(state, recipe);
    }
    // The Edit fields belong to an Edit recipe only.
    recipe.edit_prompt = None;
    recipe.edit_model_id = None;
    recipe.edit_speed = None;
    recipe.edit_steps = None;
    recipe.edit_max_dimension = None;
    recipe.edit_seed = None;
    if recipe.name.is_empty()
        || !matches!(recipe.task.as_str(), "upscale" | "denoise" | "video")
        || !matches!(recipe.video_task.as_str(), "" | "upscale" | "denoise")
    {
        return Err(AppError::Validation(
            "recipe name or task is invalid".into(),
        ));
    }
    let steps = crate::steps::registry();
    if (!recipe.output_format.is_empty() && !output_format_is_valid(&recipe.output_format))
        || recipe
            .output_bit_depth
            .is_some_and(|depth| !matches!(depth, 8 | 16))
        || recipe
            .photo_bit_depth
            .as_deref()
            .is_some_and(|depth| !matches!(depth, "auto" | "8" | "16"))
        || (!recipe.video_container.is_empty()
            && !video_container_is_valid(&recipe.video_container))
        || (!recipe.video_codec.is_empty() && !video_codec_is_valid(&recipe.video_codec))
        || recipe
            .jpeg_quality
            .is_some_and(|value| !(1..=100).contains(&value))
        || recipe.video_crf.is_some_and(|value| value > 51)
        || recipe
            .deflicker_window
            .is_some_and(|value| !steps.param_int_in_range("deflicker", "deflicker_window", value))
        || (!recipe.video_interpolation.is_empty()
            && !interpolation_choice_is_valid(
                &recipe.video_interpolation,
                if recipe.video_interpolation_order.is_empty() {
                    "after_upscale"
                } else {
                    &recipe.video_interpolation_order
                },
            ))
    {
        return Err(AppError::Validation(
            "recipe contains unsupported output settings".into(),
        ));
    }
    if recipe.task != "video"
        && recipe.output_bit_depth == Some(16)
        && !recipe.output_format.is_empty()
        && !matches!(
            recipe.output_format.as_str(),
            "png" | "tif" | "dng" | "fits"
        )
    {
        return Err(AppError::Validation(
            "16-bit output is only supported for PNG and TIFF images.".into(),
        ));
    }
    if recipe.task != "upscale" {
        recipe.target_size = None;
    }
    if let Some(target) = &recipe.target_size {
        target
            .validate_for_format(&recipe.output_format)
            .map_err(|reason| AppError::Validation(format!("Size: {reason}.")))?;
    }
    validate_recipe_stages(&recipe)?;
    for stage in &mut recipe.step_stages {
        stage.mask_path = None;
    }
    validate_step_stages(&recipe.step_stages, None)?;
    if !recipe.custom_model_path.trim().is_empty() {
        state
            .grants
            .check_model_file(Path::new(&recipe.custom_model_path))?;
    }
    store_recipe(state, recipe)
}

/// An Edit recipe as it is stored: the instruction checked as an edit's (`editing::validate`),
/// a model id, the Quality only as `full` or `lightning`, and Steps, size and Seed as the
/// settings of the same names are checked. The fields every recipe has carry neutral values,
/// which an older LocalSR reads as a photo recipe and this one never reads for an edit.
fn edit_recipe_checked(recipe: Recipe) -> AppResult<Recipe> {
    let prompt = recipe.edit_prompt.as_deref().unwrap_or_default().trim();
    if prompt.is_empty() || prompt.chars().count() > 4000 || prompt.contains('\0') {
        return Err(AppError::Validation(
            "Describe the edit in 1–4000 characters.".into(),
        ));
    }
    let prompt = prompt.to_owned();
    if recipe
        .edit_model_id
        .as_deref()
        .is_none_or(|id| id.is_empty() || id.len() > 64)
    {
        return Err(AppError::Validation("Choose an editing model.".into()));
    }
    if recipe
        .edit_speed
        .as_deref()
        .is_some_and(|speed| speed.parse::<crate::protocol::EditSpeed>().is_err())
    {
        return Err(AppError::Validation("unknown edit quality".into()));
    }
    let steps = crate::steps::registry();
    let (Some(size), Some(step_count), Some(seed)) = (
        recipe.edit_max_dimension,
        recipe.edit_steps,
        recipe.edit_seed,
    ) else {
        return Err(AppError::Validation(
            "unsupported edit size, step count, seed or model".into(),
        ));
    };
    // Zero is Automatic, as in `validate_settings`; it is the window's default.
    if (size != 0 && !steps.param_has_int_choice("edit", "max_dimension", size))
        || !steps.param_ui_int_in_range("edit", "steps", step_count)
        || !steps.param_int_in_range("edit", "seed", seed)
    {
        return Err(AppError::Validation(
            "unsupported edit size, step count, seed or model".into(),
        ));
    }
    // Every other field a recipe has is at the value a new install has. LocalSR 0.6 and earlier
    // apply these fields when the recipe is chosen there and save them as settings, which their
    // `validate_settings` checks: with these values that save passes, and the recipe only
    // switches to Edit. Precision is FP32 because their check refuses the newer default, `auto`.
    // Nothing here names a file, so the recipe needs no permission either.
    let defaults = UiSettings::default();
    let neutral: Recipe = serde_json::from_value(json!({
        "id": recipe.id,
        "name": recipe.name,
        "task": "edit",
        "model_id": "",
        "output_scale": defaults.output_scale,
        "tile_size": defaults.tile_size,
        "halo": defaults.halo,
        "precision": "fp32",
        "safe_memory": defaults.safe_memory,
        "output_format": defaults.output_format,
    }))?;
    Ok(Recipe {
        edit_prompt: Some(prompt),
        edit_model_id: recipe.edit_model_id,
        edit_speed: recipe.edit_speed,
        edit_steps: recipe.edit_steps,
        edit_max_dimension: recipe.edit_max_dimension,
        edit_seed: recipe.edit_seed,
        ..neutral
    })
}

/// Add or replace a recipe and write it; a failed write leaves the recipes as they were.
fn store_recipe(state: &AppState, recipe: Recipe) -> AppResult<()> {
    let previous = {
        let mut recipes = lock(&state.recipes)?;
        let previous = recipes.clone();
        if let Some(existing) = recipes.iter_mut().find(|existing| existing.id == recipe.id) {
            *existing = recipe;
        } else {
            if recipes.len() >= crate::types::MAX_RECIPES {
                return Err(AppError::coded(
                    "errors.host.recipeLimitReached",
                    "Recipe limit reached.",
                ));
            }
            recipes.push(recipe);
        }
        previous
    };
    persist_or_restore(state, |state| {
        *state.recipes.lock().unwrap_or_else(|e| e.into_inner()) = previous
    })?;
    reconcile_persisted_grants(state)
}

/// Remove a recipe, and its id from the pins and the recent list, and write the change; a
/// failed write leaves the recipes and both lists as they were.
fn remove_recipe(state: &AppState, id: &str) -> AppResult<()> {
    let previous = {
        let mut recipes = lock(&state.recipes)?;
        let previous = recipes.clone();
        recipes.retain(|recipe| recipe.id != id);
        previous
    };
    let previous_lists = {
        let mut settings = lock(&state.settings)?;
        let previous = (settings.recipe_pins.clone(), settings.recipe_recent.clone());
        settings.recipe_pins.retain(|pin| pin != id);
        settings.recipe_recent.retain(|recent| recent != id);
        previous
    };
    persist_or_restore(state, |state| {
        *state.recipes.lock().unwrap_or_else(|e| e.into_inner()) = previous;
        let mut settings = state.settings.lock().unwrap_or_else(|e| e.into_inner());
        (settings.recipe_pins, settings.recipe_recent) = previous_lists;
    })?;
    reconcile_persisted_grants(state)
}

fn validate_recipe_stages(recipe: &Recipe) -> AppResult<()> {
    let steps = crate::steps::registry();
    let limits = steps.limits();
    if recipe.stages.is_empty() {
        // The frontend reconstructs recipes without stages from their top-level fields.
        return Ok(());
    }
    if recipe.stages.len() > limits.max_recipe_stages
        || recipe.stages.iter().any(|stage| {
            let step = steps.step_for_stage(&stage.kind, stage.fix.as_deref());
            let needs_model = step.is_none_or(|s| s.needs_model);
            (needs_model && stage.model_id.trim().is_empty())
                || !steps.is_recipe_stage_kind(&stage.kind)
                || stage.fidelity.is_some()
                || step.is_some_and(|s| {
                    steps
                        .validate_step_params(s, stage.params.as_ref())
                        .is_err()
                        || stage.mask_path.as_deref().is_some_and(|mask| {
                            !s.supports_mask || mask.trim().is_empty() || mask.contains('\0')
                        })
                })
        })
    {
        return Err(AppError::Validation(
            "recipe contains an invalid or unbounded stage list".into(),
        ));
    }

    // Recipes saved before several fixes name no fix; newer ones name it on each restoration.
    let mut fixes = HashSet::new();
    if recipe.stages.iter().any(|stage| {
        stage.fix.as_deref().is_some_and(|fix| {
            !steps.is_valid_fix_stage(fix)
                || !steps.is_fix_stage_kind(&stage.kind)
                || !fixes.insert(fix)
        })
    }) {
        return Err(AppError::Validation(
            "recipe fix kinds must be known, unique and on restoration stages".into(),
        ));
    }
    let kinds: Vec<&str> = recipe
        .stages
        .iter()
        .map(|stage| stage.kind.as_str())
        .collect();
    let valid = match recipe.task.as_str() {
        "upscale" => {
            let upscale = kinds.iter().position(|kind| *kind == "upscale");
            upscale.is_some_and(|index| {
                kinds.iter().filter(|kind| **kind == "upscale").count() == 1
                    && index <= limits.max_upscale_prefix_stages
                    && kinds[..index]
                        .iter()
                        .all(|kind| steps.is_fix_stage_kind(kind))
                    && kinds[index + 1..].is_empty()
            })
        }
        // Up to three fixes, then the Restore model itself, which is always a restore stage.
        "denoise" => kinds.split_last().is_some_and(|(last, before)| {
            *last == "restore"
                && before.len() <= limits.max_denoise_prefix_stages
                && before.iter().all(|kind| steps.is_fix_stage_kind(kind))
        }),
        "video" => {
            if recipe.video_task == "denoise" {
                kinds.split_last().is_some_and(|(last, before)| {
                    *last == "restore"
                        && before.len() <= limits.max_denoise_prefix_stages
                        && before.iter().all(|kind| steps.is_fix_stage_kind(kind))
                })
            } else {
                let primary = kinds
                    .iter()
                    .position(|kind| steps.is_video_primary_stage_kind(kind));
                primary.is_some_and(|index| {
                    kinds
                        .iter()
                        .filter(|kind| steps.is_video_primary_stage_kind(kind))
                        .count()
                        == 1
                        && index <= limits.max_video_upscale_prefix_stages
                        && kinds[..index]
                            .iter()
                            .all(|kind| steps.is_fix_stage_kind(kind))
                        && kinds[index + 1..].is_empty()
                })
            }
        }
        _ => false,
    };
    if !valid {
        return Err(AppError::Validation(
            "recipe stages do not match the selected task or stage order".into(),
        ));
    }
    Ok(())
}

#[tauri::command]
pub fn delete_recipe(state: State<'_, Arc<AppState>>, app: AppHandle, id: String) -> AppResult<()> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    delete_recipe_checked(&state, &id)?;
    rebuild_presets_menu(&state, &app)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn delete_recipe_checked(state: &AppState, id: &str) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    remove_recipe(state, id)
}

#[derive(Clone, Debug, Default, serde::Deserialize)]
#[serde(default)]
pub struct PlanJobOptions {
    pub using_temporal_video: Option<bool>,
    pub selected_video_model_id: Option<String>,
    pub edit_model_id: Option<String>,
    pub has_audio: Option<bool>,
    /// Steps that need paint, which the open photo has: Dust & scratches runs only for these.
    pub masked_steps: Vec<String>,
    /// The pixels of the photos the plan is for (`PlanOptions::source_sizes`).
    pub source_sizes: Vec<(u32, u32)>,
}

#[tauri::command]
pub fn plan_job(
    state: State<'_, Arc<AppState>>,
    settings: UiSettings,
    options: Option<PlanJobOptions>,
) -> AppResult<Vec<crate::job_plan::PlanStage>> {
    plan_job_checked(&state, settings, options.unwrap_or_default())
}

pub(crate) fn plan_job_checked(
    state: &AppState,
    settings: UiSettings,
    options: PlanJobOptions,
) -> AppResult<Vec<crate::job_plan::PlanStage>> {
    validate_step_stages(&settings.step_stages, None)?;
    let _ = state.reconcile_catalog_on_disk();
    let catalog = lock(&state.catalog)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let effective = crate::job_plan::with_listed_device(&settings, &capabilities);
    let steps = crate::steps::registry();
    let model_root = crate::state::effective_model_root(&state.paths, &effective);
    let edit_models = if effective.task == "edit" {
        crate::editing::catalog_in(&model_root)?
    } else {
        Vec::new()
    };
    let custom_edit = if effective.task == "edit" {
        crate::editing::custom_edit_model(&effective.custom_edit_model)
    } else {
        None
    };

    let video_id = options
        .selected_video_model_id
        .as_deref()
        .unwrap_or(&effective.selected_video_model_id);
    let selected_video_model = catalog
        .video_models
        .iter()
        .find(|model| !model.is_coming_soon() && model.model_id == video_id);
    let edit_id = options
        .edit_model_id
        .as_deref()
        .unwrap_or(&effective.edit_model_id);
    let edit_model = if edit_id == crate::editing::CUSTOM_EDIT_MODEL_ID {
        custom_edit.as_ref()
    } else {
        edit_models
            .iter()
            .find(|model| !model.is_coming_soon() && model.model_id == edit_id)
    };
    // Quick is offered for a catalog model whose family has an add-on, on an engine that
    // runs it (`editSpeedAddon` in lib/editing.ts).
    let edit_addons = if effective.task == "edit" {
        crate::editing::addons_in(&model_root)?
    } else {
        Vec::new()
    };
    let lightning_engine = lock(&state.engine)?.as_ref().is_some_and(|engine| {
        engine
            .features
            .iter()
            .any(|feature| feature == EDIT_LIGHTNING_FEATURE)
    });
    let edit_addon = edit_model
        .filter(|model| lightning_engine && model.model_id != crate::editing::CUSTOM_EDIT_MODEL_ID)
        .and_then(|model| {
            crate::editing::speed_addon(
                &edit_addons,
                &model.family,
                crate::editing::LIGHTNING_SPEED,
            )
        });
    let using_temporal_video = options
        .using_temporal_video
        .unwrap_or_else(|| crate::job_plan::default_using_temporal_video(&effective));

    let step_models = crate::editing::step_models_in(&model_root)?;
    let plan_options = crate::job_plan::PlanOptions {
        using_temporal_video,
        selected_video_model,
        edit_model,
        edit_addon,
        has_audio: options.has_audio,
        masked_steps: options.masked_steps,
        features: engine_features(state)?,
        step_models: &step_models,
        source_sizes: options.source_sizes,
    };
    Ok(crate::job_plan::resolve_plan(
        &catalog,
        steps,
        &effective,
        &plan_options,
    ))
}

#[tauri::command]
pub async fn start_jobs(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    input: StartBatchInput,
    timing_press_age_ms: Option<f64>,
) -> AppResult<()> {
    let now = Instant::now();
    let press = timing_press_age_ms
        .and_then(|age| Duration::try_from_secs_f64(age / 1000.0).ok())
        .and_then(|elapsed| now.checked_sub(elapsed))
        .unwrap_or(now);
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        if state
            .updates
            .installing
            .load(std::sync::atomic::Ordering::SeqCst)
        {
            return Err(AppError::coded(
                "errors.host.updateInstalling",
                "An update is being installed",
            ));
        }
        let _scheduler = lock(&state.scheduler)?;
        start_jobs_at(&state, input, press)?;
        worker::dispatch_next_locked(&state, &app)?;
        emit_state_changed(&app);
        Ok(())
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not start jobs: {error}")))?
}

#[cfg(test)]
pub(crate) fn start_jobs_checked(state: &AppState, input: StartBatchInput) -> AppResult<()> {
    start_jobs_at(state, input, Instant::now())
}

fn start_jobs_at(state: &AppState, mut input: StartBatchInput, press: Instant) -> AppResult<()> {
    if state
        .updates
        .installing
        .load(std::sync::atomic::Ordering::SeqCst)
    {
        return Err(AppError::coded(
            "errors.host.updateInstalling",
            "An update is being installed",
        ));
    }
    ensure_not_moving_models(state)?;
    let appending = input.append && lock(&state.database)?.has_inflight_jobs()?;
    let _ = state.reconcile_catalog_on_disk();
    if input.media_ids.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation("invalid batch size".into()));
    }
    input.device = resolve_device(state, &input.device)?;
    state.programs.check(&input.external_ffmpeg_path)?;
    if !input.output_directory.trim().is_empty()
        && input.launch_ids.is_empty()
        && input.video_range.is_none()
        && lock(&state.settings)?.output_location.unwrap_or_default()
            == crate::types::OutputLocation::Folder
    {
        state
            .grants
            .check_output_folder(Path::new(&input.output_directory))?;
    }

    // Do not hash the complete model library on the UI command path. A
    // SeedVR2 installation alone can exceed 6 GB; refreshing every catalog
    // entry here made a click on Start block the macOS event loop long enough
    // to show the spinning wait cursor. Catalog downloads are SHA-256 checked
    // before installation, catalog discovery is size-bounded, and
    // the isolated Python worker independently verifies risky pickle-based
    // image checkpoints immediately before deserializing the selected model.
    // A deliberate catalog refresh belongs on a background maintenance path,
    // never in this latency-sensitive command.

    let output_name_pattern = lock(&state.settings)?.output_name_pattern.clone();
    let batch_date = crate::name_pattern::local_date_yyyy_mm_dd();
    // Files that a launch (a plugin) asked to be saved in a folder of their own go there.
    let (launch_bindings, launch_media_paths) =
        validate_launch_outputs(state, &input.media_ids, &input.launch_ids)?;
    // A file whose other jobs wait or run is taken (EQ H-2); the same job twice is refused
    // when it is admitted.
    let media = {
        let database = lock(&state.database)?;
        let mut selected = Vec::new();
        for id in &input.media_ids {
            selected.push(database.get_media(id)?.ok_or_else(|| {
                AppError::coded(
                    "errors.host.mediaMissing",
                    "A selected media item no longer exists.",
                )
            })?);
        }
        selected
    };
    if media.is_empty() {
        return Err(AppError::coded(
            "errors.host.chooseAtLeastOneMedia",
            "Choose at least one media item.",
        ));
    }
    if !input.batch_mode && media.len() != 1 {
        return Err(AppError::coded(
            "errors.host.singleModeOneMedia",
            "Single mode accepts exactly one media item.",
        ));
    }

    if let Some(range) = input.video_range {
        validate_video_range(range, &input, &media)?;
    }
    for item in &media {
        state.grants.check_media_input(Path::new(&item.path))?;
        if item.probe_status == "failed" {
            return Err(AppError::Validation(format!(
                "{} could not be opened: {}",
                item.name, item.error
            )));
        }
        if item.probe_status != "ready" {
            return Err(AppError::Validation(format!(
                "the preview for {} is still being prepared",
                item.name
            )));
        }
        if !media_source_available(item) {
            return Err(AppError::Validation(format!(
                "{} is no longer available",
                item.name
            )));
        }
        let wants_video = input.task == "video";
        if wants_video != (item.kind == "video") {
            return Err(AppError::coded(
                "errors.host.taskMediaMismatch",
                "The chosen task does not match one or more media items.",
            ));
        }
    }
    // Prepare and resolve shared settings once only when at least one row uses them, leaving
    // `input` unnormalized so independent rows derive alpha promotion from the user's format.
    let shared = if media.iter().any(|item| item.own_settings.is_none()) {
        let mut shared_input = input.clone();
        omit_raw_denoise_for_non_raw_batch(state, &mut shared_input)?;
        prepare_start_input(state, &mut shared_input, StartScope::Job)?;
        let shared_selection = resolve_model_selection(state, &shared_input)?;
        validate_checkpoint_engine(&shared_selection, lock(&state.engine)?.as_ref())?;
        Some((shared_input, shared_selection))
    } else {
        None
    };
    // A step that needs paint runs on the photos that have it. A photo left with nothing to run
    // is not queued.
    let mut painted_inputs = Vec::with_capacity(media.len());
    // Files left out of this start, each with the reason and the message Start gives when no
    // file is left to run.
    let mut skipped: Vec<(String, String, String)> = Vec::new();
    for item in media {
        // A file with its own settings runs with them, checked like the shared ones; one that
        // cannot run blocks only itself.
        let (base_input, own_selection) = match &item.own_settings {
            None => (None, None),
            Some(own) => match own_start_input(state, &input, own) {
                Ok((own_input, own_selection)) => (Some(own_input), Some(own_selection)),
                Err(error) => {
                    let message = error.to_string();
                    skipped.push((item.id.clone(), message.clone(), message));
                    continue;
                }
            },
        };
        let base_input = base_input.as_ref().unwrap_or_else(|| {
            &shared
                .as_ref()
                .expect("shared settings prepared when used")
                .0
        });
        let photo_input = input_for_photo(state, base_input, &item, true)?;
        if photo_has_work(&photo_input) {
            let refusal = photo_size_refusal(&photo_input, &item);
            // One photo that cannot be written at this size and format is left out, and the
            // rest start.
            if let Some(reason) = refusal {
                skipped.push((
                    item.id.clone(),
                    skip_reason_sentence(&reason),
                    format!("Size: {reason}."),
                ));
                continue;
            }
            painted_inputs.push((item, photo_input, own_selection));
        }
    }
    if !painted_inputs.is_empty()
        && painted_inputs.iter().all(|(item, photo_input, _)| {
            photo_input.task == "video"
                && !item.has_audio
                && photo_input.video_clean_audio
                && (upscale_skips_sr(photo_input) || no_restore_model(photo_input))
                && photo_input.fix_stages.is_empty()
                && !(photo_input.video_model_id == "frame_by_frame"
                    && (photo_input.deflicker || photo_input.video_interpolation != "off"))
        })
    {
        return Err(AppError::coded(
            "errors.host.videoNoAudio",
            "Nothing to run: the selected video has no audio track.",
        ));
    }
    // A painted photo takes the Dust & scratches model with it; it is refused, not started
    // without it, while the model is missing.
    let mut runnable = Vec::with_capacity(painted_inputs.len());
    {
        let features = engine_features(state)?;
        let catalog = lock(&state.catalog)?;
        for (item, photo_input, own_selection) in painted_inputs {
            let extra = optional_step_models_for_media(
                &catalog,
                &state.model_root(),
                &features,
                &photo_input,
                Some(&item),
                None,
            )?;
            let base_selection = own_selection.as_ref().unwrap_or_else(|| {
                &shared
                    .as_ref()
                    .expect("shared settings prepared when used")
                    .1
            });
            let photo_selection = selection_with_step_models(base_selection, extra);
            runnable.push((item, photo_input, photo_selection));
        }
    }
    if runnable.is_empty() {
        // Every file that was asked for is left out: say why, as Start always did.
        if let Some((_, _, message)) = skipped.first() {
            return Err(AppError::Validation(message.clone()));
        }
        return Err(AppError::coded(
            "errors.host.paintMarksFirst",
            "Paint over the marks on a photo first.",
        ));
    }
    for (_, photo_input, photo_selection) in &mut runnable {
        apply_effective_tile_size(state, photo_input, photo_selection)?;
    }
    let destinations = Destinations::resolve(
        state,
        runnable.iter().map(|(media, ..)| media),
        &launch_bindings,
        !input.launch_ids.is_empty(),
        input.video_range.is_some(),
        &input.output_directory,
        input.ask_output_directory.as_deref(),
    )?;
    for (item, photo_input, _) in &runnable {
        check_output_room_with_pattern(
            &destinations.by_media[&item.id].path,
            photo_input,
            &output_name_pattern,
            &batch_date,
            platform_path_limit(),
        )?;
    }
    destinations.remember_picker_choice(state)?;
    let engine = lock(&state.engine)?.clone();
    let mut admitted = Vec::with_capacity(runnable.len());
    let database = lock(&state.database)?;
    let queued = database.admit_jobs(|reserved| {
        let mut space = OutputSpace::default();
        let jobs = runnable
            .iter()
            .map(
                |(item, photo_input, photo_selection)| -> AppResult<NewJob> {
                    let job_id = Uuid::new_v4().to_string();
                    admitted.push((item.path.clone(), job_id.clone()));
                    let launch_binding = launch_bindings.get(&item.id);
                    let launch_folder = if input.video_range.is_some() {
                        None
                    } else {
                        launch_binding.and_then(|binding| binding.folder.as_ref())
                    };
                    let destination = &destinations.by_media[&item.id];
                    let output = section_output_path_with_pattern(
                        &destination.path,
                        &item.path,
                        photo_input,
                        reserved,
                        &job_id,
                        &output_name_pattern,
                        &batch_date,
                    );
                    let mut request = build_job_request(
                        &job_id,
                        item,
                        &output,
                        &state.paths.work_root,
                        photo_input,
                        photo_selection,
                        engine.as_ref(),
                    )?;
                    if let crate::protocol::WorkerJobRequest::Job(ref mut job) = request {
                        job.expected_output_dir_identity = Some(destination.identity);
                        job.expected_source_file_identity = launch_binding
                            .and_then(|binding| binding.source_file_id)
                            .or_else(|| {
                                state
                                    .verified_media_identities
                                    .lock()
                                    .ok()
                                    .and_then(|map| map.get(&item.path).copied())
                            })
                            // The photo as it is now (EQ H-4), as for an edit.
                            .or_else(|| {
                                crate::verified_dir::regular_file_identity(Path::new(&item.path))
                                    .ok()
                            });
                    }
                    if let crate::protocol::WorkerJobRequest::Video(ref mut video) = request {
                        video.expected_output_dir_identity = Some(destination.identity);
                    }
                    let native = match photo_selection {
                        ModelSelection::Image { native_scale, .. } => u64::from(*native_scale),
                        ModelSelection::Temporal { .. } => 1,
                    };
                    let request = serde_json::to_value(request)?;
                    space.include(&request, item, native);
                    let job_ui = if launch_folder.is_some() {
                        ui_json(Some(&ResultUi {
                            launch_folder: true,
                            ..photo_input.ui.clone().unwrap_or_default()
                        }))?
                    } else {
                        ui_json(photo_input.ui.as_ref())?
                    };
                    Ok(NewJob {
                        chained_from: None,
                        id: job_id,
                        media_id: item.id.clone(),
                        request_json: request.to_string(),
                        ui_json: job_ui,
                    })
                },
            )
            .collect::<AppResult<Vec<_>>>()?;
        space.check()?;
        Ok(jobs)
    })?;
    destinations.record(&database);
    drop(database);
    hold_queued_models(state, &queued);
    if input.task != "video" {
        if let Some(mut timing) = state
            .photo_timings
            .as_ref()
            .and_then(|timing| timing.lock().ok())
        {
            for job in &queued {
                timing.admit_photo(&job.id, &job.media_id, press);
            }
        }
    }
    if !queued.is_empty() {
        crate::speed_probe::stop_for_start(state);
    }
    // The files left out are named on their rows until the next Start that names them.
    {
        let mut reasons = lock(&state.skip_reasons)?;
        for id in &input.media_ids {
            reasons.remove(id);
        }
        for (id, reason, _) in &skipped {
            reasons.insert(id.clone(), reason.clone());
        }
    }
    lock(&state.database)?.note_skipped(u32::try_from(skipped.len()).unwrap_or(u32::MAX));
    // Consume the launch plan ONLY after job admission succeeds, so failed checks never burn it.
    state
        .run_outputs
        .consume_for_media(&input.launch_ids, &launch_media_paths);
    // A launch's report covers the jobs its own start admitted.
    state.run_jobs.record(&input.launch_ids, &admitted);
    if !appending && lock(&state.runtime)?.active_job_id.is_empty() {
        worker::set_queue_paused_locked(state, false);
    }
    lock(&state.runtime)?.resumed_queued_jobs = 0;
    crate::stay_awake::sync(state);
    Ok(())
}

#[tauri::command]
pub fn reorder_queue(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_ids: Vec<String>,
) -> AppResult<Vec<String>> {
    let order = reorder_queue_checked(&state, &job_ids)?;
    emit_state_changed(&app);
    Ok(order)
}

fn reorder_queue_checked(state: &AppState, job_ids: &[String]) -> AppResult<Vec<String>> {
    let _scheduler = lock(&state.scheduler)?;
    crate::updates::ensure_not_installing(state)?;
    let dispatched = dispatched_queue_jobs(state)?;
    lock(&state.database)?.reorder_waiting_jobs(job_ids, &dispatched)
}

#[tauri::command]
pub fn remove_queued(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_id: String,
) -> AppResult<()> {
    remove_queued_checked(&state, &job_id)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn remove_queued_checked(state: &AppState, job_id: &str) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    crate::updates::ensure_not_installing(state)?;
    if dispatched_queue_jobs(state)?.iter().any(|id| id == job_id)
        || !lock(&state.database)?.remove_waiting_job(job_id)?
    {
        return Err(AppError::Validation(
            "Only a waiting job can be removed from the queue.".into(),
        ));
    }
    worker::tidy_before_dispatch(state);
    crate::stay_awake::sync(state);
    Ok(())
}

fn dispatched_queue_jobs(state: &AppState) -> AppResult<Vec<String>> {
    let mut ids = lock(&state.worker.cancellation)?.job_ids.clone();
    let runtime = lock(&state.runtime)?;
    ids.extend(runtime.active_batch_job_ids.iter().cloned());
    if !runtime.active_job_id.is_empty() {
        ids.push(runtime.active_job_id.clone());
    }
    Ok(ids)
}

/// A saved RAW step may outlive the RAW files in a batch. Leave it out before resolving models.
fn omit_raw_denoise_for_non_raw_batch(
    state: &AppState,
    input: &mut StartBatchInput,
) -> AppResult<()> {
    if !input
        .step_stages
        .iter()
        .any(|stage| stage.step == "raw_denoise")
    {
        return Ok(());
    }
    let database = lock(&state.database)?;
    for id in &input.media_ids {
        if database
            .get_media(id)?
            .is_some_and(|media| media.kind == "image" && is_raw_photo(&media.path))
        {
            return Ok(());
        }
    }
    input
        .step_stages
        .retain(|stage| stage.step != "raw_denoise");
    Ok(())
}

/// The engine feature that lets any step that takes a mask carry one (`supports_mask` in the
/// engine's registry); the window sees it as the host feature `step_areas`.
pub(crate) const STEP_AREAS_ENGINE_FEATURE: &str = "image_step_areas";

/// The start input as one photo runs it: a step that needs paint (Dust & scratches) gets the mask
/// drawn from that photo's strokes, or is left out when the photo has none. Without `draw` the
/// mask is named but not drawn (the time estimate, whose work profile leaves masks out).
fn input_for_photo(
    state: &AppState,
    input: &StartBatchInput,
    media: &crate::types::MediaItem,
    draw: bool,
) -> AppResult<StartBatchInput> {
    let steps = crate::steps::registry();
    let mut photo_input = input.clone();
    if media.kind == "video" {
        return Ok(photo_input);
    }
    let raw = is_raw_photo(&media.path);
    if photo_input.output_format == "dng" && !raw {
        // Only a camera RAW photo has the camera's colours a DNG keeps: any other photo of the
        // batch is saved as a 16-bit TIFF, as the plan says (`job_plan::NOT_RAW_FORMAT`).
        photo_input.output_format = crate::job_plan::NOT_RAW_FORMAT.into();
        photo_input.output_bit_depth = 16;
    }
    let fits = is_fits_photo(&media.path);
    if photo_input.output_format == "fits" && !fits {
        // Only a FITS photo keeps a FITS header: any other photo is saved as 16-bit TIFF (W-04).
        photo_input.output_format = crate::job_plan::NOT_FITS_FORMAT.into();
        photo_input.output_bit_depth = 16;
    }
    let resolved_depth = crate::job_plan::resolve_photo_bit_depth(
        &photo_input.output_format,
        photo_input.photo_bit_depth.as_deref(),
        photo_input.output_bit_depth,
        media.bits,
    );
    let has_16bit = engine_features(state)?
        .iter()
        .any(|feature| feature == "image_16bit");
    photo_input.output_bit_depth = if resolved_depth == 16
        && photo_input.photo_bit_depth.as_deref() == Some("auto")
        && photo_input.output_bit_depth != 16
        && matches!(photo_input.output_format.as_str(), "png" | "tif")
        && !has_16bit
    {
        8
    } else {
        resolved_depth
    };
    // The area a step works on: the photo's paint for it, drawn as a soft mask. A photo without
    // paint for a step runs it on the whole photo.
    let mut painted_area = false;
    for selection in &mut photo_input.fix_stages {
        if steps
            .step(&selection.fix)
            .is_some_and(crate::steps::StepDefinition::takes_area)
        {
            if let Some(mask) = step_mask_path(state, &media.id, &selection.fix, draw)? {
                selection.mask_path = Some(mask.to_string_lossy().into_owned());
                painted_area = true;
            }
        }
    }
    let mut kept = Vec::with_capacity(photo_input.step_stages.len());
    for mut selection in std::mem::take(&mut photo_input.step_stages) {
        if selection.step == "raw_denoise" && !raw {
            continue;
        }
        let step = steps.step(&selection.step);
        if step.is_some_and(|step| step.requires_mask) {
            let Some(mask) = step_mask_path(state, &media.id, &selection.step, draw)? else {
                if selection.step == "repair" {
                    let ui = photo_input.ui.get_or_insert_with(Default::default);
                    if !ui.skipped_before_start.iter().any(|s| s == "repair") {
                        ui.skipped_before_start.push("repair".into());
                    }
                }
                continue;
            };
            selection.mask_path = Some(mask.to_string_lossy().into_owned());
        } else if step.is_some_and(crate::steps::StepDefinition::takes_area) {
            if let Some(mask) = step_mask_path(state, &media.id, &selection.step, draw)? {
                selection.mask_path = Some(mask.to_string_lossy().into_owned());
                painted_area = true;
            }
        } else if step.is_some_and(|definition| definition.mask_edits_detection) {
            if let Some(mask) = step_mask_path(state, &media.id, &selection.step, draw)? {
                selection.mask_path = Some(mask.to_string_lossy().into_owned());
            }
        }
        kept.push(selection);
    }
    if painted_area
        && !engine_features(state)?
            .iter()
            .any(|feature| feature == STEP_AREAS_ENGINE_FEATURE)
    {
        return Err(AppError::Validation(format!(
            "{} has an area painted for a step, which this engine cannot run. Update LocalSR.",
            media.name
        )));
    }
    photo_input.step_stages = kept;
    Ok(photo_input)
}

/// Whether anything is left to run on a photo once the steps it has no paint for are gone.
/// Why Start leaves this photo out at this size and format, or None when it can run. The
/// estimate asks the same, so a photo Start skips is not counted in the time (A2-06).
fn photo_size_refusal(
    photo_input: &StartBatchInput,
    item: &crate::types::MediaItem,
) -> Option<String> {
    if let Some(target) = photo_input
        .target_size
        .as_ref()
        .filter(|_| photo_input.task == "upscale" && item.width > 0 && item.height > 0)
    {
        target
            .validate_for_photo(&photo_input.output_format, item.width, item.height)
            .err()
    } else if matches!(photo_input.task.as_str(), "upscale" | "denoise")
        && item.width > 0
        && item.height > 0
    {
        let scale = if photo_input.task == "denoise" {
            1
        } else {
            photo_input.output_scale.max(1)
        };
        crate::target_size::validate_scale_for_photo(
            &photo_input.output_format,
            scale,
            item.width,
            item.height,
        )
        .err()
    } else {
        None
    }
}

fn photo_has_work(input: &StartBatchInput) -> bool {
    input.task == "video"
        || !((no_restore_model(input) || upscale_skips_sr(input)) && !has_work_at_1x(input))
}

/// "Try again" after the host gave up restarting the inference engine.
#[tauri::command]
pub async fn retry_engine(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || worker::retry_engine(&state, &app))
        .await
        .map_err(|error| AppError::Worker(error.to_string()))?
}

/// Queue only the failed job again on CPU, keeping `settings.device_id` unchanged.
#[tauri::command]
pub async fn retry_job_on_cpu(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_id: String,
) -> AppResult<()> {
    retry_job_command(Arc::clone(&state), app, job_id, None).await
}

#[derive(Default, serde::Deserialize)]
pub struct RetryJobOptions {
    safe_memory: Option<bool>,
    scale: Option<u32>,
}

#[tauri::command]
pub async fn retry_job(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_id: String,
) -> AppResult<()> {
    retry_job_command(
        Arc::clone(&state),
        app,
        job_id,
        Some(RetryJobOptions::default()),
    )
    .await
}

#[tauri::command]
pub async fn retry_job_with(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    job_id: String,
    options: RetryJobOptions,
) -> AppResult<()> {
    retry_job_command(Arc::clone(&state), app, job_id, Some(options)).await
}

async fn retry_job_command(
    state: Arc<AppState>,
    app: AppHandle,
    job_id: String,
    options: Option<RetryJobOptions>,
) -> AppResult<()> {
    tauri::async_runtime::spawn_blocking(move || {
        let _scheduler = lock(&state.scheduler)?;
        if let Some(options) = options {
            retry_job_checked(&state, &job_id, Some(options))?;
        } else {
            retry_job_on_cpu_checked(&state, &job_id)?;
        }
        worker::dispatch_next_locked(&state, &app)?;
        emit_state_changed(&app);
        Ok(())
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not retry the job: {error}")))?
}

fn check_retry_checkpoint_consent(state: &AppState, request: &Value) -> AppResult<()> {
    let data = &request["data"];
    let approved = data["approved_checkpoint_sha256"].as_str();
    let allowed = data["allow_unverified_checkpoint"]
        .as_bool()
        .unwrap_or(false);
    if approved.is_none() && !allowed {
        return Ok(());
    }
    let confirm_again = || {
        AppError::Validation(
            "Confirm your own model again in the model library before retrying.".into(),
        )
    };
    let model_path = data["model_path"]
        .as_str()
        .filter(|path| !path.is_empty())
        .ok_or_else(confirm_again)?;
    let approved = approved.ok_or_else(confirm_again)?;
    let path = Path::new(model_path);
    state
        .grants
        .check_model_file(path)
        .map_err(|_| confirm_again())?;
    let digest = catalog::sha256_file(path).map_err(|_| confirm_again())?;
    if digest != approved || !checkpoint_approved(state, &digest)? {
        return Err(confirm_again());
    }
    Ok(())
}

/// Whether the user approved the checkpoint with `digest` in LocalSR: it is in the
/// settings' list and its seal verifies (checkpoint_approvals.rs).
pub(crate) fn checkpoint_approved(state: &AppState, digest: &str) -> AppResult<bool> {
    checkpoint_approved_for_build(state, digest, &crate::types::BuildInfo::current())
}

pub(crate) fn checkpoint_approved_for_build(
    state: &AppState,
    digest: &str,
    build: &crate::types::BuildInfo,
) -> AppResult<bool> {
    if !build.allows_unverified_checkpoint_approval() {
        return Ok(false);
    }
    let listed = lock(&state.settings)?
        .trusted_checkpoint_sha256
        .iter()
        .any(|item| item == digest);
    Ok(listed && crate::checkpoint_approvals::sealed(&state.paths, digest))
}

pub(crate) fn ensure_checkpoint_approval_allowed(build: &crate::types::BuildInfo) -> AppResult<()> {
    if !build.allows_unverified_checkpoint_approval() {
        return Err(AppError::Validation(
            "Unverified .pth, .pt, and .ckpt checkpoints cannot be approved in the Intel Mac edition. Use a catalog model or a .safetensors checkpoint."
                .into(),
        ));
    }
    Ok(())
}

/// Verify the queued row before dispatch and return its authorized output identity.
/// Every path must pass the current access checks. Own checkpoints also need current approval.
pub(crate) fn check_queued_request(
    state: &AppState,
    row_id: &str,
    request_json: &str,
) -> Result<crate::verified_dir::FileIdentity, &'static str> {
    check_queued_request_with_source(state, row_id, request_json, false)
}

pub(crate) fn check_pending_job(
    state: &AppState,
    job: &crate::database::PendingJob,
) -> Result<
    (
        crate::verified_dir::FileIdentity,
        Option<crate::verified_dir::FileIdentity>,
    ),
    &'static str,
> {
    if job.chained_from.is_none() {
        return check_queued_request(state, &job.id, &job.request_json)
            .map(|output| (output, None));
    }
    let source = verified_edit_output(state, job)?;
    let output = check_queued_request_with_source(state, &job.id, &job.request_json, true)?;
    Ok((output, Some(source)))
}

fn check_queued_request_with_source(
    state: &AppState,
    row_id: &str,
    request_json: &str,
    verified_edit_output: bool,
) -> Result<crate::verified_dir::FileIdentity, &'static str> {
    let mut request: Value =
        serde_json::from_str(request_json).map_err(|_| QUEUED_JOB_CANNOT_RUN)?;
    if request["data"]["job_id"].as_str() != Some(row_id)
        || !matches!(
            request["type"].as_str(),
            Some("job_request" | "video_job_request" | "edit_job_request")
        )
    {
        return Err(QUEUED_JOB_CANNOT_RUN);
    }
    if let Some(reason) = retired_faces_refusal(&request) {
        return Err(reason);
    }
    relocate_portable_request_paths(state, &mut request);
    let output_identity = queued_paths_allowed(state, row_id, &request, verified_edit_output)
        .ok_or(QUEUED_PATH_NOT_ALLOWED)?;
    if let Some(reason) = queued_engine_refusal(state, &request) {
        return Err(reason);
    }
    if let Some(reason) = queued_terms_refusal(&request) {
        return Err(reason);
    }
    if !queued_checkpoint_still_approved(state, &request) {
        return Err("Confirm your own model again in the model library before running this job.");
    }
    Ok(output_identity)
}

/// Authorize the exact saved PNG belonging to this queue row, without granting the output
/// folder or the file to any other job. The worker checks this inode again when it opens it.
fn verified_edit_output(
    state: &AppState,
    job: &crate::database::PendingJob,
) -> Result<crate::verified_dir::FileIdentity, &'static str> {
    let (output, edit_json) = lock(&state.database)
        .and_then(|db| db.completed_edit_for_upscale(&job.id))
        .map_err(|_| QUEUED_JOB_CANNOT_RUN)?
        .ok_or(crate::database::EDIT_FAILED)?;
    let edit: Value = serde_json::from_str(&edit_json).map_err(|_| QUEUED_JOB_CANNOT_RUN)?;
    let request: Value =
        serde_json::from_str(&job.request_json).map_err(|_| QUEUED_JOB_CANNOT_RUN)?;
    let path = Path::new(&output);
    if edit["type"] != "edit_job_request"
        || edit["data"]["job_id"].as_str() != job.chained_from.as_deref()
        || edit["data"]["output_path"].as_str() != Some(output.as_str())
        || request["type"] != "job_request"
        || request["data"]["image_path"].as_str() != Some(output.as_str())
        || !path.is_absolute()
        || !crate::grants::is_local_volume(path)
    {
        return Err(QUEUED_PATH_NOT_ALLOWED);
    }
    let parent = path.parent().ok_or(QUEUED_PATH_NOT_ALLOWED)?;
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or(QUEUED_PATH_NOT_ALLOWED)?;
    let directory = crate::verified_dir::VerifiedDirHandle::open_existing(parent)
        .map_err(|_| QUEUED_PATH_NOT_ALLOWED)?;
    let pinned = serde_json::from_value(edit["data"]["expected_output_dir_identity"].clone())
        .map_err(|_| QUEUED_PATH_NOT_ALLOWED)?;
    if directory.identity() != pinned {
        return Err(QUEUED_PATH_NOT_ALLOWED);
    }
    let (_, identity, _) = directory
        .open_regular_file_ro(name, false)
        .map_err(|_| "The edited photo is no longer available.")?;
    Ok(identity)
}

fn queued_terms_refusal(request: &Value) -> Option<&'static str> {
    if request["type"].as_str() != Some("edit_job_request") {
        return None;
    }
    let model_id = request["data"]["model_id"].as_str().unwrap_or_default();
    let requires_terms = crate::editing::bundled_entries()
        .ok()?
        .iter()
        .find(|entry| entry.model_id == model_id)
        .is_some_and(|entry| entry.terms_acceptance_required);
    (requires_terms && request["data"]["accepted_terms"].as_bool() != Some(true))
        .then_some("Review and accept this editing model's license before running this job.")
}

const RETIRED_PHOTO_FACES: &str = "Faces changed in 0.7.0. Start this photo again.";
const RETIRED_VIDEO_FACES: &str = "Faces changed in 0.7.0. Start this video again.";

fn retired_faces_refusal(request: &Value) -> Option<&'static str> {
    let has_retired_stage = request_jobs(request).into_iter().any(|data| {
        data["stages"]
            .as_array()
            .into_iter()
            .flatten()
            .any(|stage| {
                stage["kind"].as_str() == Some("face_restore")
                    || stage["step"].as_str() == Some("face_restore")
            })
    });
    if !has_retired_stage {
        return None;
    }
    match request["type"].as_str() {
        Some("video_job_request") => Some(RETIRED_VIDEO_FACES),
        _ => Some(RETIRED_PHOTO_FACES),
    }
}

fn relocate_portable_request_paths(state: &AppState, request: &mut Value) {
    let Some(copy) = state.paths.portable_copy.as_ref() else {
        return;
    };
    let relocate = |slot: &mut Value| {
        if let Some(relocated) = slot
            .as_str()
            .and_then(|raw| crate::portable_copy::relocated_in_data(copy, raw))
        {
            *slot = Value::String(relocated.to_string_lossy().into_owned());
        }
    };
    let relocate_job = |job: &mut serde_json::Map<String, Value>| {
        for key in [
            "model_path",
            "face_model_path",
            "bundle_dir",
            "interpolation_bundle_dir",
            "audio_denoise_bundle_dir",
            "mask_path",
        ] {
            if let Some(slot) = job.get_mut(key) {
                relocate(slot);
            }
        }
        if let Some(stages) = job.get_mut("stages").and_then(Value::as_array_mut) {
            for stage in stages.iter_mut().filter_map(Value::as_object_mut) {
                for key in ["model_path", "mask_path"] {
                    if let Some(slot) = stage.get_mut(key) {
                        relocate(slot);
                    }
                }
            }
        }
        if let Some(files) = job.get_mut("custom_files").and_then(Value::as_object_mut) {
            for slot in files.values_mut() {
                relocate(slot);
            }
        }
        if let Some(refs) = job.get_mut("reference_paths").and_then(Value::as_array_mut) {
            for slot in refs.iter_mut() {
                relocate(slot);
            }
        }
        if let Some(loras) = job.get_mut("user_loras").and_then(Value::as_array_mut) {
            for item in loras.iter_mut().filter_map(Value::as_object_mut) {
                if let Some(slot) = item.get_mut("path") {
                    relocate(slot);
                }
            }
        }
    };
    if request["type"] == "image_batch_request" {
        if let Some(jobs) = request["data"]
            .get_mut("jobs")
            .and_then(Value::as_array_mut)
        {
            for job in jobs.iter_mut().filter_map(Value::as_object_mut) {
                relocate_job(job);
            }
        }
    } else if let Some(job) = request.get_mut("data").and_then(Value::as_object_mut) {
        relocate_job(job);
    }
}

/// A queued request that asks for something the engine running now does not list: the
/// engine may have been switched since the job was queued, and an engine without the feature
/// would drop the field and run the job without it (or refuse the whole request). The same
/// checks as at queue time (`validate_slow_motion_engine`, `validate_stage_params_engine`,
/// `validate_photo_bundle_engine`, `validate_edit_placement_engine`, `validate_edit_expert`),
/// read from the request as it will be sent.
///
/// Lock order: `catalog` before `engine` (`prepare_start_input` holds both in one statement).
/// This check reads the engine's features into a copy and lets `engine` go before it takes
/// `catalog`, so the two are never held in the other order.
fn queued_engine_refusal(state: &AppState, request: &Value) -> Option<&'static str> {
    let Ok(features) = lock(&state.engine).map(|engine| {
        engine
            .as_ref()
            .map(|engine| engine.features.clone())
            .unwrap_or_default()
    }) else {
        return Some(QUEUED_JOB_CANNOT_RUN);
    };
    let has = |feature: &str| features.iter().any(|f| f == feature);
    let data = &request["data"];
    match request["type"].as_str() {
        Some("video_job_request") => (data["slow_motion"].as_bool() == Some(true)
            && !has(SLOW_MOTION_FEATURE))
        .then_some(SLOW_MOTION_UNSUPPORTED),
        Some("edit_job_request") => {
            if data["edit_exact_size"] == true && !has(crate::editing::EDIT_PREVIEW_FEATURE) {
                return Some(
                    "This engine cannot check the saved edit. Use the current engine or Upscale & restore.",
                );
            }
            // FLUX.2 klein 4B on the CPU needs an engine with the CPU route.
            let cpu_route =
                crate::editing::has_cpu_fallback(data["model_id"].as_str().unwrap_or(""));
            if data["device"] == "cpu"
                && (!crate::editing::request_runs_on_cpu(data)
                    || cpu_route && !has(crate::editing::CPU_FALLBACK_FEATURE))
            {
                return Some(
                    "This model needs an Apple or NVIDIA/AMD GPU. Use Mage-Flow on CPU or Upscale & restore.",
                );
            }
            if data["mask_path"]
                .as_str()
                .is_some_and(|mask| !mask.is_empty())
                && !has(EDIT_MASK_FEATURE)
            {
                return Some(EDIT_MASK_UNSUPPORTED);
            }
            if data["reference_paths"]
                .as_array()
                .is_some_and(|paths| !paths.is_empty())
                && !has(EDIT_REFERENCES_FEATURE)
            {
                return Some(EDIT_REFERENCES_UNSUPPORTED);
            }
            if data["user_loras"]
                .as_array()
                .is_some_and(|loras| !loras.is_empty())
                && !has(EDIT_USER_LORAS_FEATURE)
            {
                return Some(EDIT_USER_LORAS_UNSUPPORTED);
            }
            if data["expand"].is_object() && !has(EDIT_EXPAND_FEATURE) {
                return Some(EDIT_EXPAND_UNSUPPORTED);
            }
            let placed = |key: &str| data[key].as_str().is_some_and(|value| value != "auto");
            if (placed("edit_text_encoder") || placed("edit_vae")) && !has(EDIT_PLACEMENT_FEATURE) {
                return Some(EDIT_PLACEMENT_UNSUPPORTED);
            }
            let expert = data["edit_vram_limit_mb"]
                .as_u64()
                .is_some_and(|mb| mb != 0)
                || data["edit_allow_any_size"].as_bool() == Some(true)
                || data["edit_allow_over_minimum"].as_bool() == Some(true);
            (expert && !has(EDIT_EXPERT_FEATURE)).then_some(EDIT_EXPERT_UNSUPPORTED)
        }
        Some("job_request") => {
            let stages: Vec<&Value> = data["stages"].as_array().into_iter().flatten().collect();
            let weakened = stages.iter().any(|stage| {
                stage["fix"].is_string()
                    && stage["params"][FIX_STRENGTH_PARAM]
                        .as_f64()
                        .is_some_and(|strength| strength < 1.0)
            });
            if weakened && !has(FIX_STRENGTH_FEATURE) {
                return Some(FIX_STRENGTH_UNSUPPORTED);
            }
            // The area of a step is a mask the engine must know to read (an older engine
            // refuses the request, or runs the step on the whole photo).
            let painted_area = stages.iter().any(|stage| {
                stage["mask_path"]
                    .as_str()
                    .is_some_and(|mask| !mask.is_empty())
                    && stage["step"]
                        .as_str()
                        .or(stage["fix"].as_str())
                        .is_some_and(|step| {
                            crate::steps::registry()
                                .step(step)
                                .is_some_and(crate::steps::StepDefinition::takes_area)
                        })
            });
            if painted_area && !has(STEP_AREAS_ENGINE_FEATURE) {
                return Some(STEP_AREAS_UNSUPPORTED);
            }
            let catalog = lock(&state.catalog).ok()?;
            stages.iter().find_map(|stage| {
                let bundle = crate::catalog::photo_model(&catalog, stage["model_id"].as_str()?)?;
                let (feature, message) = photo_bundle_feature(bundle);
                (!has(feature)).then_some(message)
            })
        }
        _ => None,
    }
}

const QUEUED_JOB_CANNOT_RUN: &str = "This job cannot run. Add it to the queue again.";
const QUEUED_PATH_NOT_ALLOWED: &str =
    "This file is no longer in a folder LocalSR may use. Add it again.";
const QUEUED_SOURCE_CHANGED: &str = " was changed or moved after this job was added. Add it again.";

/// The code of a reason a queued job was not sent (EQ-7), read from the text the job was
/// failed with: the window shows its own sentence for it. None for any other error.
pub(crate) fn queued_refusal_code(error: &str) -> Option<&'static str> {
    if error == QUEUED_PATH_NOT_ALLOWED {
        Some("path_not_allowed")
    } else if error == QUEUED_JOB_CANNOT_RUN {
        Some("cannot_run")
    } else if error.ends_with(QUEUED_SOURCE_CHANGED) && error.len() > QUEUED_SOURCE_CHANGED.len() {
        Some("source_changed")
    } else {
        None
    }
}

/// Whether every file and folder a queued request has the engine read passes the checks
/// LocalSR makes now, the same ones Start makes: the photo or video is media the user added,
/// a stage mask is one the host drew or media the user added, a reference image is media the
/// user added or a copy the host made of one, and each model, bundle and own file is in a
/// model folder or was chosen by the user. An empty or missing field names
/// nothing. Admission authorizes the recorded output folder for this job, so changing Save
/// to cannot revoke it, including after a restart. Scratch preparation verifies a directory
/// identity if admission captured one. The folders the host makes for the job
/// (`cancellation::prepare`, `offer_step_files`) and the programs (`use_current_programs`)
/// are set when the job is sent, whatever the queue file holds.
fn queued_paths_allowed(
    state: &AppState,
    row_id: &str,
    request: &Value,
    verified_edit_output: bool,
) -> Option<crate::verified_dir::FileIdentity> {
    use crate::verified_dir::{FileIdentity, VerifiedDirHandle};

    let data = &request["data"];
    let output_key = if request["type"] == "video_job_request" {
        "output_video_path"
    } else {
        "output_path"
    };
    let output = Path::new(data[output_key].as_str()?);
    if !output.is_absolute() || !crate::grants::is_local_volume(output) {
        return None;
    }
    output.file_name()?;
    let parent = output.parent()?;
    let identity = VerifiedDirHandle::open_existing(parent).ok()?.identity();
    let pinned =
        serde_json::from_value::<FileIdentity>(data["expected_output_dir_identity"].clone())
            .is_ok_and(|expected| expected == identity);
    if !pinned {
        // Old rows may have no pin. Recheck the current grant and pass the identity
        // of the same directory to scratch creation and publication.
        let granted = state
            .grants
            .check_output_folder(parent)
            .ok()
            .and_then(|path| VerifiedDirHandle::open_existing(&path).ok())
            .is_some_and(|directory| directory.identity() == identity);
        if !granted && !is_section_output(state, request, identity) {
            return None;
        }
    }
    let named = |value: &'_ Value| -> Option<PathBuf> {
        value
            .as_str()
            .filter(|path| !path.is_empty())
            .map(PathBuf::from)
    };
    let stages: Vec<&Value> = data["stages"].as_array().into_iter().flatten().collect();
    let inputs = (verified_edit_output
        || named(&data["image_path"])
            .is_none_or(|path| state.grants.check_media_input(&path).is_ok()))
        && named(&data["video_path"])
            .is_none_or(|path| state.grants.check_media_input(&path).is_ok());
    let masks = stages
        .iter()
        .filter_map(|stage| named(&stage["mask_path"]))
        .chain(named(&data["mask_path"]))
        .all(|path| mask_allowed(state, &path));
    let models = request_model_paths(request)
        .iter()
        .all(|path| state.grants.check_queued_model_path(path, row_id).is_ok());
    let references = data["reference_paths"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(named)
        .all(|path| reference_allowed(state, &path));
    (inputs && masks && models && references).then_some(identity)
}

fn is_section_output(
    state: &AppState,
    request: &Value,
    identity: crate::verified_dir::FileIdentity,
) -> bool {
    crate::results::is_section_request(request)
        && crate::verified_dir::VerifiedDirHandle::open_existing(&state.paths.sections_root)
            .is_ok_and(|directory| directory.identity() == identity)
}

/// Every model file and folder a request has the engine read: its model, face model and
/// bundles, each stage's model and your own edit model's files. Empty fields name nothing.
fn request_model_paths(request: &Value) -> Vec<PathBuf> {
    let data = &request["data"];
    [
        "model_path",
        "face_model_path",
        "bundle_dir",
        "interpolation_bundle_dir",
        "audio_denoise_bundle_dir",
    ]
    .iter()
    .map(|key| &data[*key])
    .chain(
        data["stages"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|stage| &stage["model_path"]),
    )
    .chain(
        data["custom_files"]
            .as_object()
            .into_iter()
            .flat_map(|files| files.values()),
    )
    .chain(
        data["user_loras"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|entry| &entry["path"]),
    )
    .filter_map(Value::as_str)
    .filter(|path| !path.is_empty())
    .map(PathBuf::from)
    .collect()
}

/// Keeps your own model files that the jobs just queued name usable for those jobs while
/// they wait, also after the settings stop naming them (EQ-5, `GrantRegistry::
/// hold_models_for_job`). CPU retry checks the stored model paths against current grants
/// before admission. The registry only holds files with an active individual file grant.
fn hold_queued_models(state: &AppState, queued: &[NewJob]) {
    for job in queued {
        if let Ok(request) = serde_json::from_str::<Value>(&job.request_json) {
            state
                .grants
                .hold_models_for_job(&job.id, &request_model_paths(&request));
        }
    }
}

/// A photo replaced, moved or deleted since its job was queued (EQ H-4). A photo job or an
/// edit pins the photo's file identity when it is queued; when its turn comes, another file
/// at that path, or none, fails the job unsent with a sentence that names the photo. Asked
/// only after `check_queued_request` passed, so the path is one LocalSR may read.
pub(crate) fn queued_source_changed(request_json: &str) -> Option<String> {
    let request: Value = serde_json::from_str(request_json).ok()?;
    let data = &request["data"];
    let pinned = data
        .get("expected_source_file_identity")
        .filter(|pinned| !pinned.is_null())?;
    let path = Path::new(data["image_path"].as_str()?);
    let unchanged = serde_json::from_value::<crate::verified_dir::FileIdentity>(pinned.clone())
        .ok()
        .zip(crate::verified_dir::regular_file_identity(path).ok())
        .is_some_and(|(pinned, now)| pinned == now);
    let name = path
        .file_name()
        .map_or_else(|| "The photo".into(), |name| name.to_string_lossy());
    (!unchanged).then(|| format!("{name}{QUEUED_SOURCE_CHANGED}"))
}

/// A reference image the person added, or a copy the host made of one when the edit was
/// queued (`reference_copies::is_copy`: a plain single-link file one folder down in the
/// host's own folder), never a file because the queue file names it.
fn reference_allowed(state: &AppState, reference: &Path) -> bool {
    state.grants.check_media_input(reference).is_ok()
        || crate::reference_copies::is_copy(&state.paths.next_root, reference)
}

/// A stage mask the host drew for a photo (`step_mask_path`), or media the user added.
fn mask_allowed(state: &AppState, mask: &Path) -> bool {
    if state.grants.check_media_input(mask).is_ok() {
        return true;
    }
    let drawn = crate::repair_mask::masks_root(&state.paths.next_root);
    crate::grants::is_local(&mask.to_string_lossy())
        && matches!(
            (crate::grants::resolve_path(mask), crate::grants::resolve_path(&drawn)),
            (Ok(mask), Ok(drawn)) if mask.starts_with(&drawn)
        )
}

/// The programs the engine runs for a queued job are the ones LocalSR resolves when it
/// sends the job, never paths the queue file holds: an edit runs the editing runtime
/// `edit_runtime` accepts now (one chosen in LocalSR's file dialog, otherwise the one
/// LocalSR found) and, in Quick, the Lightning file installed now (an edit with your own
/// model runs in Best); a video the FFmpeg the settings name, or none. An error fails the
/// job.
pub(crate) fn use_current_programs(state: &AppState, message: &mut Value) -> AppResult<()> {
    relocate_portable_request_paths(state, message);
    let kind = message["type"].as_str().unwrap_or_default().to_owned();
    let Some(data) = message.get_mut("data").and_then(Value::as_object_mut) else {
        return Err(AppError::Validation(QUEUED_JOB_CANNOT_RUN.into()));
    };
    match kind.as_str() {
        "video_job_request" => {
            let ffmpeg = lock(&state.settings)?.external_ffmpeg_path.clone();
            if ffmpeg.is_empty() {
                data.remove("external_ffmpeg");
            } else {
                data.insert("external_ffmpeg".into(), Value::String(ffmpeg));
            }
        }
        "edit_job_request" => {
            // Checked from the text first: a path on a share is not resolved unless granted.
            let named = data
                .get("runtime_path")
                .and_then(Value::as_str)
                .filter(|path| !path.is_empty() && state.edit_programs.check(path).is_ok())
                .unwrap_or_default()
                .to_owned();
            let runtime = edit_runtime(state, &named)?;
            data.insert(
                "runtime_path".into(),
                Value::String(runtime.to_string_lossy().into_owned()),
            );
            // Your own edit model has no Quick (`editing::validate`): it runs in Best.
            if data.get("model_id").and_then(Value::as_str)
                == Some(crate::editing::CUSTOM_EDIT_MODEL_ID)
            {
                data.remove("speed");
            }
            // A Quick edit loads the Lightning file installed now; a Best edit names none.
            if data.get("speed").and_then(Value::as_str) == Some("lightning") {
                let family = match data.get("family").and_then(Value::as_str) {
                    Some(family) => family.to_owned(),
                    None => {
                        let model_id = data
                            .get("model_id")
                            .and_then(Value::as_str)
                            .unwrap_or_default();
                        crate::editing::catalog_in(&state.model_root())?
                            .into_iter()
                            .find(|model| model.model_id == model_id)
                            .map(|model| model.family)
                            .ok_or_else(|| AppError::Validation(QUEUED_JOB_CANNOT_RUN.into()))?
                    }
                };
                let lora = lightning_lora_path(state, &family)?;
                data.insert(
                    "lightning_lora_path".into(),
                    Value::String(lora.to_string_lossy().into_owned()),
                );
            } else {
                data.remove("lightning_lora_path");
            }
            // An Expand edit loads the add-on installed now (and only while Labs has it on).
            if data.get("expand").is_some_and(|expand| !expand.is_null()) {
                let family = data
                    .get("model_id")
                    .and_then(Value::as_str)
                    .and_then(|model_id| {
                        crate::editing::catalog_in(&state.model_root())
                            .ok()?
                            .into_iter()
                            .find(|model| model.model_id == model_id)
                            .map(|model| model.family)
                    })
                    .ok_or_else(|| AppError::Validation(QUEUED_JOB_CANNOT_RUN.into()))?;
                let lora = expand_lora_path(state, &family)?;
                data.insert(
                    "expand_lora_path".into(),
                    Value::String(lora.to_string_lossy().into_owned()),
                );
                match expand_upscale_model_path(state)? {
                    Some(path) => {
                        data.insert("expand_upscale_model_path".into(), Value::String(path));
                    }
                    None => {
                        data.remove("expand_upscale_model_path");
                    }
                }
            } else {
                data.remove("expand_lora_path");
                data.remove("expand_upscale_model_path");
            }
        }
        "job_request" => {
            refresh_step_models(state, data)?;
            refresh_photo_bundle(state, data)?;
        }
        "image_batch_request" => {
            for job in data
                .get_mut("jobs")
                .and_then(Value::as_array_mut)
                .into_iter()
                .flatten()
                .filter_map(Value::as_object_mut)
            {
                refresh_step_models(state, job)?;
                refresh_photo_bundle(state, job)?;
            }
        }
        _ => {}
    }
    Ok(())
}

/// A photo job queued with a model on a step stage (Low light's HVI-CIDNet, the background's
/// BiRefNet, MI-GAN on Dust & scratches, which runs without one, and Reflections' WindowSeat
/// size, whose folder is sent) is sent with the path of the installed catalog entry as it is
/// now, never the path it was queued with. A model that was removed since fails the job with
/// the start's text.
fn refresh_step_models(
    state: &AppState,
    job: &mut serde_json::Map<String, Value>,
) -> AppResult<()> {
    let steps = crate::steps::registry();
    let catalog = lock(&state.catalog)?;
    for stage in job
        .get_mut("stages")
        .and_then(Value::as_array_mut)
        .into_iter()
        .flatten()
        .filter_map(Value::as_object_mut)
    {
        let Some((step, _)) = stage
            .get("step")
            .and_then(Value::as_str)
            .and_then(|id| steps.step_stage(id))
        else {
            continue;
        };
        let Some(id) = stage
            .get("model_id")
            .and_then(Value::as_str)
            .filter(|id| !id.is_empty())
        else {
            continue;
        };
        if step.native_bundle {
            let (_, folder) = installed_step_bundle(&state.model_root(), step, id, None)?;
            stage.insert("model_path".into(), Value::String(folder));
            continue;
        }
        if step.id == REMOVE_STEP && id != INPAINT_MODEL_ID {
            // Remove objects' generative fill: the bundle's folder as it is installed now.
            let model_root = state.model_root();
            let folder = removal_bundles(&model_root)?
                .into_iter()
                .find(|model| model.model_id == id && model.installed)
                .map(|model| model_root.join(&model.family))
                .ok_or_else(|| AppError::Validation(REQUIRED_MODELS_MISSING.into()))?;
            stage.insert(
                "model_path".into(),
                Value::String(folder.to_string_lossy().into_owned()),
            );
            continue;
        }
        let path = catalog
            .models
            .iter()
            .find(|model| model.model_id == id && crate::job_plan::serves_step(model, step))
            .and_then(|model| model.installed_path.as_deref().filter(|_| model.installed))
            .filter(|path| !path.is_empty())
            .ok_or_else(|| AppError::Validation(REQUIRED_MODELS_MISSING.into()))?;
        stage.insert("model_path".into(), Value::String(path.to_owned()));
    }
    Ok(())
}

/// A photo job queued with a photo bundle as its main model (Kandinsky ImageSR) is sent with
/// the bundle directory of the installed catalog entry as it is now, on its main stage and as
/// the job's model, never the path it was queued with. A bundle removed since fails the job
/// with the start's text.
fn refresh_photo_bundle(
    state: &AppState,
    job: &mut serde_json::Map<String, Value>,
) -> AppResult<()> {
    let catalog = lock(&state.catalog)?;
    let Some(stages) = job.get_mut("stages").and_then(Value::as_array_mut) else {
        return Ok(());
    };
    let mut current = None;
    for stage in stages.iter_mut().filter_map(Value::as_object_mut) {
        let Some(bundle) = stage
            .get("model_id")
            .and_then(Value::as_str)
            .and_then(|id| crate::catalog::photo_model(&catalog, id))
        else {
            continue;
        };
        let path = bundle
            .installed_path
            .as_deref()
            .filter(|path| bundle.installed && !path.is_empty())
            .ok_or_else(|| AppError::Validation(REQUIRED_MODELS_MISSING.into()))?;
        stage.insert("model_path".into(), Value::String(path.to_owned()));
        current = Some(path.to_owned());
    }
    if let Some(path) = current {
        job.insert("model_path".into(), Value::String(path));
    }
    Ok(())
}

/// Whether a queued request that names an approved pickle-based checkpoint still carries
/// an approval the user made: the digest it names must be approved now. The engine loads
/// only the file with that digest.
pub(crate) fn queued_checkpoint_still_approved(state: &AppState, request: &Value) -> bool {
    request_jobs(request).into_iter().all(|data| {
        data["approved_checkpoint_sha256"]
            .as_str()
            .is_none_or(|digest| checkpoint_approved(state, digest).unwrap_or(false))
    })
}

/// A queued request lets the engine load pickle-based checkpoints only through an
/// approved digest: every job without one (`request_jobs`) is sent with the general
/// permission off. Other requests have no such field (worker-protocol.schema.json), and
/// an engine LocalSR starts takes it as off for them.
pub(crate) fn withdraw_unapproved_checkpoint_permission(message: &mut Value) {
    let batch = match message["type"].as_str() {
        Some("job_request" | "video_job_request") => false,
        Some("image_batch_request") => true,
        _ => return,
    };
    let data = &mut message["data"];
    let jobs: Vec<&mut Value> = if batch {
        data.get_mut("jobs")
            .and_then(Value::as_array_mut)
            .map(|jobs| jobs.iter_mut().collect())
            .unwrap_or_default()
    } else {
        vec![data]
    };
    for job in jobs {
        if job["approved_checkpoint_sha256"].as_str().is_none() {
            if let Some(job) = job.as_object_mut() {
                job.insert("allow_unverified_checkpoint".into(), Value::Bool(false));
            }
        }
    }
}

/// The jobs a request runs: a photo batch lists them in `data.jobs`; any other request is
/// one job, its `data`, whatever fields that holds.
fn request_jobs(request: &Value) -> Vec<&Value> {
    if request["type"] == "image_batch_request" {
        return request["data"]["jobs"]
            .as_array()
            .map(|jobs| jobs.iter().collect())
            .unwrap_or_default();
    }
    vec![&request["data"]]
}

pub(crate) fn retry_job_on_cpu_checked(state: &AppState, job_id: &str) -> AppResult<()> {
    retry_job_checked(state, job_id, None)
}

pub(crate) fn retry_job_checked(
    state: &AppState,
    job_id: &str,
    options: Option<RetryJobOptions>,
) -> AppResult<()> {
    if state
        .updates
        .installing
        .load(std::sync::atomic::Ordering::SeqCst)
    {
        return Err(AppError::coded(
            "errors.host.updateInstalling",
            "An update is being installed",
        ));
    }
    ensure_not_moving_models(state)?;
    let cpu_device = options
        .is_none()
        .then(|| resolve_device(state, "cpu"))
        .transpose()?;
    let (source, failed_children) = {
        let db = lock(&state.database)?;
        let source = db.job_for_cpu_retry(job_id)?.ok_or_else(|| {
            AppError::coded(
                "errors.host.failedJobNotFound",
                "The failed job could not be found.",
            )
        })?;
        let children = if source.status == "failed" {
            db.failed_chained_children(job_id)?
        } else {
            Vec::new()
        };
        (source, children)
    };
    if source.status != "failed" {
        return Err(AppError::Validation(
            if cpu_device.is_some() {
                "Only a failed job can be retried on CPU."
            } else {
                "Only a failed job can be retried."
            }
            .into(),
        ));
    }
    let mut request: Value = serde_json::from_str(&source.request_json)?;
    if let Some(reason) = retired_faces_refusal(&request) {
        return Err(AppError::Validation(reason.into()));
    }
    relocate_portable_request_paths(state, &mut request);
    // The stored request carries the approval it was started with; an own checkpoint
    // that can run code must still be granted and approved as it is now.
    check_retry_checkpoint_consent(state, &request)?;
    // This request came from SQLite. A retry cannot inherit the old row's holds:
    // only active model-file or model-directory grants can authorize a new job.
    for path in request_model_paths(&request) {
        state.grants.check_model_path(&path)?;
    }
    let mut checked_children = Vec::with_capacity(failed_children.len());
    for child in failed_children {
        if child.media_id != source.media_id {
            return Err(AppError::Validation(QUEUED_JOB_CANNOT_RUN.into()));
        }
        let mut child_request: Value = serde_json::from_str(&child.request_json)?;
        if child_request["type"].as_str() != Some("job_request") {
            return Err(AppError::Validation(QUEUED_JOB_CANNOT_RUN.into()));
        }
        if let Some(reason) = retired_faces_refusal(&child_request) {
            return Err(AppError::Validation(reason.into()));
        }
        relocate_portable_request_paths(state, &mut child_request);
        check_retry_checkpoint_consent(state, &child_request)?;
        for path in request_model_paths(&child_request) {
            state.grants.check_model_path(&path)?;
        }
        checked_children.push((child, child_request));
    }
    let database = lock(&state.database)?;
    let request_type = request["type"].as_str().unwrap_or("");
    let output_key = match request_type {
        "job_request" => "output_path",
        "video_job_request" => "output_video_path",
        "edit_job_request" if cpu_device.is_some() => {
            return Err(AppError::coded(
                "errors.host.editRequiresGpu",
                "Image editing requires a GPU.",
            ));
        }
        "edit_job_request" => "output_path",
        _ => {
            return Err(AppError::coded(
                "errors.host.jobTypeCannotRetry",
                "This job type cannot be retried.",
            ));
        }
    };
    let media = database.get_media(&source.media_id)?.ok_or_else(|| {
        AppError::coded(
            "errors.host.sourceMediaMissing",
            "The source media item no longer exists.",
        )
    })?;
    if source.chained_from.is_none() {
        state.grants.check_media_input(Path::new(&media.path))?;
        if media.probe_status != "ready" || !media_source_available(&media) {
            return Err(AppError::coded_with(
                "errors.host.mediaNotAvailable",
                json!({ "name": media.name }),
                format!("{} is no longer available", media.name),
            ));
        }
    }
    let original_output = request["data"][output_key]
        .as_str()
        .filter(|path| !path.trim().is_empty())
        .ok_or_else(|| AppError::Validation("The failed job has no output path.".into()))?
        .to_owned();
    let from_launch =
        serde_json::from_str::<ResultUi>(&source.ui_json).is_ok_and(|ui| ui.launch_folder);
    if from_launch {
        return Err(AppError::Validation(
            "This job saved its result in the folder a plugin asked for, which is used only once. Start the photo again, from the plugin or in LocalSR.".into(),
        ));
    }
    let output_path = Path::new(&original_output);
    let dir_identity = verify_retry_output_directory(state, &request, &media, output_path)?;
    request["data"]["expected_output_dir_identity"] = serde_json::to_value(dir_identity)?;
    let mut prepared_children = Vec::with_capacity(checked_children.len());
    for (child, mut child_request) in checked_children {
        let child_from_launch =
            serde_json::from_str::<ResultUi>(&child.ui_json).is_ok_and(|ui| ui.launch_folder);
        if child_from_launch {
            return Err(AppError::Validation(
                "This job saved its result in the folder a plugin asked for, which is used only once. Start the photo again, from the plugin or in LocalSR.".into(),
            ));
        }
        let child_original_output = child_request["data"]["output_path"]
            .as_str()
            .filter(|path| !path.trim().is_empty())
            .ok_or_else(|| AppError::Validation("The failed job has no output path.".into()))?
            .to_owned();
        let child_output_path = PathBuf::from(&child_original_output);
        let child_dir_identity =
            verify_retry_output_directory(state, &child_request, &media, &child_output_path)?;
        child_request["data"]["expected_output_dir_identity"] =
            serde_json::to_value(child_dir_identity)?;
        if let Some(fields) = child_request["data"].as_object_mut() {
            fields.remove("expected_source_file_identity");
        }
        prepared_children.push((child, child_request, child_output_path));
    }
    let old_scale = request["data"]["output_scale"].as_u64();
    let had_target_size = request["data"]
        .get("target_size")
        .is_some_and(|value| !value.is_null());
    let new_scale = options.as_ref().and_then(|opts| opts.scale);
    let default_options = RetryJobOptions::default();
    apply_retry_options(
        &mut request,
        &media,
        options.as_ref().unwrap_or(&default_options),
        source.chained_from.is_some(),
    )?;
    let retry_base_output = match new_scale {
        Some(scale) => {
            let input_path = request["data"]["image_path"].as_str().unwrap_or_default();
            retry_scaled_output_path(output_path, input_path, old_scale, had_target_size, scale)
        }
        None => output_path.to_path_buf(),
    };

    let new_job_id = Uuid::new_v4().to_string();
    let media_id = source.media_id.clone();
    let ui_json = source.ui_json;
    let queued = database.admit_jobs(|reserved| {
        let retry_output = reserve_retry_output(&retry_base_output, reserved);
        request["data"]["job_id"] = Value::String(new_job_id.clone());
        if let Some(cpu_device) = cpu_device {
            request["data"]["device"] = Value::String(cpu_device);
            request["data"]["automatic_device"] = Value::Bool(false);
            request["data"]["speed_mode"] = json!("balanced");
            request["data"]["neural_engine"] = Value::Bool(false);
        }
        request["data"][output_key] = Value::String(retry_output.to_string_lossy().into_owned());
        let mut jobs = Vec::with_capacity(1 + prepared_children.len());
        jobs.push(NewJob {
            id: new_job_id.clone(),
            media_id: media_id.clone(),
            request_json: serde_json::to_string(&request)?,
            ui_json: ui_json.clone(),
            chained_from: source.chained_from,
        });
        for (child, mut child_request, child_output_path) in prepared_children {
            let new_child_id = Uuid::new_v4().to_string();
            let child_retry_output = reserve_retry_output(&child_output_path, reserved);
            child_request["data"]["job_id"] = Value::String(new_child_id.clone());
            child_request["data"]["image_path"] =
                Value::String(retry_output.to_string_lossy().into_owned());
            child_request["data"]["output_path"] =
                Value::String(child_retry_output.to_string_lossy().into_owned());
            jobs.push(NewJob {
                id: new_child_id,
                media_id: child.media_id,
                request_json: serde_json::to_string(&child_request)?,
                ui_json: child.ui_json,
                chained_from: Some(new_job_id.clone()),
            });
        }
        Ok(jobs)
    })?;
    drop(database);
    hold_queued_models(state, &queued);
    crate::stay_awake::sync(state);
    Ok(())
}

fn verify_retry_output_directory(
    state: &AppState,
    request: &Value,
    media: &crate::types::MediaItem,
    output_path: &Path,
) -> AppResult<crate::verified_dir::FileIdentity> {
    let output_parent = output_path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
        .ok_or_else(|| AppError::Validation("The failed job has no output folder.".into()))?;
    if !crate::grants::is_local_volume(output_path) {
        return Err(AppError::Validation(QUEUED_PATH_NOT_ALLOWED.into()));
    }
    let directory = crate::verified_dir::VerifiedDirHandle::open_existing(output_parent)
        .map_err(|error| crate::cancellation::output_dir_error(output_parent, error))?;
    if !is_section_output(state, request, directory.identity()) {
        if let Err(error) = state.grants.check_output_folder(output_parent) {
            // Retry is a new admission. Beside authorizes only this accepted media's
            // parent and only while Beside is selected.
            if lock(&state.settings)?.output_location != Some(crate::types::OutputLocation::Beside)
                || state
                    .grants
                    .beside_output_parent(Path::new(&media.path), media.image_sequence)?
                    != output_parent
            {
                return Err(error);
            }
            destinations::check_beside_folder(output_parent)
                .map_err(|error| crate::cancellation::output_dir_error(output_parent, error))?;
        }
    }
    Ok(directory.identity())
}

fn apply_retry_options(
    request: &mut Value,
    media: &crate::types::MediaItem,
    options: &RetryJobOptions,
    chained: bool,
) -> AppResult<()> {
    let is_photo = request["type"] == "job_request";
    let is_edit = request["type"] == "edit_job_request";
    let is_upscale = crate::results::request_kind(request) == "upscale";
    let data = &mut request["data"];
    if let Some(safe_memory) = options.safe_memory {
        if is_edit {
            return Err(AppError::Validation(
                "Safe memory is available for photo and video processing.".into(),
            ));
        }
        data["safe_memory"] = json!(safe_memory);
        if safe_memory && data["tile_size"].as_u64() == Some(u64::from(AUTO_LARGE_TILE_SIZE)) {
            data["tile_size"] = json!(DEFAULT_TILE_SIZE);
        }
    }
    if let Some(scale) = options.scale {
        if !is_photo || !is_upscale || !matches!(scale, 2..=4) {
            return Err(AppError::Validation(
                "Choose a scale from 2× to 4× for a photo upscale.".into(),
            ));
        }
        if !chained && media.width > 0 && media.height > 0 {
            let format = data["output_format"].as_str().unwrap_or("png");
            crate::target_size::validate_scale_for_photo(format, scale, media.width, media.height)
                .map_err(AppError::Validation)?;
        }
        let fields = data
            .as_object_mut()
            .ok_or_else(|| AppError::Validation(QUEUED_JOB_CANNOT_RUN.into()))?;
        fields.remove("target_size");
        fields.remove("output_ppi");
        fields.insert("output_scale".into(), json!(scale));
    }
    if !chained {
        let input_key = if is_photo || is_edit {
            "image_path"
        } else {
            "video_path"
        };
        if data[input_key].as_str() != Some(media.path.as_str()) {
            return Err(AppError::Validation(QUEUED_PATH_NOT_ALLOWED.into()));
        }
        if is_photo || is_edit {
            let identity = crate::verified_dir::regular_file_identity(Path::new(&media.path))?;
            data["expected_source_file_identity"] = serde_json::to_value(identity)?;
        }
    }
    Ok(())
}

fn retry_scaled_output_path(
    original: &Path,
    input_path: &str,
    old_scale: Option<u64>,
    had_target_size: bool,
    new_scale: u32,
) -> PathBuf {
    if !had_target_size && old_scale == Some(u64::from(new_scale)) {
        return original.to_path_buf();
    }
    let parent = original.parent().unwrap_or_else(|| Path::new(""));
    let stem = original
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("output");
    let ext = original
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or("");
    let input_stem = Path::new(input_path)
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("");
    if !input_stem.is_empty() && strip_trailing_counter(stem) == input_stem {
        return original.to_path_buf();
    }
    let Some((prefix, replacement, tail)) =
        rewrite_retry_scale_parts(stem, old_scale, had_target_size, new_scale)
    else {
        return original.to_path_buf();
    };
    let ending = if ext.is_empty() {
        format!("{replacement}{tail}")
    } else {
        format!("{replacement}{tail}.{ext}")
    };
    let room = platform_path_limit().map(|limit| path_room(parent, limit));
    let fitted = fit_stem(prefix, MAX_FILE_NAME_BYTES.saturating_sub(ending.len()));
    let fitted = match room {
        Some(room) => fit_stem_units(fitted, room.saturating_sub(ending.encode_utf16().count())),
        None => fitted,
    };
    parent.join(format!("{fitted}{ending}"))
}

fn strip_trailing_counter(stem: &str) -> &str {
    if let Some((head, tail)) = stem.rsplit_once('_') {
        if !head.is_empty() && !tail.is_empty() && tail.bytes().all(|b| b.is_ascii_digit()) {
            return head;
        }
    }
    stem
}

fn strip_leading_counter(tail: &str) -> &str {
    if let Some(digits) = tail.strip_prefix('_') {
        if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
            return "";
        }
    }
    tail
}

fn is_retry_token_sep(bytes: &[u8], index: usize) -> bool {
    match bytes[index] {
        b'_' | b'-' | b' ' => true,
        b'.' => {
            let left_digit = index > 0 && bytes[index - 1].is_ascii_digit();
            let right_digit = index + 1 < bytes.len() && bytes[index + 1].is_ascii_digit();
            !(left_digit && right_digit)
        }
        _ => false,
    }
}

fn is_target_number(text: &str) -> bool {
    if text.is_empty() {
        return false;
    }
    match text.split_once('.') {
        Some((whole, frac)) => {
            !whole.is_empty()
                && !frac.is_empty()
                && whole.bytes().all(|b| b.is_ascii_digit())
                && frac.bytes().all(|b| b.is_ascii_digit())
        }
        None => text.bytes().all(|b| b.is_ascii_digit()),
    }
}

fn is_target_size_token(token: &str) -> bool {
    if let Some(body) = token.strip_suffix("px") {
        let digits = body
            .strip_prefix('w')
            .or_else(|| body.strip_prefix('h'))
            .unwrap_or(body);
        return !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit());
    }
    if let Some(body) = token
        .strip_suffix("cm")
        .or_else(|| token.strip_suffix("in"))
    {
        if let Some((w, h)) = body.split_once('x') {
            return is_target_number(w) && is_target_number(h);
        }
    }
    false
}

fn find_rightmost_token(stem: &str, predicate: impl Fn(&str) -> bool) -> Option<(usize, usize)> {
    let bytes = stem.as_bytes();
    let mut end = bytes.len();
    while end > 0 {
        while end > 0 && is_retry_token_sep(bytes, end - 1) {
            end -= 1;
        }
        if end == 0 {
            break;
        }
        let mut start = end;
        while start > 0 && !is_retry_token_sep(bytes, start - 1) {
            start -= 1;
        }
        if predicate(&stem[start..end]) {
            return Some((start, end));
        }
        end = start;
    }
    None
}

fn find_rightmost_marker(stem: &str, marker: &str) -> Option<(usize, usize)> {
    let bytes = stem.as_bytes();
    let mut search_end = stem.len();
    while let Some(pos) = stem[..search_end].rfind(marker) {
        let end = pos + marker.len();
        if end == bytes.len() || is_retry_token_sep(bytes, end) {
            return Some((pos, end));
        }
        search_end = pos;
    }
    None
}

fn rewrite_retry_scale_parts(
    stem: &str,
    old_scale: Option<u64>,
    had_target_size: bool,
    new_scale: u32,
) -> Option<(&str, String, &str)> {
    if had_target_size {
        let (start, end) = find_rightmost_token(stem, is_target_size_token)?;
        let prefix = &stem[..start];
        let tail = strip_leading_counter(&stem[end..]);
        if let Some(before_sep) = prefix.strip_suffix('_') {
            let preceded_by_upscaled =
                before_sep == "upscaled" || before_sep.ends_with("_upscaled");
            let replacement = if preceded_by_upscaled {
                format!("_{new_scale}x")
            } else {
                format!("_upscaled_{new_scale}x")
            };
            return Some((before_sep, replacement, tail));
        }
        if start > 0 {
            let sep_start = start - 1;
            let sep = &stem[sep_start..start];
            return Some((&stem[..sep_start], format!("{sep}{new_scale}x"), tail));
        }
        return Some((prefix, format!("{new_scale}x"), tail));
    }
    let old = old_scale?;
    let old_marker = format!("_upscaled_{old}x");
    if let Some((start, end)) = find_rightmost_marker(stem, &old_marker) {
        return Some((
            &stem[..start],
            format!("_upscaled_{new_scale}x"),
            strip_leading_counter(&stem[end..]),
        ));
    }
    if old == 1 {
        if let Some((start, end)) = find_rightmost_marker(stem, "_enhanced") {
            return Some((
                &stem[..start],
                format!("_upscaled_{new_scale}x"),
                strip_leading_counter(&stem[end..]),
            ));
        }
    }
    let old_token = format!("{old}x");
    let (start, end) = find_rightmost_token(stem, |token| token == old_token)?;
    let tail = strip_leading_counter(&stem[end..]);
    if start > 0 {
        let sep_start = start - 1;
        let sep = &stem[sep_start..start];
        return Some((&stem[..sep_start], format!("{sep}{new_scale}x"), tail));
    }
    Some((&stem[..start], format!("{new_scale}x"), tail))
}

fn reserve_retry_output(original: &Path, reserved: &mut ReservedOutputs) -> PathBuf {
    if !path_occupied(original) && reserved.insert(original) {
        return original.to_path_buf();
    }
    let parent = original.parent().unwrap_or_else(|| Path::new(""));
    let stem = original
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("output");
    let ext = original
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or("");
    let room = platform_path_limit().map(|limit| path_room(parent, limit));
    let mut counter = 1_u32;
    loop {
        let ending = if ext.is_empty() {
            format!("_{counter}")
        } else {
            format!("_{counter}.{ext}")
        };
        let fitted = fit_stem(stem, MAX_FILE_NAME_BYTES.saturating_sub(ending.len()));
        let fitted = match room {
            Some(room) => {
                fit_stem_units(fitted, room.saturating_sub(ending.encode_utf16().count()))
            }
            None => fitted,
        };
        let candidate = parent.join(format!("{fitted}{ending}"));
        if !path_occupied(&candidate) && reserved.insert(&candidate) {
            return candidate;
        }
        counter = counter.saturating_add(1);
    }
}

#[tauri::command]
pub fn cancel_jobs(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    keep_partial: bool,
) -> AppResult<()> {
    cancel_jobs_checked(&state, keep_partial)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn cancel_jobs_checked(state: &AppState, keep_partial: bool) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    state
        .worker
        .queue_paused
        .store(false, std::sync::atomic::Ordering::SeqCst);
    {
        let mut runtime = lock(&state.runtime)?;
        runtime.queue_paused = false;
        runtime.resumed_queued_jobs = 0;
    }
    let mut cancellation = lock(&state.worker.cancellation)?;
    let batch_ids = cancellation.job_ids.clone();
    lock(&state.database)?.cancel_queued_jobs_except(&batch_ids)?;
    worker::tidy_before_dispatch(state);
    let (active, saving) = {
        let runtime = lock(&state.runtime)?;
        let active = runtime.active_job_id.clone();
        let saving = runtime.saving.iter().any(|save| save.job_id == active);
        (active, saving)
    };
    let has_uncancelled_batch_member = {
        let db = lock(&state.database)?;
        batch_ids
            .iter()
            .try_fold(false, |acc, id| -> AppResult<bool> {
                Ok(acc || (!cancellation.is_cancelling(id) && db.job_is_queued(id)?))
            })?
    };
    // A second whole-queue cancel while every member is already cancelling changes nothing,
    // but if only the active photo was being cancelled, "Cancel queue" must still stop the
    // rest of the batch.
    if !active.is_empty()
        && ((!saving && !cancellation.is_cancelling(&active)) || has_uncancelled_batch_member)
    {
        let now = std::time::Instant::now();
        if !saving {
            cancellation.request(&active, now);
        }
        {
            // A photo saving its result is left to finish, as it would be without a batch;
            // only those not started yet are held to the stop's deadline with the shown one.
            let db = lock(&state.database)?;
            for id in &batch_ids {
                if db.job_is_queued(id)? {
                    cancellation.request(id, now);
                }
            }
        }
        // Keeping the finished part means saving it, which for a large photo (filling in
        // and writing hundreds of megapixels) takes far longer than a plain stop. The
        // engine is given the saving time from the start instead of being restarted.
        let keeping = keep_partial && lock(&state.runtime)?.can_keep_partial == Some(true);
        if keeping {
            cancellation.partial_finalizing(&active);
        }
        {
            let db = lock(&state.database)?;
            for id in cancellation.requested_ids() {
                db.mark_batch_cancelling(&id, crate::cancellation::SkipReason::User)?;
            }
        }
        if !saving {
            let mut runtime = lock(&state.runtime)?;
            runtime.status_title = "Cancelling".into();
            runtime.status_detail =
                "Stopping at the next model step. A stalled engine will restart automatically."
                    .into();
        }
        // The engine stops every photo of the batch, not only the one on screen.
        worker::send(
            state,
            &json!({"type": "cancel_request", "data": {"job_id": active, "keep_partial": keep_partial, "whole_batch": true}}),
        )?;
    }
    drop(cancellation);
    crate::stay_awake::sync(state);
    Ok(())
}

/// Tell the user before anything is queued when even the first job cannot be written to
/// the output folder's volume. The queue checks each job again before it is sent.
fn refuse_when_disk_is_short(
    input: &StartBatchInput,
    selection: &ModelSelection,
    first: &crate::types::MediaItem,
    output_directory: &Path,
) -> AppResult<()> {
    let ModelSelection::Image { native_scale, .. } = selection else {
        return Ok(());
    };
    let native = u64::from(*native_scale);
    let saved =
        if input.task == "denoise" || (input.task == "video" && input.video_task == "denoise") {
            1
        } else {
            u64::from(input.output_scale).min(native).max(1)
        };
    let (width, height) = (u64::from(first.width), u64::from(first.height));
    let target_plan = input
        .target_size
        .as_ref()
        .filter(|_| input.task == "upscale")
        .and_then(|target| target.to_box().ok())
        .and_then(|target| target.plan(first.width, first.height).ok());
    let need = if let Some(plan) = target_plan {
        crate::disk_room::image_need_sized(
            width,
            height,
            if plan.resample_only { 1 } else { native },
            (u64::from(plan.width), u64::from(plan.height)),
            &input.output_format,
            false,
            input.output_bit_depth,
        )
        .total()
    } else if input.task == "video" {
        crate::disk_room::video_bytes(
            width.saturating_mul(saved),
            height.saturating_mul(saved),
            first.frame_count,
            false,
        )
    } else {
        crate::disk_room::image_need(
            width,
            height,
            native,
            saved,
            &input.output_format,
            false,
            input.output_bit_depth,
        )
        .total()
    };
    match crate::disk_room::check(output_directory, need) {
        Some(reason) => Err(AppError::Validation(reason)),
        None => Ok(()),
    }
}

/// "Cancel runs for this image": its queued jobs are cancelled and its active
/// job is signalled. Other media keep their queued work, and completed results
/// stay. The queue-wide action remains `cancel_jobs` ("Cancel queue").
#[tauri::command]
pub fn cancel_jobs_for_media(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    keep_partial: bool,
) -> AppResult<()> {
    cancel_jobs_for_media_checked(&state, &media_id, keep_partial)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn cancel_jobs_for_media_checked(
    state: &AppState,
    media_id: &str,
    keep_partial: bool,
) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    let mut cancellation = lock(&state.worker.cancellation)?;
    // A photo of the batch the engine runs that has not started yet is the engine's to end:
    // it is told, as the photo on screen is, and the batch goes on without it.
    let mut waiting = Vec::new();
    let saving: Vec<_> = lock(&state.runtime)?
        .saving
        .iter()
        .map(|save| save.job_id.clone())
        .collect();
    let active = {
        let db = lock(&state.database)?;
        for id in &cancellation.job_ids {
            if db.job_is_queued(id)? && db.job_media_id(id)?.as_deref() == Some(media_id) {
                db.mark_batch_cancelling(id, crate::cancellation::SkipReason::User)?;
                waiting.push(id.clone());
            }
        }
        db.cancel_jobs_for_media(media_id, &saving)?
            .filter(|id| !waiting.contains(id))
    };
    worker::tidy_before_dispatch(state);
    let (shown, batch) = {
        let runtime = lock(&state.runtime)?;
        (
            runtime.active_job_id.clone(),
            runtime.active_batch_job_ids.clone(),
        )
    };
    let now = std::time::Instant::now();
    for id in active.into_iter().chain(waiting) {
        if cancellation.is_cancelling(&id) {
            continue;
        }
        // Another photo of the batch is saving its finished result, which a stop lets
        // finish (see cancel_jobs_checked), or has not started and is ended when the engine
        // comes to it. Neither is held to the stop's deadline: a restart of the engine
        // would end the whole batch.
        if id == shown || !batch.contains(&id) {
            cancellation.request(&id, now);
        }
        if id == shown {
            let mut runtime = lock(&state.runtime)?;
            runtime.status_title = "Cancelling".into();
            runtime.status_detail =
                "Stopping this image's run at the next model step. Other images stay queued."
                    .into();
            // Keeping the finished part means saving it, as for a stop of the queue.
            if keep_partial && runtime.can_keep_partial == Some(true) {
                cancellation.partial_finalizing(&id);
            }
        }
        // Only this photo stops; the rest of its batch goes on.
        worker::send(
            state,
            &json!({"type": "cancel_request", "data": {"job_id": id, "keep_partial": keep_partial}}),
        )?;
    }
    drop(cancellation);
    crate::stay_awake::sync(state);
    Ok(())
}

/// "Try others…": the same image once per model, as ordinary jobs admitted
/// together. Returns their ids in queue order.
#[tauri::command]
pub fn start_model_trials(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    model_ids: Vec<String>,
    base_settings: StartBatchInput,
) -> AppResult<Vec<String>> {
    let _scheduler = lock(&state.scheduler)?;
    crate::updates::ensure_not_installing(&state)?;
    let ids = admit_model_trials(&state, &media_id, &model_ids, &base_settings)?;
    crate::stay_awake::sync(&state);
    worker::dispatch_next_locked(&state, &app)?;
    emit_state_changed(&app);
    Ok(ids)
}

struct TrialCandidate {
    input: StartBatchInput,
    selection: ModelSelection,
}

/// Problems a 1× checkpoint fixes; mirrors `fixesOf` in desktop/src/lib/plan.ts.
fn model_fixes(model: &CatalogModel) -> Vec<String> {
    if !model.fixes.is_empty() {
        return model.fixes.clone();
    }
    let has = |purpose: &str| model.purposes.iter().any(|item| item == purpose);
    if model.native_scale != 1 || has("face") {
        return Vec::new();
    }
    let mut found = Vec::new();
    if has("denoise") {
        found.push("noise".to_owned());
    }
    if has("deblur") {
        found.push("blur".to_owned());
    }
    if has("colorize") {
        found.push("colour".to_owned());
    }
    if has("restoration") && found.is_empty() {
        found.push("jpeg".to_owned());
    }
    found
}

/// Validate every candidate against the settings the plan card shows. A model
/// that cannot keep the scale, the fix recipe or Faces is refused; nothing is
/// adjusted to make it fit, except that a model gets at least the tile overlap
/// it needs (as choosing it in the library does). The photo's own steps are set as
/// Start sets them (`input_for_photo`): Dust & scratches runs only on a painted photo,
/// with its mask and the model it fills wider marks with. With `queue`, the mask is
/// drawn and a missing step model refuses the trial; without it (the time estimate)
/// the mask is only named and a missing model only means no measured time.
fn trial_candidates(
    state: &AppState,
    media_id: &str,
    model_ids: &[String],
    base: &StartBatchInput,
    queue: bool,
) -> AppResult<Vec<TrialCandidate>> {
    if model_ids.len() < 2
        || model_ids.len() > 4
        || model_ids.iter().collect::<HashSet<_>>().len() != model_ids.len()
    {
        return Err(AppError::Validation(
            "Pick 2 to 4 different installed models.".into(),
        ));
    }
    if !matches!(base.task.as_str(), "upscale" | "denoise")
        || base.batch_mode
        || base.media_ids != [media_id]
    {
        return Err(AppError::Validation(
            "Try others needs one selected image in Upscale or Restore.".into(),
        ));
    }
    // The settings as Start checks them; each candidate is checked again with its own model.
    let _ = state.reconcile_catalog_on_disk();
    let settings = base;
    let mut resolved = base.clone();
    prepare_start_input(state, &mut resolved, StartScope::Job)?;
    let base = &resolved;
    // The photo's own steps and the models they use, as Start queues the photo.
    let media = lock(&state.database)?.get_media(media_id)?.ok_or_else(|| {
        AppError::coded(
            "errors.host.selectedImageNotQueued",
            "The selected image is no longer queued.",
        )
    })?;
    let photo = input_for_photo(state, base, &media, queue)?;
    if !photo_has_work(&photo) {
        return Err(AppError::coded(
            "errors.host.paintMarksFirst",
            "Paint over the marks on a photo first.",
        ));
    }
    if let Some(target) = photo
        .target_size
        .as_ref()
        .filter(|_| photo.task == "upscale" && media.width > 0 && media.height > 0)
    {
        target
            .validate_for_photo(&photo.output_format, media.width, media.height)
            .map_err(|reason| AppError::Validation(format!("Size: {reason}.")))?;
    } else if matches!(photo.task.as_str(), "upscale" | "denoise")
        && media.width > 0
        && media.height > 0
    {
        let scale = if photo.task == "denoise" {
            1
        } else {
            photo.output_scale.max(1)
        };
        crate::target_size::validate_scale_for_photo(
            &photo.output_format,
            scale,
            media.width,
            media.height,
        )
        .map_err(|reason| AppError::Validation(format!("Size: {reason}.")))?;
    }
    let step_models = {
        let features = engine_features(state)?;
        let catalog = lock(&state.catalog)?;
        let mut not_installed = Vec::new();
        optional_step_models(
            &catalog,
            &state.model_root(),
            &features,
            &photo,
            (!queue).then_some(&mut not_installed),
        )?
    };
    // The Restore model is the fix: each candidate must fix the active problem.
    // With several fixes it is the last one: the fixes before it keep their models.
    let active_fix = base.fix_stages.last().map(|stage| stage.fix.clone());
    let mut candidates = Vec::with_capacity(model_ids.len());
    for model_id in model_ids {
        let (halo, fixes, name) = {
            let catalog = lock(&state.catalog)?;
            let model = catalog
                .models
                .iter()
                .find(|model| model.model_id == *model_id)
                .ok_or_else(|| {
                    AppError::Validation("Try others uses installed catalog models.".into())
                })?;
            if model.is_coming_soon() {
                return Err(AppError::Validation(
                    crate::types::coming_soon_error_message(&model.name),
                ));
            }
            let name = crate::results::catalog_label(&catalog, model_id)
                .unwrap_or_else(|| model.name.clone());
            if !model.installed {
                return Err(AppError::coded_with(
                    "errors.host.modelNotInstalled",
                    json!({ "name": name }),
                    format!("{name} is not installed."),
                ));
            }
            if model.terms_acceptance_required {
                return Err(AppError::Validation(format!(
                    "{name} requires license confirmation before running."
                )));
            }
            (model.recommended_halo, model_fixes(model), name)
        };
        if base.task == "denoise" && active_fix.as_ref().is_some_and(|fix| !fixes.contains(fix)) {
            return Err(AppError::Validation(format!(
                "{name} does not fix the selected problem."
            )));
        }
        // From the settings as sent: the main stage keeps only the parameters this model
        // declares, as Start would keep them had this model been chosen.
        let mut input = settings.clone();
        input.model_id = model_id.clone();
        if base.task == "denoise" {
            if let Some(last) = input.fix_stages.last_mut() {
                last.model_id = model_id.clone();
            }
        }
        input.name_by_model = true;
        input.halo = base.halo.max(halo);
        input.allow_unsafe_pickle_model = false;
        prepare_start_input(state, &mut input, StartScope::Job)
            .map_err(|error| AppError::Validation(format!("{name}: {error}")))?;
        if *model_id != base.model_id {
            // Another model under the same settings is a custom choice, not
            // the Quick, Best or recipe pick that was showing.
            if let Some(ui) = &mut input.ui {
                ui.quality = "custom".into();
                ui.recipe_name.clear();
            }
        }
        // Scale, the fix stage and the Faces companion are checked here, as
        // for any job; the candidate is refused rather than changed.
        let selection = resolve_model_selection(state, &input)
            .and_then(|selection| {
                validate_checkpoint_engine(&selection, lock(&state.engine)?.as_ref())?;
                Ok(selection)
            })
            .map_err(|error| AppError::Validation(format!("{name}: {error}")))?;
        if let ModelSelection::Image {
            path,
            preprocess,
            step_models,
            ..
        } = &selection
        {
            let missing = std::iter::once(path.as_str())
                .chain(preprocess.iter().map(|stage| stage.path.as_str()))
                .chain(step_models.iter().map(|model| model.path.as_str()))
                .any(|path| !Path::new(path).is_file());
            if missing {
                return Err(AppError::Validation(format!(
                    "{name}: a checkpoint is no longer installed."
                )));
            }
        }
        input.output_format.clone_from(&photo.output_format);
        input.output_bit_depth = photo.output_bit_depth;
        for selection in &mut input.fix_stages {
            if let Some(source) = photo
                .fix_stages
                .iter()
                .find(|stage| stage.fix == selection.fix)
            {
                selection.mask_path.clone_from(&source.mask_path);
            }
        }
        input.step_stages.clone_from(&photo.step_stages);
        let selection = selection_with_step_models(&selection, step_models.clone());
        apply_effective_tile_size(state, &mut input, &selection)?;
        candidates.push(TrialCandidate { input, selection });
    }
    Ok(candidates)
}

/// Admit 2-4 candidates for one idle image under the scheduler lock (held by
/// the caller): all of them, in the order given, or none.
pub(crate) fn admit_model_trials(
    state: &AppState,
    media_id: &str,
    model_ids: &[String],
    base: &StartBatchInput,
) -> AppResult<Vec<String>> {
    ensure_not_moving_models(state)?;
    if model_ids.len() < 2 {
        return Err(AppError::Validation(
            "Pick 2 to 4 different installed models.".into(),
        ));
    }
    let output_name_pattern = lock(&state.settings)?.output_name_pattern.clone();
    let trial_date = crate::name_pattern::local_date_yyyy_mm_dd();
    let candidates = trial_candidates(state, media_id, model_ids, base, true)?;
    let media = lock(&state.database)?.get_media(media_id)?.ok_or_else(|| {
        AppError::coded(
            "errors.host.selectedImageNotQueued",
            "The selected image is no longer queued.",
        )
    })?;
    state.grants.check_media_input(Path::new(&media.path))?;
    if media.kind != "image" || media.probe_status != "ready" || !Path::new(&media.path).is_file() {
        return Err(AppError::Validation(
            "Choose an available image with a ready preview.".into(),
        ));
    }
    let destinations = Destinations::resolve(
        state,
        [&media],
        &std::collections::HashMap::new(),
        false,
        false,
        &base.output_directory,
        base.ask_output_directory.as_deref(),
    )?;
    let destination = &destinations.by_media[media_id];
    for candidate in &candidates {
        check_output_room_with_pattern(
            &destination.path,
            &candidate.input,
            &output_name_pattern,
            &trial_date,
            platform_path_limit(),
        )?;
        refuse_when_disk_is_short(
            &candidate.input,
            &candidate.selection,
            &media,
            &destination.path,
        )?;
    }
    destinations.remember_picker_choice(state)?;
    let engine = lock(&state.engine)?.clone();
    let mut ids = Vec::with_capacity(candidates.len());
    let database = lock(&state.database)?;
    let queued = database.admit_jobs(|reserved| {
        candidates
            .iter()
            .map(|candidate| -> AppResult<NewJob> {
                let id = Uuid::new_v4().to_string();
                let output = unique_output_path_with_pattern(
                    &destination.path,
                    &media.path,
                    &candidate.input,
                    reserved,
                    &output_name_pattern,
                    &trial_date,
                );
                let mut message = build_job_message_for_engine(
                    &id,
                    &media,
                    &output,
                    &state.paths.work_root,
                    &candidate.input,
                    &candidate.selection,
                    engine.as_ref(),
                )?;
                message["data"]["expected_output_dir_identity"] =
                    serde_json::to_value(destination.identity)?;
                ids.push(id.clone());
                Ok(NewJob {
                    chained_from: None,
                    id,
                    media_id: media_id.to_owned(),
                    request_json: serde_json::to_string(&message)?,
                    // Listed as a trial (EQ H-8); its results read as before.
                    ui_json: ui_json(Some(&ResultUi {
                        trial: true,
                        ..candidate.input.ui.clone().unwrap_or_default()
                    }))?,
                })
            })
            .collect()
    })?;
    destinations.record(&database);
    drop(database);
    hold_queued_models(state, &queued);
    crate::speed_probe::stop_for_start(state);
    if lock(&state.runtime)?.active_job_id.is_empty() {
        worker::set_queue_paused_locked(state, false);
    }
    Ok(ids)
}

fn ui_json(ui: Option<&ResultUi>) -> AppResult<String> {
    Ok(ui
        .map(serde_json::to_string)
        .transpose()?
        .unwrap_or_default())
}

pub(crate) fn trial_estimate_items(
    state: &AppState,
    media_id: &str,
    model_ids: &[String],
    base: &StartBatchInput,
) -> AppResult<Vec<(Value, crate::types::MediaItem)>> {
    let candidates = trial_candidates(state, media_id, model_ids, base, false)?;
    let engine = lock(&state.engine)?.clone();
    let media = lock(&state.database)?.get_media(media_id)?.ok_or_else(|| {
        AppError::coded(
            "errors.host.selectedImageNotQueued",
            "The selected image is no longer queued.",
        )
    })?;
    candidates
        .iter()
        .map(|candidate| {
            let request = build_job_message_for_engine(
                "estimate",
                &media,
                Path::new(""),
                &state.paths.work_root,
                &candidate.input,
                &candidate.selection,
                engine.as_ref(),
            )?;
            Ok((request, media.clone()))
        })
        .collect()
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct TrialEstimate {
    model_id: String,
    model_label: String,
    /// Measured run time of the same work on this device; None when unknown.
    seconds: Option<f64>,
    estimate: Option<crate::estimate::Estimate>,
}

/// Run times for "Try others…" before anything is queued, from earlier jobs
/// with the same work profile.
#[tauri::command]
pub fn estimate_model_trials(
    state: State<'_, Arc<AppState>>,
    media_id: String,
    model_ids: Vec<String>,
    base_settings: StartBatchInput,
) -> AppResult<Vec<TrialEstimate>> {
    let candidates = trial_candidates(&state, &media_id, &model_ids, &base_settings, false)?;
    let labels: Vec<String> = {
        let catalog = lock(&state.catalog)?;
        candidates
            .iter()
            .map(|candidate| {
                crate::results::catalog_label(&catalog, &candidate.input.model_id)
                    .unwrap_or_else(|| candidate.input.model_id.clone())
            })
            .collect()
    };
    let engine = lock(&state.engine)?.clone();
    let catalog = lock(&state.catalog)?.clone();
    let capabilities = lock(&state.capabilities)?.clone();
    let blocked = crate::speed_probe::blocked(&state)?;
    let database = lock(&state.database)?;
    let media = database.get_media(&media_id)?.ok_or_else(|| {
        AppError::coded(
            "errors.host.selectedImageNotQueued",
            "The selected image is no longer queued.",
        )
    })?;
    // The work profile ignores paths and ids; these placeholders never run.
    let requests = candidates
        .iter()
        .map(|candidate| {
            build_job_message_for_engine(
                "estimate",
                &media,
                Path::new(""),
                &state.paths.work_root,
                &candidate.input,
                &candidate.selection,
                engine.as_ref(),
            )
        })
        .collect::<AppResult<Vec<Value>>>()?;
    // One read of the measured runs serves every candidate.
    let seconds = database.estimate_each_seconds(
        &requests.iter().map(Value::to_string).collect::<Vec<_>>(),
        &media,
    )?;
    let estimator =
        crate::estimate::Estimator::new(&database, &catalog, &capabilities, engine.as_ref(), true)?;
    Ok(candidates
        .iter()
        .zip(labels)
        .zip(seconds.into_iter().zip(requests))
        .map(
            |((candidate, model_label), (seconds, request))| TrialEstimate {
                model_label,
                model_id: candidate.input.model_id.clone(),
                seconds,
                estimate: estimator
                    .job(&request, &media, &mut Default::default())
                    .map(|mut estimate| {
                        crate::estimate::improve_for(
                            &mut estimate,
                            &catalog,
                            crate::estimate::work_for(&catalog, &request, &media),
                            blocked,
                        );
                        estimate
                    }),
            },
        )
        .collect())
}

/// The run time of what Start would queue now, for the cost line: built from the same
/// job message Start would send (every stage of the host plan), then looked up in earlier
/// runs of the same work profile. None means "no honest number": too few measured runs,
/// or a file that is not ready. A request Start would refuse is an error.
#[tauri::command]
pub async fn estimate_start(
    state: State<'_, Arc<AppState>>,
    media_ids: Vec<String>,
    input: StartBatchInput,
    estimate_v1: Option<bool>,
) -> AppResult<Value> {
    let state = Arc::clone(&state);
    // Existing windows read a scalar. W1 opts in to the C34 estimate.
    tauri::async_runtime::spawn_blocking(move || {
        if estimate_v1 == Some(true) {
            return Ok(serde_json::to_value(estimate_start_answer(
                &state, media_ids, input,
            )?)?);
        }
        Ok(serde_json::to_value(estimate_start_checked(
            &state, media_ids, input,
        )?)?)
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not estimate the run: {error}")))?
}

pub(crate) fn estimate_start_checked(
    state: &AppState,
    media_ids: Vec<String>,
    input: StartBatchInput,
) -> AppResult<Option<f64>> {
    let items = start_estimate_items(state, media_ids, input, false)?;
    let pairs = items
        .iter()
        .map(|(request, media)| (request.to_string(), media))
        .collect::<Vec<_>>();
    lock(&state.database)?.estimate_requests_seconds(&pairs)
}

pub(crate) fn estimate_start_answer(
    state: &AppState,
    media_ids: Vec<String>,
    input: StartBatchInput,
) -> AppResult<Option<crate::estimate::Estimate>> {
    let items = start_estimate_items(state, media_ids, input, true)?;
    let refs = items
        .iter()
        .map(|(request, media)| (request.clone(), media))
        .collect::<Vec<_>>();
    crate::estimate::for_jobs(state, &refs, false)
}

pub(crate) fn start_estimate_items(
    state: &AppState,
    media_ids: Vec<String>,
    mut input: StartBatchInput,
    allow_missing: bool,
) -> AppResult<Vec<(Value, crate::types::MediaItem)>> {
    if media_ids.is_empty() || input.task == "edit" {
        return Ok(Vec::new());
    }
    input.media_ids.clone_from(&media_ids);
    let use_own = lock(&state.settings)?.task != "edit"
        && (media_ids.len() > 1 || (input.batch_mode && input.ui.is_some()));
    let mut loaded_media = Vec::with_capacity(media_ids.len());
    let mut any_own = false;
    let mut all_ready = true;
    {
        let database = lock(&state.database)?;
        for id in &media_ids {
            match database.get_media(id)? {
                Some(item) if item.probe_status == "ready" => {
                    if use_own && item.own_settings.is_some() {
                        any_own = true;
                    }
                    loaded_media.push(item);
                }
                _ => {
                    all_ready = false;
                    break;
                }
            }
        }
    }
    let engine = lock(&state.engine)?.clone();
    let needs_shared =
        !any_own || !all_ready || loaded_media.iter().any(|item| item.own_settings.is_none());
    let shared = if needs_shared {
        let mut shared_input = input.clone();
        omit_raw_denoise_for_non_raw_batch(state, &mut shared_input)?;
        prepare_start_input(state, &mut shared_input, StartScope::Job)?;
        let mut missing = Vec::new();
        let selection = resolve_model_selection_with(
            state,
            &shared_input,
            allow_missing.then_some(&mut missing),
        )?;
        validate_checkpoint_engine(&selection, engine.as_ref())?;
        Some((shared_input, selection))
    } else {
        None
    };
    if !all_ready {
        return Ok(Vec::new());
    }
    let features = engine_features(state)?;
    let single_item = loaded_media.len() == 1;
    let mut items = Vec::with_capacity(loaded_media.len());
    for media in loaded_media {
        let own_prepared = match (&media.own_settings, use_own) {
            (Some(own), true) => {
                let mut own_input = own.over_input(&input);
                own_input.media_ids = vec![media.id.clone()];
                let prepared = (|| -> AppResult<(StartBatchInput, ModelSelection)> {
                    omit_raw_denoise_for_non_raw_batch(state, &mut own_input)?;
                    prepare_start_input(state, &mut own_input, StartScope::Job)?;
                    let mut missing = Vec::new();
                    let sel = resolve_model_selection_with(
                        state,
                        &own_input,
                        allow_missing.then_some(&mut missing),
                    )?;
                    validate_checkpoint_engine(&sel, engine.as_ref())?;
                    Ok((own_input, sel))
                })();
                match prepared {
                    Ok(pair) => Some(pair),
                    Err(err) => {
                        if single_item {
                            return Err(err);
                        }
                        continue;
                    }
                }
            }
            _ => None,
        };
        let (base_input, base_selection) = match own_prepared.as_ref() {
            Some((own_input, own_sel)) => (own_input, own_sel),
            None => {
                let (shared_input, shared_sel) =
                    shared.as_ref().expect("shared settings prepared when used");
                (shared_input, shared_sel)
            }
        };
        // As Start queues it: a step that needs paint only on a painted photo, and a photo
        // left with nothing to run is not queued. Reading the paint takes the database lock.
        let mut photo_input = input_for_photo(state, base_input, &media, false)?;
        // As Start: a photo it leaves out at this size and format is not in the time.
        if !photo_has_work(&photo_input) || photo_size_refusal(&photo_input, &media).is_some() {
            continue;
        }
        // As the job carries it; a model still to download only means no measured time yet.
        let photo_selection = {
            let catalog = lock(&state.catalog)?;
            let extra = optional_step_models(
                &catalog,
                &state.model_root(),
                &features,
                &photo_input,
                Some(&mut Vec::new()),
            )?;
            selection_with_step_models(base_selection, extra)
        };
        apply_effective_tile_size(state, &mut photo_input, &photo_selection)?;
        // The work profile ignores paths and ids; these placeholders never run.
        let message = build_job_message_for_engine(
            "estimate",
            &media,
            Path::new(""),
            &state.paths.work_root,
            &photo_input,
            &photo_selection,
            engine.as_ref(),
        )?;
        items.push((message, media));
    }
    Ok(items)
}

/// The finished attempts of one media for the result choosers, with catalog
/// names. `before` is the `next_before` of the previous page.
#[tauri::command]
pub fn list_media_results(
    state: State<'_, Arc<AppState>>,
    media_id: String,
    limit: Option<u32>,
    before: Option<String>,
) -> AppResult<MediaResults> {
    let mut history = lock(&state.database)?.list_media_results(
        &media_id,
        limit.unwrap_or(50),
        before.as_deref(),
    )?;
    let catalog = lock(&state.catalog)?;
    for result in &mut history.results {
        crate::results::label_summary(&catalog, result);
    }
    Ok(history)
}

/// All media histories in one IPC call for the Outputs pane.
#[tauri::command]
pub fn list_all_media_results(state: State<'_, Arc<AppState>>) -> AppResult<Vec<MediaResults>> {
    let mut histories = lock(&state.database)?.list_all_media_results()?;
    let catalog = lock(&state.catalog)?;
    for history in &mut histories {
        for result in &mut history.results {
            crate::results::label_summary(&catalog, result);
        }
    }
    Ok(histories)
}

/// Replace the Compare tab's picks in slot order, using only host-owned files.
/// Returns the new Compare generation so video preparation can wait for it.
#[tauri::command]
pub fn request_compare(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    picks: Vec<crate::compare::ComparePick>,
) -> AppResult<u64> {
    let generation = request_compare_checked(&state, &picks)?;
    emit_state_changed(&app);
    Ok(generation)
}

#[tauri::command]
pub fn set_compare_menu_mode(app: AppHandle, active: bool) {
    native_menu::set_compare_mode(&app, active);
}

/// Refuse a Compare original whose file is not a granted media input (one that became
/// a link to elsewhere, or was never granted) before anything reads it.
fn authorize_compare_originals(
    state: &AppState,
    picks: &[crate::compare::ComparePick],
) -> AppResult<()> {
    let paths = {
        let database = lock(&state.database)?;
        let mut paths = Vec::new();
        for pick in picks {
            if let crate::compare::ComparePick::Original { media_id } = pick {
                if let Some(media) = database.get_media(media_id)? {
                    paths.push(media.path);
                }
            }
        }
        paths
    };
    for path in paths {
        state.grants.check_media_input(Path::new(&path))?;
    }
    Ok(())
}

pub(crate) fn request_compare_checked(
    state: &AppState,
    picks: &[crate::compare::ComparePick],
) -> AppResult<u64> {
    let _scheduler = lock(&state.scheduler)?;
    authorize_compare_originals(state, picks)?;
    let (requests, stale, generation) = {
        let database = lock(&state.database)?;
        let mut runtime = lock(&state.runtime)?;
        let mut stale: Vec<String> = runtime
            .compare
            .slots
            .iter()
            .map(|slot| slot.preview_data_url.clone())
            .collect();
        stale.extend(crate::compare::compare_region_urls(&runtime.compare));
        let requests = crate::compare::plan(&database, &mut runtime.compare, picks)?;
        let generation = runtime.compare.generation;
        (requests, stale, generation)
    };
    if !stale.is_empty() {
        let database = lock(&state.database)?;
        let runtime = lock(&state.runtime)?;
        let refs: Vec<&str> = stale.iter().map(String::as_str).collect();
        crate::preview_cache::remove_if_unreferenced(
            &state.paths.preview_root,
            &database,
            Some(&runtime),
            &refs,
        )?;
    }
    let shortfall = lock(&state.engine)?
        .as_ref()
        .and_then(|engine| crate::compare::engine_shortfall(&engine.features));
    for request in requests {
        let sent = match shortfall {
            Some(reason) => Err(AppError::Worker(reason.into())),
            None => worker::send(state, &request),
        };
        if let Err(error) = sent {
            let mut failure = request["data"].clone();
            failure["error_message"] = json!(error.to_string());
            let database = lock(&state.database)?;
            let mut runtime = lock(&state.runtime)?;
            crate::compare::apply(
                &database,
                &mut runtime.compare,
                &state.paths.preview_root,
                &failure,
                true,
            )?;
        }
    }
    Ok(generation)
}

fn has_engine_feature(state: &AppState, name: &str) -> AppResult<bool> {
    Ok(lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|feature| feature == name)))
}

fn has_compare_regions_feature(state: &AppState) -> AppResult<bool> {
    has_engine_feature(state, "compare_regions")
}

// An engine before 0.7.0 has Compare regions but drops the main preview's slots.
fn has_preview_regions_feature(state: &AppState) -> AppResult<bool> {
    has_engine_feature(state, "preview_regions")
}

#[tauri::command]
pub fn request_compare_regions(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    generation: u64,
    regions: Vec<Option<crate::compare::Region>>,
) -> AppResult<()> {
    request_compare_regions_checked(&state, generation, &regions)?;
    emit_state_changed(&app);
    Ok(())
}

/// Removes crops the new request replaces. A crop file Windows still holds open (the viewer, an
/// antivirus scan) cannot be removed yet, and that must not cost the new crop, which left the
/// zoomed preview soft (#230); the startup sweep removes the file later.
fn cleanup_stale_crops(state: &AppState, stale: Vec<String>) {
    if let Err(error) = worker::cleanup_stale_previews(state, stale) {
        eprintln!("LocalSR could not remove an earlier preview crop: {error}");
        state.crop_trace.note("cleanup_failed", &error.to_string());
    }
}

/// Sends the planned crop requests. One the engine cannot take is answered as failed at
/// once, so its side does not wait.
fn send_region_requests(
    state: &AppState,
    requests: Vec<Value>,
    mut answer_failed: impl FnMut(&Value) -> AppResult<()>,
) -> AppResult<()> {
    state
        .crop_trace
        .count_by("requested", requests.len() as u64);
    for request in requests {
        if let Err(error) = worker::send(state, &request) {
            state.crop_trace.note(
                "send_failed",
                &format!(
                    "{}: {error}",
                    request["data"]["slot"].as_str().unwrap_or("?")
                ),
            );
            answer_failed(&request["data"])?;
        }
    }
    Ok(())
}

pub(crate) fn request_compare_regions_checked(
    state: &AppState,
    generation: u64,
    regions: &[Option<crate::compare::Region>],
) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    let picks: Vec<_> = lock(&state.runtime)?
        .compare
        .slots
        .iter()
        .map(|slot| slot.pick.clone())
        .collect();
    authorize_compare_originals(state, &picks)?;
    if !has_compare_regions_feature(state)? {
        return Ok(());
    }
    let (requests, stale) = {
        let database = lock(&state.database)?;
        let mut runtime = lock(&state.runtime)?;
        if runtime.compare.generation != generation {
            return Ok(());
        }
        let stale = crate::compare::compare_region_urls(&runtime.compare);
        let requests = crate::compare::plan_regions(&database, &mut runtime.compare, regions)?;
        (requests, stale)
    };
    cleanup_stale_crops(state, stale);
    send_region_requests(state, requests, |data| {
        let database = lock(&state.database)?;
        let mut runtime = lock(&state.runtime)?;
        crate::compare::apply_region(
            &database,
            &mut runtime.compare,
            &state.paths.preview_root,
            data,
            true,
        )?;
        Ok(())
    })
}

#[tauri::command]
pub fn clear_compare_regions(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    let stale = {
        let database = lock(&state.database)?;
        let mut runtime = lock(&state.runtime)?;
        let stale = crate::compare::compare_region_urls(&runtime.compare);
        crate::compare::plan_regions(&database, &mut runtime.compare, &[])?;
        stale
    };
    worker::cleanup_stale_previews(&state, stale)?;
    if has_compare_regions_feature(&state)? {
        let _ = worker::send(&state, &json!({"type":"region_clear", "data":{}}));
    }
    emit_state_changed(&app);
    Ok(())
}

#[tauri::command]
pub fn request_preview_regions(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    generation: u64,
    regions: crate::compare::PairRegions,
) -> AppResult<()> {
    if let Err(error) = request_preview_regions_checked(&state, &media_id, generation, &regions) {
        state.crop_trace.note("refused", &error.to_string());
        return Err(error);
    }
    emit_state_changed(&app);
    Ok(())
}

/// The window's side of the crop trace: a crop that did not load, or did not come (#230).
#[tauri::command]
pub fn note_preview_crop(
    state: State<'_, Arc<AppState>>,
    kind: String,
    detail: String,
) -> AppResult<()> {
    let kind = match kind.as_str() {
        "pane_load_failed" => "pane_load_failed",
        "pane_missing" => "pane_missing",
        _ => return Err(AppError::Validation("Unknown preview crop event".into())),
    };
    state.crop_trace.note(kind, &detail);
    Ok(())
}

pub(crate) fn request_preview_regions_checked(
    state: &AppState,
    media_id: &str,
    generation: u64,
    regions: &crate::compare::PairRegions,
) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    {
        let database = lock(&state.database)?;
        let runtime = lock(&state.runtime)?;
        let pair = &runtime.comparison_pair;
        let pair_matches =
            generation > 0 && pair.media_id == media_id && pair.generation == generation;
        if !pair_matches && (regions.showing.is_some() || regions.against.is_some()) {
            state.crop_trace.note(
                "pair_moved",
                &format!(
                    "asked for pair {generation}, the host shows pair {}{}",
                    pair.generation,
                    if pair.media_id == media_id {
                        ""
                    } else {
                        " of another file"
                    }
                ),
            );
        }
        let needs_original = regions.original.is_some()
            || (pair_matches
                && ((regions.showing.is_some() && pair.showing.target_id == "original")
                    || (regions.against.is_some() && pair.against.target_id == "original")));
        if needs_original {
            let media = database.get_media(media_id)?.ok_or_else(|| {
                AppError::Validation("the selected image is no longer queued".into())
            })?;
            state.grants.check_media_input(Path::new(&media.path))?;
        }
        if pair_matches {
            for (slot, region) in [
                (&pair.showing, regions.showing),
                (&pair.against, regions.against),
            ] {
                if region.is_some() && !slot.target_id.is_empty() && slot.target_id != "original" {
                    let _ = crate::compare::resolve_pair_target(
                        &database,
                        runtime.last_steps.as_ref(),
                        media_id,
                        &slot.target_id,
                    )?;
                }
            }
        }
    }
    if !has_preview_regions_feature(state)? {
        return Ok(());
    }
    let (requests, stale) = {
        let database = lock(&state.database)?;
        let mut runtime = lock(&state.runtime)?;
        let stale =
            crate::compare::pair_region_urls(&runtime.comparison_pair, &runtime.preview_original);
        let crate::types::RuntimeStatus {
            comparison_pair,
            preview_original,
            last_steps,
            ..
        } = &mut *runtime;
        let requests = crate::compare::plan_pair_regions(
            &database,
            last_steps.as_ref(),
            comparison_pair,
            preview_original,
            media_id,
            generation,
            regions,
        )?;
        (requests, stale)
    };
    cleanup_stale_crops(state, stale);
    send_region_requests(state, requests, |data| {
        let database = lock(&state.database)?;
        let mut runtime = lock(&state.runtime)?;
        let crate::types::RuntimeStatus {
            comparison_pair,
            preview_original,
            last_steps,
            ..
        } = &mut *runtime;
        crate::compare::apply_pair_region(
            &database,
            last_steps.as_ref(),
            comparison_pair,
            preview_original,
            &state.paths.preview_root,
            data,
            true,
        )?;
        Ok(())
    })
}

#[tauri::command]
pub fn clear_preview_regions(state: State<'_, Arc<AppState>>, app: AppHandle) -> AppResult<()> {
    clear_preview_regions_checked(&state)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn clear_preview_regions_checked(state: &AppState) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    let stale = {
        let mut runtime = lock(&state.runtime)?;
        let stale =
            crate::compare::pair_region_urls(&runtime.comparison_pair, &runtime.preview_original);
        let crate::types::RuntimeStatus {
            comparison_pair,
            preview_original,
            ..
        } = &mut *runtime;
        crate::compare::clear_pair_regions(comparison_pair, preview_original);
        stale
    };
    cleanup_stale_crops(state, stale);
    if has_preview_regions_feature(state)? {
        let _ = worker::send(state, &json!({"type":"region_clear", "data":{}}));
    }
    Ok(())
}

fn benchmark_preset_candidates(models: &[CatalogModel]) -> Vec<(&'static str, &CatalogModel)> {
    let eligible: Vec<&CatalogModel> = models
        .iter()
        .filter(|model| {
            !model.is_coming_soon()
                && model.native_scale >= 4
                && model.preset_eligible
                && model.commercial_use_allowed == Some(true)
                && (model.purposes.iter().any(|p| p == "photo")
                    || model.purposes.iter().any(|p| p == "general"))
        })
        .collect();
    let purpose_rank = |model: &CatalogModel| -> u8 {
        if model.purposes.iter().any(|p| p == "photo") {
            2
        } else {
            1
        }
    };
    let quick = eligible.iter().copied().min_by(|a, b| {
        purpose_rank(b)
            .cmp(&purpose_rank(a))
            .then_with(|| b.speed_tier.cmp(&a.speed_tier))
            .then_with(|| b.speed_factor.total_cmp(&a.speed_factor))
            .then_with(|| a.memory_factor.total_cmp(&b.memory_factor))
            .then_with(|| a.size_bytes.cmp(&b.size_bytes))
            .then_with(|| b.quality_tier.cmp(&a.quality_tier))
            .then_with(|| a.model_id.cmp(&b.model_id))
    });
    let best = eligible.iter().copied().min_by(|a, b| {
        purpose_rank(b)
            .cmp(&purpose_rank(a))
            .then_with(|| b.quality_tier.cmp(&a.quality_tier))
            .then_with(|| b.size_bytes.cmp(&a.size_bytes))
            .then_with(|| b.speed_tier.cmp(&a.speed_tier))
            .then_with(|| a.model_id.cmp(&b.model_id))
    });
    let mut picks = Vec::new();
    if let Some(model) = quick {
        picks.push(("quick", model));
    }
    if let Some(model) = best {
        if quick.is_none_or(|q| q.model_id != model.model_id) {
            picks.push(("best", model));
        }
    }
    picks
}

/// The engine feature that runs the benchmark. Every engine that lists it answers the
/// workload `BENCHMARK_WORKLOAD`; the engine lists no feature of its own for a newer
/// workload, so the benchmark is offered only with this one, never sent to an engine that
/// would not take the request.
const BENCHMARK_FEATURE: &str = "benchmark_v1";
const BENCHMARK_WORKLOAD: &str = "v3";
const BENCHMARK_V4_FEATURE: &str = "benchmark_v4";
const BENCHMARK_V4_WORKLOAD: &str = "v4";
const BENCHMARK_V4_MODEL_ID: &str = "bench_v4_pulse_64x8";
const BENCHMARK_V4_MODEL_NAME: &str = "LocalSR Benchmark v4";

fn benchmark_workload(engine: Option<&crate::types::EngineInfo>) -> AppResult<&'static str> {
    if engine.is_some_and(|engine| engine.features.iter().any(|f| f == BENCHMARK_V4_FEATURE)) {
        Ok(BENCHMARK_V4_WORKLOAD)
    } else if engine.is_some_and(|engine| engine.features.iter().any(|f| f == BENCHMARK_FEATURE)) {
        Ok(BENCHMARK_WORKLOAD)
    } else {
        Err(AppError::Validation(
            "This engine cannot run the benchmark. Update LocalSR.".into(),
        ))
    }
}

#[tauri::command]
pub fn start_benchmark(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    input: Option<StartBenchmarkInput>,
) -> AppResult<()> {
    start_benchmark_checked(&state, input.unwrap_or_default())?;
    emit_state_changed(&app);
    Ok(())
}

fn start_benchmark_checked(state: &Arc<AppState>, input: StartBenchmarkInput) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    if state
        .updates
        .installing
        .load(std::sync::atomic::Ordering::SeqCst)
    {
        return Err(AppError::coded(
            "errors.host.updateInstalling",
            "An update is being installed",
        ));
    }

    ensure_queue_idle(state)?;
    if lock(&state.runtime)?.worker != "ready" {
        return Err(AppError::coded(
            "errors.host.waitWorkerReady",
            "Wait for the inference worker to become ready.",
        ));
    }
    let engine = lock(&state.engine)?.clone();
    let workload = benchmark_workload(engine.as_ref())?;
    let is_v4 = workload == BENCHMARK_V4_WORKLOAD;
    let gpu_only = input.gpu_only.unwrap_or(false);
    if gpu_only {
        let has_accelerator = lock(&state.capabilities)?.devices.iter().any(|d| {
            !d.device_type.eq_ignore_ascii_case("cpu") && !d.id.eq_ignore_ascii_case("cpu")
        });
        if !has_accelerator {
            return Err(AppError::Validation(
                "a GPU-only benchmark requires a supported GPU or NPU".into(),
            ));
        }
    }
    // The scored phase always compares all available devices.
    let _requested_device = input.device;

    let job_id = format!("benchmark-{}", Uuid::new_v4());
    let (include_speeds, mut message) = if is_v4 {
        // Every v4 run includes the unscored phase, even for callers with the old option.
        let mut message = json!({"type":"benchmark_request", "data": {
            "job_id": job_id,
            "model_path": BENCHMARK_V4_MODEL_ID,
            "model_id": BENCHMARK_V4_MODEL_ID,
            "model_name": BENCHMARK_V4_MODEL_NAME,
            "workload": workload,
            "device": "cpu",
            "estimate_all": true,
        }});
        if gpu_only {
            message["data"]["gpu_only"] = json!(true);
        }
        (true, message)
    } else {
        let model_speeds_supported = engine
            .as_ref()
            .is_some_and(|e| e.features.iter().any(|f| f == "speed_probe_v1"));
        let include_speeds = model_speeds_supported && input.model_speeds.unwrap_or(true);

        let installed_models = {
            let catalog = lock(&state.catalog)?;
            let candidates = benchmark_preset_candidates(&catalog.models);
            if candidates.is_empty() {
                return Err(AppError::Config(
                    "benchmark preset models are missing from the catalog".into(),
                ));
            }
            let installed: Vec<serde_json::Value> = candidates
                .into_iter()
                .filter(|(_, model)| model.installed)
                .map(|(preset, model)| {
                    json!({
                        "preset": preset,
                        "model_id": model.model_id,
                        "model_name": model.name,
                        "model_path": model.installed_path.clone().unwrap_or_default(),
                    })
                })
                .collect();
            if installed.is_empty() {
                return Err(AppError::Validation(
                    "download at least one preset model (Quick or Best Quality) before running the benchmark".into(),
                ));
            }
            installed
        };
        let primary = &installed_models[0];
        let mut message = json!({"type":"benchmark_request", "data": {
            "job_id": job_id,
            "model_path": primary["model_path"],
            "model_id": primary["model_id"],
            "model_name": primary["model_name"],
            "workload": workload,
            "device": "all",
            "models": installed_models,
        }});
        if gpu_only {
            message["data"]["gpu_only"] = json!(true);
        }
        if model_speeds_supported {
            let settings = lock(&state.settings)?;
            message["data"]["skip_model_speeds"] = json!(!include_speeds);
            message["data"]["include_kandinsky"] =
                json!(input.kandinsky.unwrap_or(false) && include_speeds);
            message["data"]["precision"] = json!(settings.precision);
            message["data"]["tile"] = json!(settings.tile_size.clamp(64, 1024));
        }
        (include_speeds, message)
    };
    {
        // Lock order: cancellation before runtime. Busy is checked before `prepare`, which
        // would otherwise replace a running benchmark's or batch's scratch bookkeeping.
        let mut cancellation = lock(&state.worker.cancellation)?;
        let mut runtime = lock(&state.runtime)?;
        if !runtime.active_job_id.is_empty() || !runtime.active_batch_job_ids.is_empty() {
            return Err(AppError::Validation(
                "wait for the current work to finish before benchmarking".into(),
            ));
        }
        cancellation.prepare(&job_id, &mut message)?;
        runtime.begin_active_job(job_id.clone());
        runtime.benchmark = Some(crate::benchmark_speeds::BenchmarkProgress::new_with_options(
            include_speeds,
            gpu_only,
        ));
        runtime.status_title = "Benchmark preparing".into();
        runtime.status_detail = if is_v4 {
            "Loading the LocalSR v4 benchmark workload.".into()
        } else {
            "Loading the LocalSR v3 benchmark workload.".into()
        };
        runtime.progress = 0.0;
    }
    if let Err(error) = worker::send(state, &message) {
        lock(&state.worker.cancellation)?.finish()?;
        lock(&state.runtime)?.take_active_job();
        return Err(error);
    }
    crate::stay_awake::sync(state);
    Ok(())
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct LeaderboardSubmitResponse {
    pub status: String,
    pub message: String,
    pub rank: Option<u64>,
    pub percentile: Option<u64>,
    pub total_entries: Option<u64>,
    pub leaderboard_url: Option<String>,
    pub entries: Option<serde_json::Value>,
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct LeaderboardFetchResponse {
    pub status: String,
    pub message: String,
    pub entries: serde_json::Value,
    pub total_runs: Option<u64>,
    pub updated_at: Option<String>,
    pub leaderboard_url: Option<String>,
}

/// Why a leaderboard request failed (C29). The window shows its own sentence for each code and
/// never the raw error. `detail` is only the server's own plain-text reason for a refusal.
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub struct LeaderboardError {
    pub code: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
}

impl LeaderboardError {
    fn code(code: &'static str) -> Self {
        Self { code, detail: None }
    }
}

/// The code for an answer that is not a success. 429 is the server's own "busy"; the rest is a
/// refusal (a read-only server answers 503, a rejected result 422).
fn leaderboard_status_error(status: u16, detail: Option<String>) -> LeaderboardError {
    match status {
        429 => LeaderboardError::code("busy"),
        _ => LeaderboardError {
            code: "refused",
            detail,
        },
    }
}

fn leaderboard_endpoint() -> Option<&'static str> {
    option_env!("LOCALSR_LEADERBOARD_URL")
        .map(str::trim)
        .filter(|value| !value.is_empty())
}

/// A build without an address, or with one that is not https, has no leaderboard.
fn usable_leaderboard_endpoint(endpoint: Option<&str>) -> Result<&str, LeaderboardError> {
    match endpoint {
        Some(value) if value.starts_with("https://") => Ok(value),
        _ => Err(LeaderboardError::code("not_configured")),
    }
}

fn leaderboard_client() -> Result<reqwest::Client, LeaderboardError> {
    reqwest::Client::builder()
        .retry(reqwest::retry::never())
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(8))
        .build()
        .map_err(|_| LeaderboardError::code("unreachable"))
}

fn sanitize_leaderboard_url(raw: Option<&str>) -> Option<String> {
    let trimmed = raw?.trim();
    if trimmed.starts_with("https://") {
        Some(trimmed.to_owned())
    } else {
        None
    }
}

/// Ceilings for what is read from the server, so a hostile or broken answer cannot fill memory.
const LEADERBOARD_GET_LIMIT: usize = 16 * 1024 * 1024;
const LEADERBOARD_POST_LIMIT: usize = 16 * 1024 * 1024;

/// Reads an answer chunk by chunk and stops at the first chunk that passes `limit`.
async fn read_limited_body<S, B, E>(stream: S, limit: usize) -> Result<Vec<u8>, LeaderboardError>
where
    S: futures_util::Stream<Item = Result<B, E>>,
    B: AsRef<[u8]>,
{
    use futures_util::StreamExt;
    futures_util::pin_mut!(stream);
    let mut body = Vec::new();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| LeaderboardError::code("unreachable"))?;
        if body.len() + chunk.as_ref().len() > limit {
            return Err(LeaderboardError::code("refused"));
        }
        body.extend_from_slice(chunk.as_ref());
    }
    Ok(body)
}

async fn read_leaderboard_answer(
    response: reqwest::Response,
    limit: usize,
) -> Result<Vec<u8>, LeaderboardError> {
    if response
        .content_length()
        .is_some_and(|length| length > limit as u64)
    {
        return Err(LeaderboardError::code("refused"));
    }
    read_limited_body(response.bytes_stream(), limit).await
}

fn board_entries(rows: &[serde_json::Value]) -> serde_json::Value {
    serde_json::Value::Array(rows.to_vec())
}

/// The board answer, or a refusal when the body is not a board. An empty board is a board.
fn fetch_answer_from_bytes(bytes: &[u8]) -> Result<LeaderboardFetchResponse, LeaderboardError> {
    let refused = || LeaderboardError::code("refused");
    let body: serde_json::Value = serde_json::from_slice(bytes).map_err(|_| refused())?;
    let rows = match &body {
        serde_json::Value::Array(rows) => rows,
        serde_json::Value::Object(_) => body["entries"].as_array().ok_or_else(refused)?,
        _ => return Err(refused()),
    };
    Ok(LeaderboardFetchResponse {
        status: "ok".into(),
        message: body["message"].as_str().unwrap_or("").to_owned(),
        entries: board_entries(rows),
        total_runs: body["total_runs"]
            .as_u64()
            .or_else(|| body["total_entries"].as_u64()),
        updated_at: body["updated_at"].as_str().map(str::to_owned),
        leaderboard_url: sanitize_leaderboard_url(body["leaderboard_url"].as_str()),
    })
}

/// The answer to a share, or a refusal when it is not what the server sends. Only a well-formed
/// answer may be reported as uploaded.
fn submit_answer_from_bytes(bytes: &[u8]) -> Result<LeaderboardSubmitResponse, LeaderboardError> {
    let refused = || LeaderboardError::code("refused");
    let answer: serde_json::Value = serde_json::from_slice(bytes).map_err(|_| refused())?;
    if !answer.is_object() {
        return Err(refused());
    }
    let number_or_absent = |key: &str| answer[key].is_null() || answer[key].is_u64();
    let message_ok = answer["message"].is_null() || answer["message"].is_string();
    let entries_ok = answer["entries"].is_null() || answer["entries"].is_array();
    let has_content = answer["message"].is_string() || answer["rank"].is_u64();
    if !(number_or_absent("rank")
        && number_or_absent("percentile")
        && number_or_absent("total_entries")
        && message_ok
        && entries_ok
        && has_content)
    {
        return Err(refused());
    }
    Ok(LeaderboardSubmitResponse {
        status: "uploaded".into(),
        message: answer["message"].as_str().unwrap_or("").to_owned(),
        rank: answer["rank"].as_u64(),
        percentile: answer["percentile"].as_u64(),
        total_entries: answer["total_entries"].as_u64(),
        leaderboard_url: sanitize_leaderboard_url(answer["leaderboard_url"].as_str()),
        entries: answer["entries"].as_array().map(|rows| board_entries(rows)),
    })
}

async fn fetch_leaderboard_from(
    endpoint: Option<&str>,
) -> Result<LeaderboardFetchResponse, LeaderboardError> {
    let endpoint = usable_leaderboard_endpoint(endpoint)?;
    let response = leaderboard_client()?
        .get(endpoint)
        .header("Accept", "application/json")
        .header(
            "User-Agent",
            format!("LocalSR/{}", env!("CARGO_PKG_VERSION")),
        )
        .send()
        .await
        .map_err(|_| LeaderboardError::code("unreachable"))?;
    if !response.status().is_success() {
        return Err(leaderboard_status_error(response.status().as_u16(), None));
    }
    fetch_answer_from_bytes(&read_leaderboard_answer(response, LEADERBOARD_GET_LIMIT).await?)
}

#[tauri::command]
pub async fn fetch_benchmark_leaderboard() -> Result<LeaderboardFetchResponse, LeaderboardError> {
    fetch_leaderboard_from(leaderboard_endpoint()).await
}

/// `body` is the text the window showed under "Show the exact data": it is sent as it is, so
/// what leaves the computer is what the person read.
async fn submit_leaderboard_to(
    endpoint: Option<&str>,
    body: String,
    state: &AppState,
) -> Result<LeaderboardSubmitResponse, LeaderboardError> {
    let endpoint = usable_leaderboard_endpoint(endpoint)?;
    let parsed: Value =
        serde_json::from_str(&body).map_err(|_| LeaderboardError::code("refused"))?;
    if !parsed.is_object()
        || !crate::benchmark_speeds::valid_share_body(state, &parsed).unwrap_or(false)
    {
        return Err(LeaderboardError::code("refused"));
    }
    let response = leaderboard_client()?
        .post(endpoint)
        .header("Content-Type", "application/json")
        .header(
            "User-Agent",
            format!("LocalSR/{}", env!("CARGO_PKG_VERSION")),
        )
        .body(body)
        .send()
        .await
        .map_err(|_| LeaderboardError::code("unreachable"))?;
    if !response.status().is_success() {
        let status = response.status().as_u16();
        let bytes = read_leaderboard_answer(response, LEADERBOARD_POST_LIMIT)
            .await
            .unwrap_or_default();
        let answer: serde_json::Value =
            serde_json::from_slice(&bytes).unwrap_or(serde_json::Value::Null);
        let detail = answer["message"]
            .as_str()
            .map(|text| text.chars().take(300).collect::<String>());
        return Err(leaderboard_status_error(status, detail));
    }
    submit_answer_from_bytes(&read_leaderboard_answer(response, LEADERBOARD_POST_LIMIT).await?)
}

#[tauri::command]
pub async fn submit_benchmark_leaderboard(
    state: State<'_, Arc<AppState>>,
    body: String,
) -> Result<LeaderboardSubmitResponse, LeaderboardError> {
    submit_leaderboard_to(leaderboard_endpoint(), body, &state).await
}

/// Only the public board's own address is opened: the address comes from the server's answer.
fn is_public_board_url(url: &str) -> bool {
    url == "https://leaderboard.localsr.com"
        || url
            .strip_prefix("https://leaderboard.localsr.com/")
            .is_some_and(|rest| !rest.contains(['@', '\\', ' ']))
}

#[tauri::command]
pub fn open_leaderboard_page(url: String) -> AppResult<()> {
    if !is_public_board_url(&url) {
        return Err(AppError::Validation(
            "That is not the address of the public leaderboard.".into(),
        ));
    }
    open_detached_coded(&url, &url, "could not open the leaderboard")
}

/// Whether this build has a leaderboard address; nothing is sent to find out.
#[tauri::command]
pub fn benchmark_leaderboard_configured() -> bool {
    usable_leaderboard_endpoint(leaderboard_endpoint()).is_ok()
}

#[tauri::command]
pub fn export_benchmark(state: State<'_, Arc<AppState>>, destination: String) -> AppResult<()> {
    let resolved = state.grants.check_export_file(Path::new(&destination))?;
    let result = lock(&state.latest_benchmark)?.clone().ok_or_else(|| {
        AppError::coded(
            "errors.host.runBenchmarkBeforeExport",
            "Run a benchmark before exporting it.",
        )
    })?;
    write_benchmark_export(&resolved, &serde_json::to_vec_pretty(&result)?)?;
    state.grants.consume_export_file(&resolved);
    Ok(())
}

fn write_benchmark_export(destination: &Path, bytes: &[u8]) -> AppResult<()> {
    if destination.file_name().is_none() {
        return Err(AppError::Validation(
            "choose a benchmark JSON filename".into(),
        ));
    }
    let parent = destination
        .parent()
        .ok_or_else(|| AppError::Validation("benchmark destination is invalid".into()))?;
    if !parent.is_dir() {
        return Err(AppError::Validation(
            "benchmark destination folder does not exist".into(),
        ));
    }
    if destination.exists() {
        return Err(AppError::Validation(
            "the chosen benchmark file already exists; choose a new name".into(),
        ));
    }
    // A short fixed name: the destination's own name may already be at the file
    // system's limit.
    let temporary = parent.join(format!(".localsr-benchmark-{}.tmp", Uuid::new_v4()));
    let export_result = (|| -> AppResult<()> {
        let mut output = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temporary)?;
        output.write_all(bytes)?;
        output.sync_all()?;
        drop(output);
        publish_without_replacing(&temporary, destination, |from, to| fs::hard_link(from, to))?;
        fs::remove_file(&temporary)?;
        Ok(())
    })();
    if export_result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    export_result
}

/// Give `temporary` the name `destination` without replacing a file that is there.
/// A hard link does it atomically; a volume that has none (FAT, exFAT, a network
/// share) gets a copy into a file only this call created.
fn publish_without_replacing(
    temporary: &Path,
    destination: &Path,
    link: impl Fn(&Path, &Path) -> std::io::Result<()>,
) -> AppResult<()> {
    let Err(error) = link(temporary, destination) else {
        return Ok(());
    };
    if destination.exists() {
        return Err(AppError::Validation(
            "the chosen benchmark file already exists; choose a new name".into(),
        ));
    }
    let copied = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(destination)
        .and_then(|mut output| {
            std::io::copy(&mut fs::File::open(temporary)?, &mut output)?;
            output.sync_all()
        });
    if copied.is_err() {
        let _ = fs::remove_file(destination);
        return Err(AppError::Io(error));
    }
    Ok(())
}

/// Decode saved results for the preview. With `showing` (and `against`, which
/// defaults to the Original), each target is "original" or the id of a
/// completed job of this media whose file exists; the host checks that before
/// anything is decoded, and the two previews arrive in the pair slots. The
/// Original side is drawn from the probe thumbnail and is never decoded here.
/// Without targets, the newest completed result is decoded on its own: the
/// fallback the preview uses when the result history cannot be read.
#[tauri::command]
pub fn request_image_comparison(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    showing: Option<String>,
    against: Option<String>,
) -> AppResult<()> {
    let Some(showing) = showing else {
        native_menu::set_comparison_labels(&app, false);
        return request_latest_comparison(&state, media_id);
    };
    let against = against.unwrap_or_else(|| "original".into());
    let (media, showing_path, against_path) = {
        let database = lock(&state.database)?;
        let media = database
            .get_media(&media_id)?
            .ok_or_else(|| AppError::Validation("the selected image is no longer queued".into()))?;
        if media.kind != "image" {
            return Err(AppError::Validation(
                "select an image for this comparison".into(),
            ));
        }
        let runtime = lock(&state.runtime)?;
        let resolve = |target: &str| -> AppResult<String> {
            if target == "original" {
                Ok(String::new())
            } else {
                crate::compare::resolve_pair_target(
                    &database,
                    runtime.last_steps.as_ref(),
                    &media_id,
                    target,
                )
            }
        };
        let showing_path = resolve(&showing)?;
        let against_path = resolve(&against)?;
        (media, showing_path, against_path)
    };
    native_menu::set_comparison_labels(&app, against != "original");
    let requests = {
        let mut runtime = lock(&state.runtime)?;
        let mut stale = vec![
            runtime.comparison_pair.showing.preview_data_url.clone(),
            runtime.comparison_pair.against.preview_data_url.clone(),
        ];
        if let Some(region) = &runtime.comparison_pair.showing.region {
            stale.push(region.data_url.clone());
        }
        if let Some(region) = &runtime.comparison_pair.against.region {
            stale.push(region.data_url.clone());
        }
        let requests = plan_pair_requests(
            &mut runtime,
            &media,
            (&showing, &showing_path),
            (&against, &against_path),
        );
        drop(runtime);
        let database = lock(&state.database)?;
        let runtime = lock(&state.runtime)?;
        let refs: Vec<&str> = stale.iter().map(String::as_str).collect();
        crate::preview_cache::remove_if_unreferenced(
            &state.paths.preview_root,
            &database,
            Some(&runtime),
            &refs,
        )?;
        requests
    };
    for request in requests {
        worker::send(&state, &request)?;
    }
    Ok(())
}

/// Record the requested pair and return the decodes it still needs. A side
/// that already shows the same file keeps its preview, also on the other side;
/// asking again for a fully decoded pair changes nothing. `(target, path)`:
/// the path is empty for the Original.
fn plan_pair_requests(
    runtime: &mut crate::types::RuntimeStatus,
    media: &crate::types::MediaItem,
    showing: (&str, &str),
    against: (&str, &str),
) -> Vec<Value> {
    let previous = &runtime.comparison_pair;
    let current = |slot: &ComparisonSlot, (target, path): (&str, &str)| {
        slot.target_id == target && slot.output_path == path
    };
    let settled =
        |slot: &ComparisonSlot| slot.target_id == "original" || !slot.preview_data_url.is_empty();
    // A side that is still loading or failed is asked for again, as after an
    // engine restart.
    if previous.media_id == media.id
        && current(&previous.showing, showing)
        && current(&previous.against, against)
        && settled(&previous.showing)
        && settled(&previous.against)
    {
        return Vec::new();
    }
    let generation = previous.generation + 1;
    let side = |(target, path): (&str, &str)| -> ComparisonSlot {
        if target == "original" {
            return ComparisonSlot {
                target_id: target.into(),
                width: media.width,
                height: media.height,
                ..Default::default()
            };
        }
        [&previous.showing, &previous.against]
            .into_iter()
            .filter(|_| previous.media_id == media.id)
            .find(|slot| current(slot, (target, path)) && !slot.preview_data_url.is_empty())
            .cloned()
            .map(|mut slot| {
                slot.region = None;
                slot.requested_region = None;
                slot.file = None;
                slot
            })
            .unwrap_or_else(|| ComparisonSlot {
                target_id: target.into(),
                output_path: path.into(),
                ..Default::default()
            })
    };
    let pair = ComparisonPair {
        media_id: media.id.clone(),
        generation,
        showing: side(showing),
        against: side(against),
        region_request_id: 0,
    };
    let requests = [("showing", &pair.showing), ("against", &pair.against)]
        .into_iter()
        .filter(|(_, slot)| slot.target_id != "original" && slot.preview_data_url.is_empty())
        .map(|(name, slot)| {
            json!({"type": "preview_request", "data": {
                "image_path": slot.output_path,
                "max_dimension": worker::RESULT_PREVIEW_MAX_DIMENSION,
                "comparison": true,
                "slot": name,
                "generation": generation,
                "target_id": slot.target_id,
            }})
        })
        .collect();
    runtime.comparison_pair = pair;
    requests
}

/// The newest completed result of an image, as one bounded comparison.
fn request_latest_comparison(state: &AppState, media_id: String) -> AppResult<()> {
    let output = {
        let database = lock(&state.database)?;
        let media = database
            .get_media(&media_id)?
            .ok_or_else(|| AppError::Validation("the selected image is no longer queued".into()))?;
        if media.kind != "image" {
            return Err(AppError::Validation(
                "select an image for this comparison".into(),
            ));
        }
        database
            .latest_completed_output_for_media(&media_id)?
            .ok_or_else(|| {
                AppError::coded(
                    "errors.host.imageNoCompletedOutput",
                    "This image has no completed output.",
                )
            })?
    };
    crate::results::ensure_not_linked(Path::new(&output))?;
    if !Path::new(&output).is_file() {
        return Err(AppError::Validation(
            "the completed image is no longer available".into(),
        ));
    }
    let stale = {
        let mut runtime = lock(&state.runtime)?;
        if runtime.comparison_media_id == media_id
            && runtime.comparison_output_path == output
            && !runtime.comparison_preview_data_url.is_empty()
        {
            return Ok(());
        }
        runtime.comparison_media_id = media_id;
        runtime.comparison_output_path = output.clone();
        runtime.comparison_error.clear();
        std::mem::take(&mut runtime.comparison_preview_data_url)
    };
    if !stale.is_empty() {
        let database = lock(&state.database)?;
        let runtime = lock(&state.runtime)?;
        crate::preview_cache::remove_if_unreferenced(
            &state.paths.preview_root,
            &database,
            Some(&runtime),
            &[stale.as_str()],
        )?;
    }
    // A single bounded comparison is retained independently of the active
    // job. The worker response carries its path, so a late response from a
    // previously selected result cannot replace the current comparison.
    worker::send(
        state,
        &json!({
            "type": "preview_request",
            "data": {"image_path": output, "max_dimension": worker::RESULT_PREVIEW_MAX_DIMENSION, "comparison": true}
        }),
    )
}

#[tauri::command]
#[allow(clippy::too_many_arguments)]
pub async fn prepare_video_comparison(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    media_id: String,
    request_id: String,
    force_compatible: bool,
    result_id: Option<String>,
    defer_conversion: Option<bool>,
    playback_codecs: Option<Vec<String>>,
    playhead: Option<f64>,
) -> AppResult<VideoComparisonSources> {
    let cancel = state.video_preview.begin(&request_id)?;
    let state = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || {
        video_comparison_sources(
            &state,
            &app,
            &media_id,
            &request_id,
            force_compatible,
            result_id.as_deref(),
            defer_conversion.unwrap_or(false),
            playback_codecs.unwrap_or_default(),
            playhead.unwrap_or(0.0),
            cancel,
        )
    })
    .await
    .map_err(|error| AppError::Worker(format!("Playback preparation failed: {error}")))?
}

#[tauri::command]
pub async fn prepare_compare_video(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    generation: u64,
    request_id: String,
    force_compatible: bool,
    defer_conversion: Option<bool>,
    playhead: Option<f64>,
) -> AppResult<CompareVideoSources> {
    let slot_inputs = {
        let database = lock(&state.database)?;
        let mut runtime = lock(&state.runtime)?;
        crate::compare::video_inputs(&database, &mut runtime.compare, generation)?
    };
    let cancel = state.video_preview.begin(&request_id)?;
    let state = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || {
        compare_video_sources(
            &state,
            &app,
            &request_id,
            &slot_inputs,
            force_compatible,
            defer_conversion.unwrap_or(false),
            playhead,
            cancel,
        )
    })
    .await
    .map_err(|error| AppError::Worker(format!("Playback preparation failed: {error}")))?
}

/// A completed video result: the real path of a file the engine wrote, never what a
/// link left in its place points to.
fn canonical_result_video(path: PathBuf) -> AppResult<PathBuf> {
    crate::results::ensure_not_linked(&path)?;
    canonical_video(path)
}

/// The real path of a video file (or image-sequence folder), or the message that it is gone
/// (a deleted or moved file) instead of the system's own error text.
fn canonical_video(path: PathBuf) -> AppResult<PathBuf> {
    canonical_media_video(path, false)
}

fn canonical_media_video(path: PathBuf, image_sequence: bool) -> AppResult<PathBuf> {
    match fs::canonicalize(path) {
        Ok(real) if real.is_file() || (image_sequence && real.is_dir()) => Ok(real),
        _ => Err(AppError::Validation(
            "the original or enhanced video is no longer available".into(),
        )),
    }
}

struct VideoComparisonTarget {
    original: PathBuf,
    enhanced: Option<PathBuf>,
    enhanced_recorded: Option<PathBuf>,
    start_frame: Option<u64>,
    end_frame: Option<u64>,
    kept_frames: Option<u64>,
    image_sequence: bool,
    sequence_fps: Option<f64>,
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
fn with_media_server<T>(
    state: &AppState,
    f: impl FnOnce(&crate::media_server::MediaServer) -> AppResult<T>,
) -> AppResult<T> {
    let mut server = lock(&state.media_server)?;
    if server.is_none() {
        *server = Some(crate::media_server::MediaServer::start()?);
    }
    f(server.as_ref().expect("media server was initialized"))
}

/// Whether the codec probe accepts each of the two probed files as this webview plays it.
fn playable_files(
    inputs: &[&Path; 2],
    info: &[crate::video_preview::PreviewStreamInfo],
    playback_codecs: &[String],
) -> [bool; 2] {
    let accepted = |index: usize| {
        info.len() == 2
            && crate::video_preview::supports_direct_playback(
                inputs[index],
                &info[index],
                playback_codecs,
            )
    };
    [accepted(0), accepted(1)]
}

fn resolve_video_comparison_target(
    state: &AppState,
    media_id: &str,
    result_id: Option<&str>,
) -> AppResult<VideoComparisonTarget> {
    let database = lock(&state.database)?;
    let media = database
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("the selected video is no longer queued".into()))?;
    if media.kind != "video" {
        return Err(AppError::Validation(
            "video playback is available only for videos".into(),
        ));
    }
    state.grants.check_media_input(Path::new(&media.path))?;
    let selected = database.media_video_result(media_id, result_id)?;
    let image_sequence = media.image_sequence;
    let sequence_fps = media.sequence_fps;
    let original = canonical_media_video(PathBuf::from(media.path), image_sequence)?;
    let (enhanced, enhanced_recorded, start_frame, end_frame, kept_frames) = match selected {
        Some(found) => {
            let recorded = PathBuf::from(found.output_path);
            let canonical = canonical_result_video(recorded.clone())?;
            (
                Some(canonical),
                Some(recorded),
                found.start_frame,
                found.end_frame,
                found.kept_frames,
            )
        }
        None => (None, None, None, None, None),
    };
    Ok(VideoComparisonTarget {
        original,
        enhanced,
        enhanced_recorded,
        start_frame,
        end_frame,
        kept_frames,
        image_sequence,
        sequence_fps,
    })
}

#[cfg(test)]
pub(crate) fn resolve_video_comparison_inputs(
    state: &AppState,
    media_id: &str,
    result_id: Option<&str>,
) -> AppResult<(PathBuf, Option<PathBuf>)> {
    let target = resolve_video_comparison_target(state, media_id, result_id)?;
    Ok((target.original, target.enhanced))
}

#[allow(clippy::too_many_arguments)]
fn video_comparison_sources(
    state: &AppState,
    app: &AppHandle,
    media_id: &str,
    request_id: &str,
    force_compatible: bool,
    result_id: Option<&str>,
    defer_conversion: bool,
    playback_codecs: Vec<String>,
    playhead: f64,
    cancel: Arc<std::sync::atomic::AtomicBool>,
) -> AppResult<VideoComparisonSources> {
    let target = resolve_video_comparison_target(state, media_id, result_id)?;
    let original = target.original;
    let enhanced = target.enhanced;
    let enhanced_recorded = target.enhanced_recorded;
    let prefer_mp4 = cfg!(target_os = "macos") && !force_compatible;

    // A finished pair can use the real files when both are supported by this
    // webview. Section clips retain the compositor's exact source-frame trim.
    let mut both_supported = false;
    // Whether the codec probe accepted each file of the pair as it is (PA-07), once known.
    let mut pair_playable: Option<[bool; 2]> = None;
    if let Some(path) = enhanced.as_ref() {
        if !target.image_sequence
            && !force_compatible
            && target.start_frame.is_none()
            && target.end_frame.is_none()
        {
            let inputs = [original.as_path(), path.as_path()];
            if let Ok(info) = state.video_preview.probe_finished_pair(
                &inputs,
                &state.paths.work_root,
                worker::codec_helper_command(state, app)?,
                Arc::clone(&cancel),
            ) {
                let playable = playable_files(&inputs, &info, &playback_codecs);
                pair_playable = Some(playable);
                both_supported = info.len() == 2
                    && (info[0].fps - info[1].fps).abs() < 0.001
                    && (info[0].frames == info[1].frames
                        || target
                            .kept_frames
                            .is_some_and(|kept| kept <= info[0].frames && kept == info[1].frames))
                    && playable.iter().all(|playable| *playable);
            }
        }
    }
    // The request uses the result's timeline, including a section's relative time.
    let window_start = Some(crate::video_preview::preview_window_start(playhead));
    if let Some(enhanced_path) = enhanced
        .as_ref()
        .filter(|_| crate::video_preview::finished_preview_needs_combined(true, both_supported))
    {
        let compare_inputs = vec![
            crate::video_preview::ComparePlaybackInput {
                path: original.clone(),
                kept_frames: None,
                start_frame: target.start_frame,
                end_frame: target.end_frame,
                image_sequence: target.image_sequence,
                sequence_fps: target.sequence_fps,
            },
            crate::video_preview::ComparePlaybackInput {
                path: enhanced_path.clone(),
                kept_frames: target.kept_frames,
                start_frame: None,
                end_frame: None,
                image_sequence: false,
                sequence_fps: None,
            },
        ];
        if defer_conversion
            && !state.video_preview.is_compare_cached(
                &compare_inputs,
                &state.paths.work_root,
                prefer_mp4,
                window_start,
            )?
        {
            return Err(AppError::Validation(
                "This video needs a playback conversion. It will load when the current video is done."
                    .into(),
            ));
        }
        let reporter = app.clone();
        let request = request_id.to_owned();
        let media = media_id.to_owned();
        let combined_result = state.video_preview.convert_compare(
            &compare_inputs,
            &state.paths.work_root,
            prefer_mp4,
            window_start,
            || worker::codec_helper_command(state, app),
            Arc::clone(&cancel),
            move |mut data| {
                data["request_id"] = json!(request);
                data["media_id"] = json!(media);
                let _ = reporter.emit("video-comparison-progress", data);
            },
        );
        if cancel.load(std::sync::atomic::Ordering::SeqCst) {
            return Err(AppError::Validation(
                crate::video_preview::PLAYBACK_CANCELLED_MESSAGE.into(),
            ));
        }
        match combined_result {
            Ok(prepared) => {
                // Re-verify the recorded result path was not replaced by a symlink during conversion.
                if let Some(recorded) = enhanced_recorded.as_deref() {
                    if canonical_result_video(recorded.to_path_buf())? != *enhanced_path {
                        return Err(AppError::Validation(
                            "this result's file is no longer available".into(),
                        ));
                    }
                }
                return windowed_comparison_sources(
                    state,
                    app,
                    &prepared,
                    &original,
                    Some(enhanced_path.as_path()),
                    force_compatible,
                );
            }
            // An odd stream or a helper error falls back to the two files side by side, as
            // before windowed playback, when both play as they are (no whole-clip copy, #269)
            // and the codec probe accepts each of them (PA-07).
            Err(error) => {
                let inputs = [original.as_path(), enhanced_path.as_path()];
                let playable = match pair_playable {
                    Some(playable) => playable,
                    // A section clip skipped the probe above: ask it now, for files the
                    // fallback could play at all.
                    None if !target.image_sequence
                        && !force_compatible
                        && inputs
                            .iter()
                            .all(|path| !crate::video_preview::needs_conversion(path)) =>
                    {
                        state
                            .video_preview
                            .probe_finished_pair(
                                &inputs,
                                &state.paths.work_root,
                                worker::codec_helper_command(state, app)?,
                                Arc::clone(&cancel),
                            )
                            .map(|info| playable_files(&inputs, &info, &playback_codecs))
                            .unwrap_or([false, false])
                    }
                    None => [false, false],
                };
                if !crate::video_preview::combined_preview_falls_back(
                    &error,
                    force_compatible,
                    &[(inputs[0], playable[0]), (inputs[1], playable[1])],
                ) {
                    return Err(error);
                }
                eprintln!(
                    "LocalSR: combined preview conversion failed, falling back to dual video sources: {error}"
                );
            }
        }
    }

    if enhanced.is_none() {
        // The source alone (no result yet). A file this webview plays as it is needs no copy;
        // anything else plays from the 10 s window around the playhead, never from a copy of
        // the whole clip (issue #269).
        // MP4 and MOV are probed too (PA-07): WebView2 without the HEVC Video Extensions, and the
        // Linux AppImage for H.264/HEVC, open them but show no picture.
        let directly_playable = !target.image_sequence
            && !force_compatible
            && crate::video_preview::may_play_directly(&original)
            && state
                .video_preview
                .probe_finished_pair(
                    &[original.as_path()],
                    &state.paths.work_root,
                    worker::codec_helper_command(state, app)?,
                    Arc::clone(&cancel),
                )
                .is_ok_and(|info| {
                    info.len() == 1
                        && crate::video_preview::supports_direct_playback(
                            &original,
                            &info[0],
                            &playback_codecs,
                        )
                });
        match crate::video_preview::source_preview_plan(
            &original,
            force_compatible,
            directly_playable,
        ) {
            crate::video_preview::SourcePreview::AsIs => both_supported = directly_playable,
            crate::video_preview::SourcePreview::Window => {
                let inputs = vec![crate::video_preview::ComparePlaybackInput {
                    path: original.clone(),
                    kept_frames: None,
                    start_frame: None,
                    end_frame: None,
                    image_sequence: target.image_sequence,
                    sequence_fps: target.sequence_fps,
                }];
                if defer_conversion
                    && !state.video_preview.is_compare_cached(
                        &inputs,
                        &state.paths.work_root,
                        prefer_mp4,
                        window_start,
                    )?
                {
                    return Err(AppError::Validation(
                        "This video needs a playback conversion. It will load when the current video is done."
                            .into(),
                    ));
                }
                let reporter = app.clone();
                let request = request_id.to_owned();
                let media = media_id.to_owned();
                let prepared = state.video_preview.convert_compare(
                    &inputs,
                    &state.paths.work_root,
                    prefer_mp4,
                    window_start,
                    || worker::codec_helper_command(state, app),
                    Arc::clone(&cancel),
                    move |mut data| {
                        data["request_id"] = json!(request);
                        data["media_id"] = json!(media);
                        let _ = reporter.emit("video-comparison-progress", data);
                    },
                );
                if cancel.load(std::sync::atomic::Ordering::SeqCst) {
                    return Err(AppError::Validation(
                        crate::video_preview::PLAYBACK_CANCELLED_MESSAGE.into(),
                    ));
                }
                // A failed window reports its error; nothing falls back to a whole-clip copy.
                return windowed_comparison_sources(
                    state,
                    app,
                    &prepared?,
                    &original,
                    None,
                    force_compatible,
                );
            }
        }
    }

    let mut converted = false;
    let mut playback = |path: PathBuf| -> AppResult<PathBuf> {
        if !both_supported && (force_compatible || crate::video_preview::needs_conversion(&path)) {
            if defer_conversion {
                return Err(AppError::Validation(
                    "This video needs a playback conversion. It will load when the current video is done.".into(),
                ));
            }
            if force_compatible || !crate::video_preview::is_native_playback_container(&path) {
                converted = true;
            }
            let reporter = app.clone();
            let request = request_id.to_owned();
            let media = media_id.to_owned();
            state.video_preview.convert(
                &path,
                &state.paths.work_root,
                worker::codec_helper_command(state, app)?,
                Arc::clone(&cancel),
                move |mut data| {
                    data["request_id"] = json!(request);
                    data["media_id"] = json!(media);
                    let _ = reporter.emit("video-comparison-progress", data);
                },
            )
        } else {
            Ok(path)
        }
    };
    let original = playback(original)?;
    let enhanced = enhanced.map(&mut playback).transpose()?;
    if cancel.load(std::sync::atomic::Ordering::SeqCst) {
        return Err(AppError::Validation(
            crate::video_preview::PLAYBACK_CANCELLED_MESSAGE.into(),
        ));
    }
    if let Some(recorded) = enhanced_recorded.as_deref() {
        if both_supported
            && canonical_result_video(recorded.to_path_buf())?
                != *enhanced.as_ref().expect("finished pair")
        {
            return Err(AppError::Validation(
                "this result's file is no longer available".into(),
            ));
        }
        let _ = canonical_result_video(recorded.to_path_buf())?;
    }
    if let Some(enhanced_path) = enhanced.as_deref() {
        crate::results::ensure_not_linked(enhanced_path)?;
    }
    allow_video_preview_pair(&app.asset_protocol_scope(), &original, enhanced.as_deref())?;
    // Use the loopback HTTP MediaServer on macOS and Linux for proper byte-range seeking
    // without WKURLSchemeHandler full-file buffering or per-chunk file re-opens.
    #[cfg(any(target_os = "linux", target_os = "macos"))]
    let (original_url, enhanced_url) = with_media_server(state, |server| {
        Ok((
            Some(server.url_for(&original)?),
            enhanced
                .as_deref()
                .map(|path| server.url_for(path))
                .transpose()?,
        ))
    })?;
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    let (original_url, enhanced_url) = (None, None);
    Ok(crate::video_preview::sources(
        original,
        enhanced,
        original_url,
        enhanced_url,
        converted,
    ))
}

/// The sources of a windowed playback copy: two slots for a finished pair, one for the source
/// alone. The real files stay authorized next to the copy.
fn windowed_comparison_sources(
    state: &AppState,
    app: &AppHandle,
    prepared: &crate::video_preview::PreparedComparePlayback,
    original: &Path,
    enhanced: Option<&Path>,
    force_compatible: bool,
) -> AppResult<VideoComparisonSources> {
    let scope = app.asset_protocol_scope();
    scope.allow_file(&prepared.video_path).map_err(|error| {
        AppError::Config(format!(
            "could not authorize the combined video preview: {error}"
        ))
    })?;
    for slot in &prepared.slots {
        if let Some(audio) = &slot.audio_path {
            scope.allow_file(audio).map_err(|error| {
                AppError::Config(format!("could not authorize the preview audio: {error}"))
            })?;
        }
    }
    // The player plays `combined.video_url`; the real files are authorized as before.
    allow_video_preview_pair(&scope, original, enhanced)?;
    #[cfg(any(target_os = "linux", target_os = "macos"))]
    let (original_url, enhanced_url, combined_video_url, combined_audio_urls) =
        with_media_server(state, |server| {
            let orig_url = if original.is_file() {
                Some(server.url_for(original)?)
            } else {
                None
            };
            let enh_url = enhanced.map(|path| server.url_for(path)).transpose()?;
            let video_url = Some(server.url_for(&prepared.video_path)?);
            let audio_urls = prepared
                .slots
                .iter()
                .map(|slot| {
                    slot.audio_path
                        .as_deref()
                        .map(|path| server.url_for(path))
                        .transpose()
                })
                .collect::<AppResult<Vec<_>>>()?;
            Ok((orig_url, enh_url, video_url, audio_urls))
        })?;
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    let (original_url, enhanced_url, combined_video_url, combined_audio_urls): (
        Option<String>,
        Option<String>,
        Option<String>,
        Vec<Option<String>>,
    ) = (None, None, None, vec![None; prepared.slots.len()]);
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    let _ = state;

    let slots: Vec<CompareVideoSlot> = prepared
        .slots
        .iter()
        .zip(combined_audio_urls)
        .map(|(p, audio_url)| CompareVideoSlot {
            x: p.x,
            y: p.y,
            width: p.width,
            height: p.height,
            fps: p.fps,
            duration: p.duration,
            frames: p.frames,
            audio_path: p
                .audio_path
                .as_ref()
                .map(|path| path.to_string_lossy().into_owned())
                .unwrap_or_default(),
            audio_url,
        })
        .collect();
    // The same notes as before windows: a pair names its sides, and the source alone keeps the
    // note of its former whole-clip copy (shown when that copy was not an MP4/MOV as it is).
    let (note, shown) = if enhanced.is_some() {
        (
            "Compatible SDR playback copy · up to 1280 px per side. Source and saved exports are unchanged.",
            force_compatible,
        )
    } else {
        (
            "Compatible SDR playback copy · up to 1280 px. Source and saved export are unchanged.",
            force_compatible || !crate::video_preview::is_native_playback_container(original),
        )
    };
    Ok(VideoComparisonSources {
        playback_note: if shown { note.into() } else { String::new() },
        original_path: original.to_string_lossy().into_owned(),
        enhanced_path: enhanced
            .map(|path| path.to_string_lossy().into_owned())
            .unwrap_or_default(),
        original_url,
        enhanced_url,
        window_start: prepared.window_start,
        full_duration: prepared.full_duration,
        combined: Some(CompareVideoSources {
            playback_note: note.into(),
            video_path: prepared.video_path.to_string_lossy().into_owned(),
            video_url: combined_video_url,
            width: prepared.width,
            height: prepared.height,
            duration: prepared.duration,
            window_start: None,
            full_duration: None,
            slots,
        }),
    })
}

#[allow(clippy::too_many_arguments)]
fn compare_video_sources(
    state: &AppState,
    app: &AppHandle,
    request_id: &str,
    slot_inputs: &[Option<crate::compare::CompareVideoInput>],
    force_compatible: bool,
    defer_conversion: bool,
    playhead: Option<f64>,
    cancel: Arc<std::sync::atomic::AtomicBool>,
) -> AppResult<CompareVideoSources> {
    let prefer_mp4 = cfg!(target_os = "macos") && !force_compatible;
    // Like the preview: the 10 s window around the playhead, never a copy of whole clips (#269).
    let window_start = crate::video_preview::compare_preview_window(playhead);
    let mut ready_positions = Vec::new();
    let mut compare_inputs = Vec::new();
    for (index, maybe) in slot_inputs.iter().enumerate() {
        let Some(input) = maybe else {
            continue;
        };
        let path = PathBuf::from(&input.path);
        let canonical = if input.is_result {
            canonical_result_video(path)?
        } else {
            state.grants.check_media_input(&path)?;
            canonical_media_video(path, input.image_sequence)?
        };
        ready_positions.push(index);
        compare_inputs.push(crate::video_preview::ComparePlaybackInput {
            path: canonical,
            kept_frames: input.kept_frames,
            start_frame: None,
            end_frame: None,
            image_sequence: input.image_sequence,
            sequence_fps: input.sequence_fps_bits.map(f64::from_bits),
        });
    }
    if compare_inputs.is_empty() {
        return Err(AppError::Validation(
            "Choose an available video in Compare".into(),
        ));
    }
    if defer_conversion
        && !state.video_preview.is_compare_cached(
            &compare_inputs,
            &state.paths.work_root,
            prefer_mp4,
            window_start,
        )?
    {
        return Err(AppError::Validation(
            "This video needs a playback conversion. It will load when the current video is done."
                .into(),
        ));
    }
    let reporter = app.clone();
    let request = request_id.to_owned();
    let prepared = state.video_preview.convert_compare(
        &compare_inputs,
        &state.paths.work_root,
        prefer_mp4,
        window_start,
        || worker::codec_helper_command(state, app),
        Arc::clone(&cancel),
        move |mut data| {
            data["request_id"] = json!(request);
            data["media_id"] = json!("");
            let _ = reporter.emit("video-comparison-progress", data);
        },
    )?;
    if cancel.load(std::sync::atomic::Ordering::SeqCst) {
        return Err(AppError::Validation(
            crate::video_preview::PLAYBACK_CANCELLED_MESSAGE.into(),
        ));
    }
    let scope = app.asset_protocol_scope();
    scope.allow_file(&prepared.video_path).map_err(|error| {
        AppError::Config(format!(
            "could not authorize the combined video preview: {error}"
        ))
    })?;
    for slot in &prepared.slots {
        if let Some(audio) = &slot.audio_path {
            scope.allow_file(audio).map_err(|error| {
                AppError::Config(format!(
                    "could not authorize the Compare audio preview: {error}"
                ))
            })?;
        }
    }
    #[cfg(any(target_os = "linux", target_os = "macos"))]
    let media_server_urls = with_media_server(state, |server| {
        let video_url = Some(server.url_for(&prepared.video_path)?);
        let audio_urls = prepared
            .slots
            .iter()
            .map(|slot| {
                slot.audio_path
                    .as_deref()
                    .map(|path| server.url_for(path))
                    .transpose()
            })
            .collect::<AppResult<Vec<_>>>()?;
        Ok((video_url, audio_urls))
    })?;
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    let media_server_urls: (Option<String>, Vec<Option<String>>) =
        (None, vec![None; prepared.slots.len()]);

    let mut slots: Vec<CompareVideoSlot> = (0..slot_inputs.len())
        .map(|_| CompareVideoSlot {
            x: 0,
            y: 0,
            width: 0,
            height: 0,
            fps: 0.0,
            duration: 0.0,
            frames: 0,
            audio_path: String::new(),
            audio_url: None,
        })
        .collect();
    for (ready_idx, &slot_idx) in ready_positions.iter().enumerate() {
        let p = &prepared.slots[ready_idx];
        slots[slot_idx] = CompareVideoSlot {
            x: p.x,
            y: p.y,
            width: p.width,
            height: p.height,
            fps: p.fps,
            duration: p.duration,
            frames: p.frames,
            audio_path: p
                .audio_path
                .as_ref()
                .map(|path| path.to_string_lossy().into_owned())
                .unwrap_or_default(),
            audio_url: media_server_urls.1[ready_idx].clone(),
        };
    }
    Ok(CompareVideoSources {
        playback_note:
            "Compatible SDR playback copy · up to 1280 px per side. Source and saved exports are unchanged."
                .into(),
        video_path: prepared.video_path.to_string_lossy().into_owned(),
        video_url: media_server_urls.0,
        width: prepared.width,
        height: prepared.height,
        duration: prepared.duration,
        window_start: prepared.window_start,
        full_duration: prepared.full_duration,
        slots,
    })
}

#[tauri::command]
pub fn cancel_video_comparison(
    state: State<'_, Arc<AppState>>,
    request_id: String,
) -> AppResult<()> {
    state.video_preview.cancel(&request_id)
}

fn allow_video_preview_pair(
    scope: &tauri::scope::fs::Scope,
    original: &Path,
    enhanced: Option<&Path>,
) -> AppResult<()> {
    // Authorize only these canonical files (the source, and the result once
    // there is one) for this app session. Tauri's
    // forbid_file is a permanent deny, not the inverse of allow_file: revoking
    // on selection change prevented every subsequent visit to the same video.
    // The unmounted player releases its media elements; no folder is authorized.
    if original.is_file() {
        scope.allow_file(original).map_err(|error| {
            AppError::Config(format!(
                "could not authorize the original video preview: {error}"
            ))
        })?;
    }
    let Some(enhanced) = enhanced else {
        return Ok(());
    };
    scope.allow_file(enhanced).map_err(|error| {
        AppError::Config(format!(
            "could not authorize the enhanced video preview: {error}"
        ))
    })
}

#[tauri::command]
pub fn refresh_capabilities(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    worker::send(&state, &json!({"type": "capabilities_request", "data": {}}))
}

pub(crate) fn clear_device_crash_checked(
    state: &AppState,
    device_id: &str,
    family: Option<&str>,
) -> AppResult<()> {
    let device_id = device_id.trim();
    if device_id.is_empty() {
        return Err(AppError::Validation("device_id must not be empty".into()));
    }
    let family = family.map(str::trim).filter(|value| !value.is_empty());
    worker::send(
        state,
        &json!({
            "type": "clear_device_crash_request",
            "data": { "device_id": device_id, "family": family }
        }),
    )
}

#[tauri::command]
pub fn clear_device_crash(
    state: State<'_, Arc<AppState>>,
    device_id: String,
    family: Option<String>,
) -> AppResult<()> {
    clear_device_crash_checked(&state, &device_id, family.as_deref())
}

#[tauri::command]
pub fn probe_path(state: State<'_, Arc<AppState>>, app: AppHandle, path: String) -> AppResult<()> {
    let (encoded, is_queued, is_video) = probe_path_checked(&state, &path)?;
    // A queued source must update its own persisted thumbnail. `preview_ready`
    // is reserved for the completed output comparison.
    if is_queued {
        lock(&state.database)?.start_media_probe(&encoded)?;
        emit_state_changed(&app);
    }
    let result = if is_queued || is_video {
        worker::send(&state, &worker::media_probe_request(&state, &encoded))
    } else {
        worker::send(
            &state,
            &json!({
                "type": "preview_request",
                "data": {"image_path": encoded, "max_dimension": 2048}
            }),
        )
    };
    if let Err(error) = &result {
        if is_queued {
            lock(&state.database)?.fail_media_probe(&encoded, &error.to_string())?;
            emit_state_changed(&app);
        }
    }
    result
}

pub(crate) fn probe_path_checked(state: &AppState, path: &str) -> AppResult<(String, bool, bool)> {
    let last_output = lock(&state.runtime)?.last_output_path.clone();
    // The recorded spelling must identify the result itself, including sequence folders.
    let is_last_output = !last_output.is_empty()
        && last_output == path
        && crate::results::ensure_not_linked(Path::new(path)).is_ok();
    if !is_last_output {
        state.grants.check_media_input(Path::new(path))?;
    }
    let canonical = fs::canonicalize(path)?;
    let encoded = canonical.to_string_lossy().into_owned();
    let queued_media = lock(&state.database)?.get_media_by_path(&encoded)?;
    if queued_media.is_none() && !is_last_output {
        return Err(AppError::Validation(
            "preview path was not authorized by the media queue".into(),
        ));
    }
    Ok((
        encoded,
        queued_media.is_some(),
        queued_media
            .as_ref()
            .is_some_and(|item| item.kind == "video")
            || media_kind(&canonical) == Some("video")
            || (is_last_output && crate::results::is_sequence_result(&canonical)),
    ))
}

#[tauri::command]
pub async fn download_model(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    model_id: String,
    accepted_terms: bool,
) -> AppResult<()> {
    downloads::download_model(state.inner().clone(), app, model_id, accepted_terms).await
}

/// Remove an installed catalog checkpoint from the shared model directory.
///
/// Only files that the catalog itself placed under `model_root` are eligible,
/// so a user-supplied custom checkpoint elsewhere on disk is never touched.
/// Processing and downloads must be idle: a job may be reading the file.
#[tauri::command]
pub fn remove_model(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    model_id: String,
) -> AppResult<()> {
    remove_model_checked(&state, &model_id)?;
    emit_state_changed(&app);
    Ok(())
}

fn remove_model_checked(state: &AppState, model_id: &str) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    ensure_not_moving_models(state)?;
    ensure_not_missing_model_root(state)?;
    if !lock(&state.runtime)?.active_job_id.is_empty() {
        return Err(AppError::Validation(
            "finish or cancel processing before removing a model".into(),
        ));
    }
    if !lock(&state.downloads)?.is_empty() {
        return Err(AppError::Validation(
            "wait for the current download to finish before removing a model".into(),
        ));
    }
    let model_root = state.model_root();
    let path = {
        let catalog = lock(&state.catalog)?;
        match catalog
            .models
            .iter()
            .chain(&catalog.step_downloads)
            .find(|model| model.model_id == model_id)
        {
            Some(model) if !model.installed => {
                return Err(AppError::Validation("the model is not installed".into()));
            }
            Some(model) => {
                Some(model_root.join(crate::catalog::safe_model_filename(&model.filename)?))
            }
            None => match crate::catalog::retired_model(model_id) {
                Some(retired) => {
                    let candidate =
                        model_root.join(crate::catalog::safe_model_filename(retired.filename)?);
                    if !fs::symlink_metadata(&candidate)
                        .is_ok_and(|meta| meta.file_type().is_file())
                    {
                        return Err(AppError::Validation("the model is not installed".into()));
                    }
                    Some(candidate)
                }
                None => None,
            },
        }
    };
    match path {
        Some(path) => {
            {
                let db = lock(&state.database)?;
                if db.unfinished_job_needs_model(&path)?
                    || db.unfinished_job_needs_step_download(model_id)?
                {
                    return Err(AppError::Validation(
                        "a queued job still needs this model; finish or cancel it first".into(),
                    ));
                }
            }
            if path.is_file() {
                fs::remove_file(&path)?;
            }
            state.refresh_catalog()?;
        }
        // Editing and catalog bundles live beside the single-file models; shared files survive.
        None if remove_catalog_bundle(state, model_id)? => {}
        None if remove_edit_bundle(state, model_id)? => {}
        None => {
            return Err(AppError::Validation("unknown model".into()));
        }
    }
    Ok(())
}

#[tauri::command]
pub fn cancel_download(state: State<'_, Arc<AppState>>, model_id: String) -> AppResult<()> {
    downloads::cancel_download(&state, &model_id)
}

#[tauri::command]
pub fn import_catalog_model(
    state: State<'_, Arc<AppState>>,
    app: AppHandle,
    model_id: String,
    source_path: String,
    accepted_terms: bool,
) -> AppResult<()> {
    crate::updates::ensure_not_installing(&state)?;
    let _scheduler = lock(&state.scheduler)?;
    import_catalog_model_checked(&state, &model_id, &source_path, accepted_terms)?;
    emit_state_changed(&app);
    Ok(())
}

pub(crate) fn import_catalog_model_checked(
    state: &AppState,
    model_id: &str,
    source_path: &str,
    accepted_terms: bool,
) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    ensure_not_moving_models(state)?;
    ensure_not_missing_model_root(state)?;
    let (filename, size_bytes, sha256, terms_required) = {
        let catalog = lock(&state.catalog)?;
        let model = catalog
            .models
            .iter()
            .chain(&catalog.step_downloads)
            .find(|model| model.model_id == model_id)
            .ok_or_else(|| AppError::Validation("unknown catalog model".into()))?;
        if model.is_coming_soon() {
            return Err(AppError::Validation(
                crate::types::coming_soon_error_message(&model.name),
            ));
        }
        (
            catalog::safe_model_filename(&model.filename)?.to_owned(),
            model.size_bytes,
            model.sha256.clone(),
            model.terms_acceptance_required,
        )
    };
    if terms_required && !accepted_terms {
        return Err(AppError::Validation(
            "review and accept this checkpoint's stated terms before importing it".into(),
        ));
    }
    state.grants.check_model_file(Path::new(source_path))?;
    let source = fs::canonicalize(source_path)
        .map_err(|_| AppError::Validation("the selected checkpoint is unavailable".into()))?;
    state.grants.check_model_file(&source)?;
    if !source.is_file() || !catalog::verified_file(&source, size_bytes, &sha256) {
        return Err(AppError::Validation(
            "the selected file does not match the catalog size and SHA-256 digest".into(),
        ));
    }
    let model_root = state.model_root();
    fs::create_dir_all(&model_root)?;
    let destination = model_root.join(filename);
    import_verified_catalog_file(&source, &destination, size_bytes, &sha256)?;
    state.refresh_catalog()
}

fn import_verified_catalog_file(
    source: &Path,
    destination: &Path,
    size_bytes: u64,
    sha256: &str,
) -> AppResult<()> {
    if destination.exists() {
        let existing = fs::canonicalize(destination)?;
        if existing == source || catalog::verified_file(destination, size_bytes, sha256) {
            return Ok(());
        }
        return Err(AppError::Validation(
            "a conflicting checkpoint already exists in LocalSR's model library; remove it manually before importing"
                .into(),
        ));
    }
    let parent = destination
        .parent()
        .ok_or_else(|| AppError::Validation("model destination is invalid".into()))?;
    let temporary = parent.join(format!(".model-import-{}.tmp", Uuid::new_v4()));
    let result = (|| -> AppResult<()> {
        fs::copy(source, &temporary)?;
        if !catalog::verified_file(&temporary, size_bytes, sha256) {
            return Err(AppError::Validation(
                "the imported copy failed its SHA-256 verification".into(),
            ));
        }
        match rename_no_replace(&temporary, destination) {
            Ok(()) => Ok(()),
            Err(error) if is_already_exists_io(&error) => {
                if catalog::verified_file(destination, size_bytes, sha256) {
                    Ok(())
                } else {
                    Err(AppError::Validation(
                        "a conflicting checkpoint already exists in LocalSR's model library; remove it manually before importing"
                            .into(),
                    ))
                }
            }
            Err(error) => Err(error.into()),
        }
    })();
    if temporary.exists() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

fn is_no_handler_error(error: &std::io::Error) -> bool {
    if error.kind() == std::io::ErrorKind::NotFound {
        return true;
    }
    #[cfg(target_os = "windows")]
    if matches!(error.raw_os_error(), Some(31 | 1155)) {
        return true;
    }
    let lower = error.to_string().to_ascii_lowercase();
    lower.contains("launcher \"")
        || lower.contains("no application")
        || lower.contains("no handler")
        || lower.contains("no default")
        || lower.contains("not supported")
        || lower.contains("no program")
        || lower.contains("no association")
        || lower.contains("gio")
        || lower.contains("xdg-open")
}

/// Map an opener failure to `{ code: 'no_handler', path_or_url }` when no file manager or browser
/// is configured, keeping other errors as plain messages (C21 / W-27).
pub(crate) fn open_target_error(
    error: &std::io::Error,
    path_or_url: &str,
    fallback_prefix: &str,
) -> AppError {
    if is_no_handler_error(error) {
        AppError::Coded(json!({
            "code": "no_handler",
            "path_or_url": path_or_url,
        }))
    } else {
        AppError::Config(format!("{fallback_prefix}: {error}"))
    }
}

fn open_detached_coded(
    target: impl AsRef<std::ffi::OsStr>,
    path_or_url: &str,
    fallback_prefix: &str,
) -> AppResult<()> {
    crate::host_open::that_detached(target)
        .map_err(|error| open_target_error(&error, path_or_url, fallback_prefix))
}

#[cfg(target_os = "macos")]
const FILE_TYPE_NOT_OPENED_DETAIL: &str =
    "This file type is not opened from LocalSR; use Show in Finder instead.";
#[cfg(not(target_os = "macos"))]
const FILE_TYPE_NOT_OPENED_DETAIL: &str =
    "This file type is not opened from LocalSR; use Show in folder instead.";

#[tauri::command]
pub fn open_result(state: State<'_, Arc<AppState>>, path: String) -> AppResult<()> {
    let authorized = authorized_result(&state, &path)?;
    if !is_openable_output(&authorized) && !crate::results::is_sequence_result(&authorized) {
        return Err(AppError::coded(
            "errors.host.fileTypeNotOpened",
            FILE_TYPE_NOT_OPENED_DETAIL,
        ));
    }
    let display = authorized.to_string_lossy().into_owned();
    open_detached_coded(&authorized, &display, "could not open the output")
}

#[tauri::command]
pub fn reveal_result(state: State<'_, Arc<AppState>>, path: String) -> AppResult<()> {
    reveal_result_path(&state, &path)
}

pub(crate) fn reveal_result_path(state: &AppState, path: &str) -> AppResult<()> {
    let authorized = authorized_result(state, path)?;
    let parent = authorized
        .parent()
        .ok_or_else(|| AppError::Validation("output directory is unavailable".into()))?;
    let display = parent.to_string_lossy().into_owned();
    open_detached_coded(parent, &display, "could not reveal the output")
}

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub struct SavedCopy {
    pub name: String,
}

fn authorize_result_for_copy(state: &AppState, requested: &str) -> AppResult<PathBuf> {
    let authorized = match authorized_result(state, requested) {
        Ok(path) => path,
        Err(AppError::Io(error)) if error.kind() == std::io::ErrorKind::NotFound => {
            return Err(AppError::Validation(
                "The result is no longer where it was saved.".into(),
            ));
        }
        Err(other) => return Err(other),
    };
    if crate::results::is_sequence_result(&authorized) {
        return Err(AppError::Validation(
            "image sequences cannot be saved as a single file".into(),
        ));
    }
    Ok(authorized)
}

fn ensure_result_extension(destination: PathBuf, source: &Path) -> PathBuf {
    let Some(ext) = source.extension().and_then(|value| value.to_str()) else {
        return destination;
    };
    if destination
        .extension()
        .and_then(|value| value.to_str())
        .is_some_and(|existing| existing.eq_ignore_ascii_case(ext))
    {
        return destination;
    }
    let mut os = destination.into_os_string();
    if !os.to_string_lossy().ends_with('.') {
        os.push(".");
    }
    os.push(ext);
    PathBuf::from(os)
}

fn is_disk_full_io(error: &std::io::Error) -> bool {
    if error.kind() == std::io::ErrorKind::StorageFull {
        return true;
    }
    #[cfg(unix)]
    if matches!(error.raw_os_error(), Some(libc::ENOSPC | libc::EDQUOT)) {
        return true;
    }
    #[cfg(windows)]
    if matches!(error.raw_os_error(), Some(39 | 112)) {
        return true;
    }
    false
}

/// The sentence for a copy that could not be written in `folder`: it names the folder and
/// why, as a run's output folder does (A2-13).
fn map_save_copy_io_error(error: std::io::Error, source: &Path, folder: &Path) -> AppError {
    if is_disk_full_io(&error) {
        return AppError::Validation("There is not enough room on that disk.".into());
    }
    if error.kind() == std::io::ErrorKind::NotFound
        && fs::symlink_metadata(source).is_err_and(|err| err.kind() == std::io::ErrorKind::NotFound)
    {
        return AppError::Validation("The result is no longer where it was saved.".into());
    }
    match error.kind() {
        std::io::ErrorKind::PermissionDenied => AppError::Validation(format!(
            "LocalSR cannot write in \"{}\": permission was denied. Choose another folder.",
            folder.display()
        )),
        std::io::ErrorKind::ReadOnlyFilesystem => AppError::Validation(format!(
            "LocalSR cannot write in \"{}\" because that disk is read-only. Choose another folder.",
            folder.display()
        )),
        std::io::ErrorKind::NotFound => AppError::Validation(format!(
            "The folder \"{}\" could not be found (it may have been moved, renamed or ejected).",
            folder.display()
        )),
        std::io::ErrorKind::IsADirectory => {
            AppError::Validation("That name is a folder. Choose another name.".into())
        }
        _ => AppError::Io(error),
    }
}

fn is_already_exists_io(error: &std::io::Error) -> bool {
    if error.kind() == std::io::ErrorKind::AlreadyExists {
        return true;
    }
    #[cfg(unix)]
    if error.raw_os_error() == Some(libc::EEXIST) {
        return true;
    }
    #[cfg(windows)]
    if matches!(error.raw_os_error(), Some(80 | 183)) {
        return true;
    }
    false
}

/// Atomically renames `from` to `to` only if `to` does not already exist.
pub(crate) fn rename_no_replace(from: &Path, to: &Path) -> std::io::Result<()> {
    #[cfg(target_os = "macos")]
    {
        use std::ffi::CString;
        use std::os::unix::ffi::OsStrExt;

        let c_from = CString::new(from.as_os_str().as_bytes()).map_err(|_| {
            std::io::Error::new(std::io::ErrorKind::InvalidInput, "path contains NUL")
        })?;
        let c_to = CString::new(to.as_os_str().as_bytes()).map_err(|_| {
            std::io::Error::new(std::io::ErrorKind::InvalidInput, "path contains NUL")
        })?;
        // SAFETY: `c_from` and `c_to` are valid NUL-terminated C strings live for the call.
        let rc = unsafe { libc::renamex_np(c_from.as_ptr(), c_to.as_ptr(), libc::RENAME_EXCL) };
        if rc == 0 {
            return Ok(());
        }
        let error = std::io::Error::last_os_error();
        if matches!(error.raw_os_error(), Some(libc::ENOTSUP | libc::ENOSYS)) {
            fs::hard_link(from, to)?;
            let _ = fs::remove_file(from);
            return Ok(());
        }
        Err(error)
    }
    #[cfg(target_os = "linux")]
    {
        use std::ffi::CString;
        use std::os::unix::ffi::OsStrExt;

        let c_from = CString::new(from.as_os_str().as_bytes()).map_err(|_| {
            std::io::Error::new(std::io::ErrorKind::InvalidInput, "path contains NUL")
        })?;
        let c_to = CString::new(to.as_os_str().as_bytes()).map_err(|_| {
            std::io::Error::new(std::io::ErrorKind::InvalidInput, "path contains NUL")
        })?;
        // SAFETY: `c_from` and `c_to` are valid NUL-terminated C strings live for the syscall.
        let rc = unsafe {
            libc::syscall(
                libc::SYS_renameat2,
                libc::AT_FDCWD,
                c_from.as_ptr(),
                libc::AT_FDCWD,
                c_to.as_ptr(),
                libc::RENAME_NOREPLACE as libc::c_uint,
            )
        };
        if rc == 0 {
            return Ok(());
        }
        let error = std::io::Error::last_os_error();
        if matches!(
            error.raw_os_error(),
            Some(libc::ENOSYS | libc::EINVAL | libc::ENOTSUP)
        ) {
            fs::hard_link(from, to)?;
            let _ = fs::remove_file(from);
            return Ok(());
        }
        Err(error)
    }
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::ffi::OsStrExt;

        #[link(name = "kernel32")]
        unsafe extern "system" {
            fn MoveFileExW(from: *const u16, to: *const u16, flags: u32) -> i32;
        }

        let wide = |path: &Path| {
            path.as_os_str()
                .encode_wide()
                .chain(Some(0))
                .collect::<Vec<_>>()
        };
        let from_w = wide(from);
        let to_w = wide(to);
        // Calling MoveFileExW without MOVEFILE_REPLACE_EXISTING atomically refuses an
        // existing destination on the same volume.
        if unsafe { MoveFileExW(from_w.as_ptr(), to_w.as_ptr(), 0) } != 0 {
            Ok(())
        } else {
            Err(std::io::Error::last_os_error())
        }
    }
    #[cfg(not(any(target_os = "macos", target_os = "linux", target_os = "windows")))]
    {
        fs::hard_link(from, to)?;
        let _ = fs::remove_file(from);
        Ok(())
    }
}

#[cfg(test)]
type SaveCopyPublishHook = Box<dyn FnOnce(&Path)>;

#[cfg(test)]
std::thread_local! {
    /// Runs once between copying to the temporary file and publishing the destination in
    /// `save_result_copy`, so tests can deterministically simulate another app creating the
    /// destination path during the copy.
    static BEFORE_SAVE_COPY_PUBLISH: std::cell::Cell<Option<SaveCopyPublishHook>> =
        const { std::cell::Cell::new(None) };
}

pub(crate) fn save_result_copy(
    state: &AppState,
    source: &Path,
    destination: PathBuf,
) -> AppResult<SavedCopy> {
    if fs::symlink_metadata(source).is_err_and(|err| err.kind() == std::io::ErrorKind::NotFound) {
        return Err(AppError::Validation(
            "The result is no longer where it was saved.".into(),
        ));
    }
    let typed = destination;
    let destination = ensure_result_extension(typed.clone(), source);
    if destination == source
        || fs::canonicalize(&destination).is_ok_and(|canonical| canonical == source)
    {
        return Err(AppError::Validation(
            "That is the result itself. Choose another name or folder.".into(),
        ));
    }
    // The system panel asked before replacing only the name typed there. With the file ending
    // added, a file under the longer name was never asked about, so it is not replaced.
    let no_replace = destination != typed;
    if no_replace && fs::symlink_metadata(&destination).is_ok() {
        let shown = destination
            .file_name()
            .map(|value| value.to_string_lossy().into_owned())
            .unwrap_or_default();
        return Err(AppError::Validation(format!(
            "{shown} is already there. Choose another name."
        )));
    }
    let parent = destination
        .parent()
        .filter(|dir| !dir.as_os_str().is_empty())
        .ok_or_else(|| {
            AppError::Validation("LocalSR cannot write there. Choose another folder.".into())
        })?;
    let name = destination
        .file_name()
        .and_then(|value| value.to_str())
        .filter(|value| !value.is_empty())
        .ok_or_else(|| {
            AppError::Validation("LocalSR cannot write there. Choose another folder.".into())
        })?
        .to_owned();
    let temporary = parent.join(format!(".localsr-copy-{}.tmp", Uuid::new_v4()));
    let result = reflink_copy::reflink_or_copy(source, &temporary)
        .and_then(|_| {
            #[cfg(test)]
            if let Some(hook) = BEFORE_SAVE_COPY_PUBLISH.with(|cell| cell.take()) {
                hook(&destination);
            }
            if no_replace {
                rename_no_replace(&temporary, &destination)
            } else {
                fs::rename(&temporary, &destination)
            }
        })
        .map_err(|error| {
            if no_replace && is_already_exists_io(&error) {
                AppError::Validation(format!("{name} is already there. Choose another name."))
            } else {
                map_save_copy_io_error(error, source, parent)
            }
        });
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result?;
    *lock(&state.last_saved_copy)? = Some(destination);
    Ok(SavedCopy { name })
}

/// The folder the Save as panel starts in where the system keeps none (Linux): the folder of
/// the last copy while it is there, otherwise the result's own folder.
fn save_as_start_folder(last_copy: Option<&Path>, result: &Path) -> Option<PathBuf> {
    last_copy
        .and_then(Path::parent)
        .filter(|folder| folder.is_dir())
        .or_else(|| result.parent())
        .map(Path::to_path_buf)
}

#[tauri::command]
pub async fn save_result_as(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    path: String,
) -> AppResult<Option<SavedCopy>> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let state_arc = state.inner().clone();
    let source =
        tauri::async_runtime::spawn_blocking(move || authorize_result_for_copy(&state_arc, &path))
            .await
            .map_err(|error| AppError::Config(format!("could not check the result: {error}")))??;

    let strings = state.native_strings_snapshot();
    let mut dialog = app
        .dialog()
        .file()
        .set_title(strings.get("native.dialog.saveCopyTitle", "Save a copy"));
    if let Some(file_name) = source.file_name().and_then(|value| value.to_str()) {
        dialog = dialog.set_file_name(file_name);
    }
    // The macOS and Windows panels open in the folder used last. GTK's keeps no such folder
    // and opens in the working folder, which for the AppImage is its read-only mount.
    if cfg!(target_os = "linux") {
        let last = lock(&state.last_saved_copy)?.clone();
        if let Some(folder) = save_as_start_folder(last.as_deref(), &source) {
            dialog = dialog.set_directory(folder);
        }
    }
    if let Some(ext) = source.extension().and_then(|value| value.to_str()) {
        dialog = dialog.add_filter(ext.to_ascii_uppercase(), &[ext]);
    }
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_save_file())
        .await
        .map_err(|error| AppError::Config(format!("the save dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let destination = picked
        .into_path()
        .map_err(|error| AppError::Validation(format!("that is not a file path: {error}")))?;
    let state_arc = state.inner().clone();
    let saved = tauri::async_runtime::spawn_blocking(move || {
        save_result_copy(&state_arc, &source, destination)
    })
    .await
    .map_err(|error| AppError::Config(format!("could not save the copy: {error}")))??;
    Ok(Some(saved))
}

pub(crate) fn reveal_saved_copy_target(state: &AppState) -> AppResult<PathBuf> {
    let saved = lock(&state.last_saved_copy)?
        .clone()
        .ok_or_else(|| AppError::Validation("no saved copy is available to show".into()))?;
    let meta = fs::symlink_metadata(&saved).map_err(|error| {
        if error.kind() == std::io::ErrorKind::NotFound {
            AppError::Validation("The saved copy is no longer where it was saved.".into())
        } else {
            AppError::Io(error)
        }
    })?;
    if meta.file_type().is_symlink() || !meta.file_type().is_file() {
        return Err(AppError::Validation(
            "The saved copy is no longer where it was saved.".into(),
        ));
    }
    saved
        .parent()
        .map(Path::to_path_buf)
        .ok_or_else(|| AppError::Validation("saved copy folder is unavailable".into()))
}

#[tauri::command]
pub fn reveal_saved_copy(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    let parent = reveal_saved_copy_target(&state)?;
    let display = parent.to_string_lossy().into_owned();
    open_detached_coded(&parent, &display, "could not show the saved copy")
}

#[tauri::command]
pub fn open_output_directory(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    let requested = lock(&state.settings)?.output_directory.clone();
    let directory = prepare_output_directory(&state, &requested)?;
    let display = directory.to_string_lossy().into_owned();
    open_detached_coded(&directory, &display, "could not open the output folder")
}

#[tauri::command]
pub fn integration_status() -> AppResult<integrations::IntegrationStatus> {
    integrations::status()
}

#[tauri::command]
pub fn install_integrations() -> AppResult<integrations::IntegrationStatus> {
    integrations::install()
}

#[tauri::command]
pub fn uninstall_integrations() -> AppResult<integrations::IntegrationStatus> {
    integrations::uninstall()
}

/// Suggest FFmpeg executables the user installed. LocalSR never runs one
/// until the user selects it, and never downloads or bundles an FFmpeg program with H.264/HEVC.
#[tauri::command]
pub fn detect_external_ffmpeg(state: State<'_, Arc<AppState>>) -> Vec<String> {
    let found = crate::programs::find_ffmpeg();
    for path in &found {
        state.programs.grant(path);
    }
    found
}

/// Run the FFmpeg the host found or the user picked, on the user's click ("Use system
/// FFmpeg"), and say what it can do: version, and whether it writes H.264, HEVC and ProRes.
/// Only a granted program is run, and only through the engine's codec helper.
#[tauri::command]
pub async fn check_external_ffmpeg(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    path: String,
) -> AppResult<Value> {
    if path.trim().is_empty() || path.len() > 4096 || path.contains('\0') {
        return Err(AppError::Validation("No FFmpeg program was given.".into()));
    }
    state.programs.check(&path)?;
    let mut command = worker::codec_helper_command(&state, &app)?;
    command
        .arg("--check-ffmpeg")
        .arg(&path)
        .stdin(std::process::Stdio::null());
    let output = tauri::async_runtime::spawn_blocking(move || command.output())
        .await
        .map_err(|error| AppError::Worker(error.to_string()))??;
    parse_ffmpeg_check(&output.stdout)
}

/// The codec helper's one-line JSON answer to `--check-ffmpeg`.
fn parse_ffmpeg_check(stdout: &[u8]) -> AppResult<Value> {
    let text = String::from_utf8_lossy(stdout);
    text.lines()
        .rev()
        .map(str::trim)
        .find(|line| line.starts_with('{'))
        .and_then(|line| serde_json::from_str::<Value>(line).ok())
        .filter(|answer| answer.get("ok").is_some_and(Value::is_boolean))
        .ok_or_else(|| AppError::Worker("The FFmpeg check gave no answer.".into()))
}

/// Let the user pick the FFmpeg program in the host's own file dialog. The host
/// remembers the choice: only programs it found or was shown this way are run.
#[tauri::command]
pub async fn choose_external_ffmpeg(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    current: String,
) -> AppResult<Option<String>> {
    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let title = strings.get(
        "native.dialog.chooseFfmpegTitle",
        "Select the FFmpeg program installed on this computer",
    );
    let picked = pick_program(app, title, &current).await?;
    if let Some(path) = &picked {
        state.programs.grant(path);
    }
    Ok(picked)
}

/// Let the user pick the native editing runtime (sd-cli) in the host's own file
/// dialog. Start Edit runs only the runtime the host found or one picked here.
#[tauri::command]
pub async fn choose_edit_runtime(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<Option<String>> {
    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let title = strings.get(
        "native.dialog.chooseEditRuntimeTitle",
        "Choose the sd-cli image editing runtime",
    );
    let picked = pick_program(app, title, "").await?;
    if let Some(path) = &picked {
        state.edit_programs.grant(path);
    }
    Ok(picked)
}

const MEDIA_DIALOG_EXTENSIONS: &[&str] = &[
    "png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff", "gif", "avif", "jp2", "j2k", "heic",
    "heif", "hif", "jxl", "dng", "cr2", "cr3", "nef", "nrw", "arw", "srf", "sr2", "raf", "orf",
    "rw2", "pef", "srw", "3fr", "iiq", "erf", "rwl", "mrw", "mef", "mos", "dcr", "kdc", "mp4",
    "mov", "m4v", "avi", "mkv", "webm", "mpg", "mpeg", "mpe", "vob", "ts", "mts", "m2ts", "wmv",
    "asf", "flv", "f4v", "3gp", "3g2", "ogv", "divx",
];

#[tauri::command]
pub async fn choose_media_files(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<Vec<String>> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(Vec::new());
    };
    let mut extensions = MEDIA_DIALOG_EXTENSIONS.to_vec();
    if engine_features(&state)?
        .iter()
        .any(|feature| feature == "image_fits")
    {
        extensions.extend_from_slice(FITS_EXTENSIONS);
    }
    let strings = state.native_strings_snapshot();
    let dialog = app
        .dialog()
        .file()
        .set_title(strings.get("native.dialog.addMediaTitle", "Add media"))
        .add_filter(
            strings.get("native.dialog.addMediaFilter", "Images and video"),
            &extensions,
        );
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_files())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(Vec::new());
    };
    let mut paths = Vec::with_capacity(picked.len());
    for entry in picked {
        paths.push(
            entry.into_path().map_err(|error| {
                AppError::Validation(format!("that is not a file path: {error}"))
            })?,
        );
    }
    state.grants.grant_media_files(&paths);
    Ok(paths
        .into_iter()
        .map(|path| path.to_string_lossy().into_owned())
        .collect())
}

#[tauri::command]
pub async fn choose_media_folder(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<Option<String>> {
    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let title = strings.get("native.dialog.addMediaFolderTitle", "Add media folder");
    let picked = pick_folder(app, title, "").await?;
    if let Some(folder) = &picked {
        state.grants.grant_media_folder(folder);
        state
            .grants
            .grant_results_folder(folder, &folder.join("LocalSR Results"));
    }
    Ok(picked.map(|path| path.to_string_lossy().into_owned()))
}

/// Open a sequence as a single video without changing normal photo or folder import.
#[tauri::command]
pub async fn import_image_sequence(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    first_frame: bool,
) -> AppResult<()> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(());
    };
    let strings = state.native_strings_snapshot();
    let picked = if first_frame {
        let dialog = app
            .dialog()
            .file()
            .set_title(strings.get(
                "native.dialog.sequenceFirstFrameTitle",
                "Choose the first frame of a sequence",
            ))
            .add_filter(
                strings.get("native.dialog.pngOrTiffFilter", "PNG or TIFF"),
                &["png", "tif", "tiff"],
            );
        tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_file())
            .await
            .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?
            .map(|entry| {
                entry
                    .into_path()
                    .map_err(|error| AppError::Validation(error.to_string()))
            })
            .transpose()?
    } else {
        let title = strings.get(
            "native.dialog.sequenceFolderTitle",
            "Choose an image sequence folder",
        );
        pick_folder(app.clone(), title, "").await?
    };
    if let Some(path) = picked {
        let _scheduler = lock(&state.scheduler)?;
        let encoded = insert_image_sequence(&state, &path)?;
        let _ = worker::send(&state, &worker::media_probe_request(&state, &encoded));
        emit_state_changed(&app);
    }
    Ok(())
}

fn insert_image_sequence(state: &AppState, path: &Path) -> AppResult<String> {
    insert_image_sequence_inner(state, path, true).map(|(_, encoded)| encoded)
}

fn insert_image_sequence_for_folder(state: &AppState, path: &Path) -> AppResult<(String, String)> {
    insert_image_sequence_inner(state, path, false)
}

fn insert_image_sequence_inner(
    state: &AppState,
    path: &Path,
    require_idle: bool,
) -> AppResult<(String, String)> {
    crate::updates::ensure_not_installing(state)?;
    let source = path.canonicalize()?;
    let is_folder = source.is_dir();
    if !is_folder
        && (!source.is_file()
            || !source
                .extension()
                .and_then(|ext| ext.to_str())
                .is_some_and(|ext| {
                    matches!(ext.to_ascii_lowercase().as_str(), "png" | "tif" | "tiff")
                }))
    {
        return Err(AppError::Validation(
            "Choose a sequence folder or its first PNG or TIFF frame.".into(),
        ));
    }
    let encoded = source
        .to_str()
        .ok_or_else(|| AppError::Validation("This path cannot be represented as text.".into()))?;
    let name = source
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("Image sequence");
    let database = lock(&state.database)?;
    if require_idle && database.has_inflight_jobs()? {
        return Err(AppError::Validation(
            "Wait for the current queue to finish or cancel it before changing media.".into(),
        ));
    }
    let id = Uuid::new_v4().to_string();
    let folder = crate::grants::beside_parent(&source, !is_folder).and_then(Path::to_str);
    database.insert_image_sequence(&id, encoded, name, None, folder)?;
    // The dedicated import authorizes reading this sequence. It does not grant
    // the window access to arbitrary siblings of a selected first frame.
    state.grants.grant_media_file(&source);
    Ok((id, encoded.to_owned()))
}

#[tauri::command]
pub fn set_image_sequence_fps(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    media_id: String,
    fps: Option<f64>,
) -> AppResult<()> {
    let _scheduler = lock(&state.scheduler)?;
    let path = set_image_sequence_fps_checked(&state, &media_id, fps)?;
    let _ = worker::send(&state, &worker::media_probe_request(&state, &path));
    emit_state_changed(&app);
    Ok(())
}

fn set_image_sequence_fps_checked(
    state: &AppState,
    media_id: &str,
    fps: Option<f64>,
) -> AppResult<String> {
    crate::updates::ensure_not_installing(state)?;
    if fps.is_some_and(|fps| !fps.is_finite() || fps <= 0.0 || fps > 1000.0) {
        return Err(AppError::Validation(
            "Image sequence frame rate must be greater than 0 and at most 1000.".into(),
        ));
    }
    let database = lock(&state.database)?;
    if database.has_inflight_jobs()? {
        return Err(AppError::Validation(
            "Wait for the current queue to finish or cancel it before changing media.".into(),
        ));
    }
    let media = database
        .get_media(media_id)?
        .ok_or_else(|| AppError::Validation("That media item is unavailable.".into()))?;
    state.grants.check_media_input(Path::new(&media.path))?;
    let previous = database.set_image_sequence_fps(media_id, fps)?;
    drop(database);
    if previous.sequence_fps != fps {
        crate::sequence_proxy::cancel_sequence_proxy_checked(state, media_id)?;
    }
    Ok(previous.path)
}

#[tauri::command]
pub async fn choose_output_directory(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    current: String,
    for_start: Option<bool>,
) -> AppResult<Option<String>> {
    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let title = if for_start == Some(true) {
        strings.get(
            "native.dialog.chooseSaveFolderTitle",
            "Choose where to save",
        )
    } else {
        strings.get(
            "native.dialog.chooseOutputFolderTitle",
            "Choose output folder",
        )
    };
    let picked = pick_folder(app, title, &current).await?;
    if let Some(folder) = &picked {
        let engine_roots = crate::settings::state_engine_roots(&state);
        crate::settings::reject_engine_folder(folder, "output folder", &engine_roots)?;
    }
    Ok(accept_output_pick(&state, picked))
}

/// The free bytes a job may use in a just-picked output folder, when they are under 1 GB:
/// the window then says that larger results will not fit there (A2-12). None when there is
/// room, or when the folder's volume cannot be read (the start check says that).
#[tauri::command]
pub fn output_folder_room(path: String) -> Option<u64> {
    output_folder_room_on(&crate::disk_room::volume_of(Path::new(&path)).ok()?)
}

pub(crate) fn output_folder_room_on(volume: &crate::disk_room::Volume) -> Option<u64> {
    let room = volume
        .free
        .saturating_sub(crate::disk_room::reserve_for_need(volume, 0));
    (room < 1_000_000_000).then_some(room)
}

fn accept_output_pick(state: &AppState, picked: Option<PathBuf>) -> Option<String> {
    picked.map(|folder| {
        state.grants.grant_output_folder(&folder);
        folder.to_string_lossy().into_owned()
    })
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct OutputNamePreview {
    pub name: String,
}

#[tauri::command]
pub fn preview_output_name(
    state: State<'_, Arc<AppState>>,
    pattern: String,
    media_id: Option<String>,
) -> AppResult<OutputNamePreview> {
    preview_output_name_checked(&state, &pattern, media_id.as_deref())
}

pub(crate) fn preview_output_name_checked(
    state: &AppState,
    pattern: &str,
    media_id: Option<&str>,
) -> AppResult<OutputNamePreview> {
    let date = crate::name_pattern::local_date_yyyy_mm_dd();
    preview_output_name_with_date(state, pattern, media_id, &date, platform_path_limit())
}

pub(crate) fn preview_output_name_with_date(
    state: &AppState,
    pattern: &str,
    media_id: Option<&str>,
    date: &str,
    path_limit: Option<usize>,
) -> AppResult<OutputNamePreview> {
    let settings = lock(&state.settings)?.clone();
    let media = match media_id.filter(|id| !id.is_empty()) {
        Some(id) => lock(&state.database)?.get_media(id)?,
        None => None,
    };
    let effective_task = if settings.task.is_empty() {
        "upscale"
    } else {
        settings.task.as_str()
    };
    let stem = match media.as_ref() {
        Some(item) => Path::new(&item.path)
            .file_stem()
            .and_then(|value| value.to_str())
            .filter(|value| !value.is_empty())
            .unwrap_or("output"),
        None if effective_task == "video" => "Video",
        None => "Photo",
    };
    let room = crate::name_pattern::preview_room(&settings.output_directory, path_limit);

    if effective_task == "edit" {
        if pattern.is_empty() {
            let stem = strip_repeated_edit_suffix(stem);
            let ending = "_localsr_edit_\u{2026}.png";
            let fitted = fit_stem(stem, MAX_FILE_NAME_BYTES.saturating_sub(ending.len()));
            let fitted = match room {
                Some(room) => {
                    fit_stem_units(fitted, room.saturating_sub(ending.encode_utf16().count()))
                }
                None => fitted,
            };
            return Ok(OutputNamePreview {
                name: format!("{fitted}{ending}"),
            });
        }
        let model = model_slug(&settings.edit_model_id);
        let seed = settings.edit_seed.to_string();
        let values = crate::name_pattern::PatternValues {
            task: "edit",
            scale: "",
            model: &model,
            date,
            seed: &seed,
        };
        let name = crate::name_pattern::preview_render(pattern, stem, &values, ".png", room)
            .map_err(AppError::Validation)?;
        return Ok(OutputNamePreview { name });
    }

    let mut batch_input = preview_batch_input(state, &settings, media.as_ref(), effective_task)?;
    let (_, extension) = output_ending(&batch_input);
    if pattern.is_empty() {
        let (suffix, extension) = output_ending(&batch_input);
        let stem = strip_repeated_suffix(stem, &suffix);
        let ending = format!("{suffix}.{extension}");
        let fitted = fit_stem(stem, MAX_FILE_NAME_BYTES.saturating_sub(ending.len()));
        let fitted = match room {
            Some(room) => {
                fit_stem_units(fitted, room.saturating_sub(ending.encode_utf16().count()))
            }
            None => fitted,
        };
        return Ok(OutputNamePreview {
            name: format!("{fitted}{ending}"),
        });
    }
    let tag_and_extension = format!(".{extension}");
    // `batch_pattern_values` borrows from `batch_input`, so compute before borrowing `extension`.
    batch_input.output_format = extension.to_owned();
    let owned_values = batch_pattern_owned_values(&batch_input, date);
    let values = owned_values.as_ref();
    let name =
        crate::name_pattern::preview_render(pattern, stem, &values, &tag_and_extension, room)
            .map_err(AppError::Validation)?;
    Ok(OutputNamePreview { name })
}

pub(crate) fn preview_batch_input(
    state: &AppState,
    settings: &UiSettings,
    media: Option<&crate::types::MediaItem>,
    effective_task: &str,
) -> AppResult<StartBatchInput> {
    let restoring = effective_task == "denoise"
        || (effective_task == "video" && settings.video_task == "denoise");
    let using_temporal_video = effective_task == "video"
        && !restoring
        && settings.selected_video_model_id != "frame_by_frame";
    let fix_stages = if using_temporal_video {
        Vec::new()
    } else {
        settings.fix_stages.clone()
    };
    let no_restore_model =
        restoring && fix_stages.is_empty() && settings.selected_model_id != "__custom__";
    let mut step_stages = if using_temporal_video {
        Vec::new()
    } else {
        settings.step_stages.clone()
    };
    if let Some(item) = media {
        if item.kind != "video" {
            let steps = crate::steps::registry();
            let mut kept = Vec::with_capacity(step_stages.len());
            for selection in step_stages {
                if selection.step == "raw_denoise" && !is_raw_photo(&item.path) {
                    continue;
                }
                if steps
                    .step(&selection.step)
                    .is_some_and(|step| step.requires_mask)
                    && step_mask_path(state, &item.id, &selection.step, false)?.is_none()
                {
                    continue;
                }
                kept.push(selection);
            }
            step_stages = kept;
        }
    }
    let slow_motion = effective_task == "video"
        && !using_temporal_video
        && settings.video_slow_motion
        && matches!(settings.video_interpolation.as_str(), "x2" | "x4");
    let speed_mode = {
        let capabilities = lock(&state.capabilities)?;
        let allows_mps = crate::types::BuildInfo::current().allows_mps();
        let listed = |id: &str| {
            (id != "mps" || allows_mps) && capabilities.devices.iter().any(|d| d.id == id)
        };
        let effective_device = if settings.automatic_device {
            capabilities
                .device_choice
                .as_ref()
                .map(|choice| choice.device_id.as_str())
                .filter(|id| listed(id))
        } else {
            None
        }
        .unwrap_or_else(|| {
            if capabilities.devices.is_empty() || listed(&settings.device_id) {
                settings.device_id.as_str()
            } else if listed("cpu") {
                "cpu"
            } else {
                capabilities.devices[0].id.as_str()
            }
        });
        crate::speed_modes::job_mode_for_device(
            settings.speed_mode.as_deref(),
            effective_device,
            &capabilities,
        )
    };
    let mut input = StartBatchInput {
        append: false,
        name_by_model: false,
        ui: None,
        media_ids: Vec::new(),
        launch_ids: Vec::new(),
        batch_mode: settings.batch_mode,
        task: effective_task.to_owned(),
        video_task: settings.video_task.clone(),
        model_id: if no_restore_model {
            String::new()
        } else {
            settings.selected_model_id.clone()
        },
        video_model_id: settings.selected_video_model_id.clone(),
        fix_stages,
        step_stages,
        primary_params: settings.primary_params.clone(),
        custom_model_path: settings.custom_model_path.clone(),
        output_directory: settings.output_directory.clone(),
        ask_output_directory: None,
        output_format: settings.output_format.clone(),
        output_bit_depth: settings.output_bit_depth,
        photo_bit_depth: Some(settings.photo_bit_depth.clone()),
        fits_stretch: settings.fits_stretch.clone(),
        output_scale: settings.output_scale,
        target_size: if effective_task == "upscale" {
            settings.target_size.clone()
        } else {
            None
        },
        preserve_metadata: settings.preserve_metadata,
        jpeg_quality: settings.jpeg_quality,
        device: settings.device_id.clone(),
        automatic_device: settings.automatic_device,
        tile_size: settings.tile_size,
        halo: settings.halo,
        precision: settings.precision.clone(),
        safe_memory: settings.safe_memory,
        deflicker: settings.deflicker,
        deflicker_window: settings.deflicker_window,
        video_container: settings.video_container.clone(),
        video_codec: settings.video_codec.clone(),
        video_bit_depth: settings.video_bit_depth,
        video_av1_film_grain: settings.video_av1_film_grain,
        external_ffmpeg_path: settings.external_ffmpeg_path.clone(),
        video_hdr_mode: settings.video_hdr_mode.clone(),
        video_target_resolution: settings.video_target_resolution,
        video_low_memory: settings.video_low_memory,
        video_crf: settings.video_crf,
        neural_engine: settings.neural_engine,
        speed_mode,
        enable_live_preview: settings.enable_live_preview,
        allow_unsafe_pickle_model: settings.allow_unsafe_pickle_model,
        video_interpolation: settings.video_interpolation.clone(),
        video_interpolation_order: settings.video_interpolation_order.clone(),
        video_slow_motion: slow_motion,
        video_clean_audio: settings.video_clean_audio,
        video_audio_model: settings.video_audio_model.clone(),
        video_range: None,
    };
    keep_alpha_output_format(&mut input);
    if let Some(item) = media {
        if item.kind != "video" && input.output_format == "dng" && !is_raw_photo(&item.path) {
            input.output_format = crate::job_plan::NOT_RAW_FORMAT.into();
        }
        if item.kind != "video" && input.output_format == "fits" && !is_fits_photo(&item.path) {
            input.output_format = crate::job_plan::NOT_FITS_FORMAT.into();
        }
    }
    Ok(input)
}

#[tauri::command]
pub async fn choose_model_directory(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    current: String,
) -> AppResult<Option<String>> {
    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let hint = if current.trim().is_empty() {
        state.model_root().to_string_lossy().into_owned()
    } else {
        current
    };
    let strings = state.native_strings_snapshot();
    let title = strings.get(
        "native.dialog.chooseModelFolderTitle",
        "Choose model folder",
    );
    let picked = pick_folder(app, title, &hint).await?;
    if let Some(folder) = &picked {
        let engine_roots = crate::settings::state_engine_roots(&state);
        crate::settings::reject_engine_folder(folder, "model folder", &engine_roots)?;
        state.grants.grant_model_folder(folder);
    }
    Ok(picked.map(|path| path.to_string_lossy().into_owned()))
}

#[tauri::command]
pub async fn set_model_directory(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    path: String,
) -> AppResult<()> {
    crate::model_storage::change_model_directory(&state, Some(&app), Some(&path)).await
}

#[tauri::command]
pub async fn reset_model_directory(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<()> {
    crate::model_storage::change_model_directory(&state, Some(&app), None).await
}

#[tauri::command]
pub async fn choose_custom_model(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<Option<String>> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let dialog = app
        .dialog()
        .file()
        .set_title(strings.get(
            "native.dialog.chooseCheckpointTitle",
            "Choose model checkpoint",
        ))
        .add_filter(
            strings.get("native.dialog.checkpointsFilter", "Model checkpoints"),
            &["safetensors", "pth", "pt", "ckpt"],
        );
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_file())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let path = picked
        .into_path()
        .map_err(|error| AppError::Validation(format!("that is not a file path: {error}")))?;
    let state = Arc::clone(&state);
    let accepted =
        tauri::async_runtime::spawn_blocking(move || accept_custom_model_checked(&state, &path))
            .await
            .map_err(|error| AppError::Config(format!("Could not check checkpoint: {error}")))??;
    Ok(Some(accepted))
}

pub(crate) fn accept_custom_model_checked(state: &AppState, path: &Path) -> AppResult<String> {
    validate_custom_checkpoint_file(path)?;
    state.grants.grant_model_file(path);
    Ok(path.to_string_lossy().into_owned())
}

const LEGACY_PYTORCH_PREFIXES: &[&[u8]] = &[
    b"L119547037146038801333356L\n.I1001\n.",
    b"L119547037146038801333356L\n.L1001L\n.",
    b"I119547037146038801333356\n.I1001\n.",
    b"L119547037146038801333356L\n.M\xe9\x03.",
    b"\x80\x02\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x02M\xe9\x03.",
    b"\x80\x02\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.M\xe9\x03.",
    b"\x80\x03\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x03M\xe9\x03.",
    b"\x80\x03\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.M\xe9\x03.",
    b"\x80\x04\x95\r\x00\x00\x00\x00\x00\x00\x00\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x04\x95\x04\x00\x00\x00\x00\x00\x00\x00M\xe9\x03.",
    b"\x80\x04\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x04M\xe9\x03.",
    b"\x80\x05\x95\r\x00\x00\x00\x00\x00\x00\x00\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x05\x95\x04\x00\x00\x00\x00\x00\x00\x00M\xe9\x03.",
    b"\x80\x05\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x05M\xe9\x03.",
];

/// A refused checkpoint, coded so the window says it in the user's language (GUI round 2, D2-12).
fn unreadable_checkpoint_error(path: &Path) -> AppError {
    let name = file_display_name(path);
    AppError::coded_with(
        "errors.host.unreadableCheckpoint",
        serde_json::json!({ "name": name }),
        format!("{name} is not a model file LocalSR can read."),
    )
}

fn safetensors_dtype_bits(dtype: &str) -> Option<u64> {
    match dtype {
        "F4" => Some(4),
        "BOOL" | "U8" | "I8" | "F8_E4M3" | "F8_E4M3FNUZ" | "F8_E5M2" | "F8_E5M2FNUZ"
        | "F8_E8M0" => Some(8),
        "I16" | "U16" | "F16" | "BF16" => Some(16),
        "I32" | "U32" | "F32" => Some(32),
        "I64" | "U64" | "F64" | "C64" => Some(64),
        _ => None,
    }
}

fn is_readable_safetensors(file: &mut fs::File, file_len: u64) -> bool {
    use std::io::Read;

    const MAX_SAFETENSORS_HEADER: u64 = 100_000_000;
    if file_len < 8 {
        return false;
    }
    let mut len_buf = [0_u8; 8];
    if file.read_exact(&mut len_buf).is_err() {
        return false;
    }
    let header_len = u64::from_le_bytes(len_buf);
    if header_len == 0 || header_len > MAX_SAFETENSORS_HEADER {
        return false;
    }
    let Some(data_start) = 8_u64.checked_add(header_len) else {
        return false;
    };
    if data_start > file_len {
        return false;
    }
    let mut header_bytes = vec![0_u8; header_len as usize];
    if file.read_exact(&mut header_bytes).is_err() {
        return false;
    }
    let Ok(map) = serde_json::from_slice::<serde_json::Map<String, Value>>(&header_bytes) else {
        return false;
    };
    let data_len = file_len - data_start;
    let mut intervals = Vec::new();
    let mut tensor_count = 0_usize;
    for (key, value) in &map {
        if key == "__metadata__" {
            let Some(meta) = value.as_object() else {
                return false;
            };
            if !meta.values().all(Value::is_string) {
                return false;
            }
            continue;
        }
        tensor_count += 1;
        let Some(obj) = value.as_object() else {
            return false;
        };
        let Some(dtype) = obj.get("dtype").and_then(Value::as_str) else {
            return false;
        };
        let Some(bits) = safetensors_dtype_bits(dtype) else {
            return false;
        };
        let Some(shape) = obj.get("shape").and_then(Value::as_array) else {
            return false;
        };
        let mut numel = 1_u64;
        for dim in shape {
            let Some(d) = dim.as_u64() else {
                return false;
            };
            let Some(next) = numel.checked_mul(d) else {
                return false;
            };
            numel = next;
        }
        let Some(total_bits) = numel.checked_mul(bits) else {
            return false;
        };
        if total_bits % 8 != 0 {
            return false;
        }
        let expected_bytes = total_bits / 8;
        let Some(offsets) = obj.get("data_offsets").and_then(Value::as_array) else {
            return false;
        };
        if offsets.len() != 2 {
            return false;
        }
        let (Some(start), Some(end)) = (offsets[0].as_u64(), offsets[1].as_u64()) else {
            return false;
        };
        if start > end || end > data_len || end - start != expected_bytes {
            return false;
        }
        if start < end {
            intervals.push((start, end));
        }
    }
    if tensor_count == 0 {
        return false;
    }
    intervals.sort_unstable_by_key(|&(start, _)| start);
    let mut cursor = 0_u64;
    for (start, end) in intervals {
        if start != cursor {
            return false;
        }
        cursor = end;
    }
    cursor == data_len
}

fn is_valid_pickle_start(b0: u8, b1: u8) -> bool {
    (b0 == 0x80 && (1..=5).contains(&b1)) || matches!(b0, b'(' | b'}' | b']' | b'c' | b'L' | b'I')
}

fn parse_zip64_extra(
    mut extra: &[u8],
    need_uncomp: bool,
    need_comp: bool,
    need_offset: bool,
) -> Option<(Option<u64>, Option<u64>, Option<u64>)> {
    while extra.len() >= 4 {
        let tag = u16::from_le_bytes([extra[0], extra[1]]);
        let len = u16::from_le_bytes([extra[2], extra[3]]) as usize;
        extra = &extra[4..];
        if extra.len() < len {
            return None;
        }
        let mut payload = &extra[..len];
        extra = &extra[len..];
        if tag == 0x0001 {
            let take = |buf: &mut &[u8]| -> Option<u64> {
                if buf.len() < 8 {
                    return None;
                }
                let val = u64::from_le_bytes(buf[..8].try_into().ok()?);
                *buf = &buf[8..];
                Some(val)
            };
            let uncomp = if need_uncomp {
                Some(take(&mut payload)?)
            } else {
                None
            };
            let comp = if need_comp {
                Some(take(&mut payload)?)
            } else {
                None
            };
            let offset = if need_offset {
                Some(take(&mut payload)?)
            } else {
                None
            };
            return Some((uncomp, comp, offset));
        }
    }
    None
}

fn is_pytorch_zip_checkpoint(file: &mut fs::File, file_len: u64) -> bool {
    use std::io::{Read, Seek, SeekFrom};

    if file_len < 22 {
        return false;
    }
    let tail_len = file_len.min(65_557) as usize;
    let tail_start = file_len - tail_len as u64;
    if file.seek(SeekFrom::Start(tail_start)).is_err() {
        return false;
    }
    let mut tail = vec![0_u8; tail_len];
    if file.read_exact(&mut tail).is_err() {
        return false;
    }
    let Some(eocd_idx) = (0..=tail.len() - 22).rev().find(|&i| {
        &tail[i..i + 4] == b"PK\x05\x06"
            && u16::from_le_bytes([tail[i + 20], tail[i + 21]]) as usize == tail.len() - i - 22
    }) else {
        return false;
    };
    let eocd_abs = tail_start + eocd_idx as u64;
    let entries_16 = u16::from_le_bytes([tail[eocd_idx + 10], tail[eocd_idx + 11]]);
    let cd_size_32 = u32::from_le_bytes([
        tail[eocd_idx + 12],
        tail[eocd_idx + 13],
        tail[eocd_idx + 14],
        tail[eocd_idx + 15],
    ]);
    let cd_offset_32 = u32::from_le_bytes([
        tail[eocd_idx + 16],
        tail[eocd_idx + 17],
        tail[eocd_idx + 18],
        tail[eocd_idx + 19],
    ]);
    let (cd_entries, cd_size, cd_offset) =
        if entries_16 == u16::MAX || cd_size_32 == u32::MAX || cd_offset_32 == u32::MAX {
            if eocd_idx < 20 || &tail[eocd_idx - 20..eocd_idx - 16] != b"PK\x06\x07" {
                return false;
            }
            let Ok(loc_bytes) = tail[eocd_idx - 12..eocd_idx - 4].try_into() else {
                return false;
            };
            let z64_offset = u64::from_le_bytes(loc_bytes);
            if z64_offset.checked_add(56).is_none_or(|end| end > eocd_abs) {
                return false;
            }
            if file.seek(SeekFrom::Start(z64_offset)).is_err() {
                return false;
            }
            let mut z64 = [0_u8; 56];
            if file.read_exact(&mut z64).is_err() || &z64[..4] != b"PK\x06\x06" {
                return false;
            }
            let entries = u64::from_le_bytes(z64[32..40].try_into().unwrap());
            let size = u64::from_le_bytes(z64[40..48].try_into().unwrap());
            let offset = u64::from_le_bytes(z64[48..56].try_into().unwrap());
            (entries, size, offset)
        } else {
            (entries_16 as u64, cd_size_32 as u64, cd_offset_32 as u64)
        };
    if cd_entries == 0
        || cd_size == 0
        || cd_size > 64 * 1024 * 1024
        || cd_offset
            .checked_add(cd_size)
            .is_none_or(|end| end > eocd_abs)
    {
        return false;
    }
    if file.seek(SeekFrom::Start(cd_offset)).is_err() {
        return false;
    }
    let mut cd = vec![0_u8; cd_size as usize];
    if file.read_exact(&mut cd).is_err() {
        return false;
    }
    let mut cursor = 0_usize;
    let mut has_pickle = false;
    let mut has_payload = false;
    let mut stored_pickles = Vec::new();
    for _ in 0..cd_entries {
        if cursor + 46 > cd.len() || &cd[cursor..cursor + 4] != b"PK\x01\x02" {
            return false;
        }
        let compression = u16::from_le_bytes([cd[cursor + 10], cd[cursor + 11]]);
        let comp_32 = u32::from_le_bytes(cd[cursor + 20..cursor + 24].try_into().unwrap());
        let uncomp_32 = u32::from_le_bytes(cd[cursor + 24..cursor + 28].try_into().unwrap());
        let name_len = u16::from_le_bytes([cd[cursor + 28], cd[cursor + 29]]) as usize;
        let extra_len = u16::from_le_bytes([cd[cursor + 30], cd[cursor + 31]]) as usize;
        let comment_len = u16::from_le_bytes([cd[cursor + 32], cd[cursor + 33]]) as usize;
        let offset_32 = u32::from_le_bytes(cd[cursor + 42..cursor + 46].try_into().unwrap());
        let Some(entry_end) = cursor
            .checked_add(46)
            .and_then(|v| v.checked_add(name_len))
            .and_then(|v| v.checked_add(extra_len))
            .and_then(|v| v.checked_add(comment_len))
        else {
            return false;
        };
        if entry_end > cd.len() {
            return false;
        }
        let name_raw = String::from_utf8_lossy(&cd[cursor + 46..cursor + 46 + name_len]);
        let extra = &cd[cursor + 46 + name_len..cursor + 46 + name_len + extra_len];
        cursor = entry_end;

        let need_u = uncomp_32 == u32::MAX;
        let need_c = comp_32 == u32::MAX;
        let need_o = offset_32 == u32::MAX;
        let (mut uncomp, mut comp, mut local_offset) =
            (uncomp_32 as u64, comp_32 as u64, offset_32 as u64);
        if need_u || need_c || need_o {
            let Some((z_u, z_c, z_o)) = parse_zip64_extra(extra, need_u, need_c, need_o) else {
                return false;
            };
            if let Some(v) = z_u {
                uncomp = v;
            }
            if let Some(v) = z_c {
                comp = v;
            }
            if let Some(v) = z_o {
                local_offset = v;
            }
        }
        if local_offset
            .checked_add(30 + name_len as u64)
            .and_then(|v| v.checked_add(comp))
            .is_none_or(|end| end > cd_offset)
        {
            return false;
        }
        let normalized = name_raw.replace('\\', "/");
        let base = normalized.rsplit('/').next().unwrap_or(&normalized);
        if (base == "data.pkl" || base == "constants.pkl") && uncomp >= 2 {
            if compression == 0 {
                stored_pickles.push(local_offset);
            } else if compression == 8 {
                has_pickle = true;
            }
        } else if uncomp > 0
            && (normalized.contains("/data/")
                || normalized.starts_with("data/")
                || normalized.contains("/tensors/")
                || normalized.starts_with("tensors/")
                || normalized.contains("/code/")
                || normalized.starts_with("code/"))
        {
            has_payload = true;
        }
    }
    for local_offset in stored_pickles {
        if file.seek(SeekFrom::Start(local_offset)).is_err() {
            return false;
        }
        let mut local_hdr = [0_u8; 30];
        if file.read_exact(&mut local_hdr).is_err() || &local_hdr[..4] != b"PK\x03\x04" {
            return false;
        }
        let l_name = u16::from_le_bytes([local_hdr[26], local_hdr[27]]) as u64;
        let l_extra = u16::from_le_bytes([local_hdr[28], local_hdr[29]]) as u64;
        let Some(data_pos) = local_offset.checked_add(30 + l_name + l_extra) else {
            return false;
        };
        if file.seek(SeekFrom::Start(data_pos)).is_err() {
            return false;
        }
        let mut start = [0_u8; 2];
        if file.read_exact(&mut start).is_err() || !is_valid_pickle_start(start[0], start[1]) {
            return false;
        }
        has_pickle = true;
    }
    has_pickle && has_payload
}

fn is_readable_pytorch_checkpoint(file: &mut fs::File, file_len: u64) -> bool {
    use std::io::{Read, Seek, SeekFrom};

    let head_len = file_len.min(512) as usize;
    let mut head = vec![0_u8; head_len];
    if file.read_exact(&mut head).is_err() {
        return false;
    }
    if head.starts_with(b"PK\x03\x04") {
        return is_pytorch_zip_checkpoint(file, file_len);
    }
    if LEGACY_PYTORCH_PREFIXES
        .iter()
        .any(|prefix| head.starts_with(prefix))
    {
        return true;
    }
    if head.len() == 512 && &head[257..262] == b"ustar" {
        if file.seek(SeekFrom::Start(0)).is_err() {
            return false;
        }
        let mut archive = tar::Archive::new(file);
        let Ok(entries) = archive.entries() else {
            return false;
        };
        let (mut has_storages, mut has_tensors, mut has_pickle) = (false, false, false);
        for entry in entries {
            let Ok(entry) = entry else {
                return false;
            };
            let Ok(entry_path) = entry.path() else {
                continue;
            };
            match entry_path.to_str() {
                Some("storages") => has_storages = true,
                Some("tensors") => has_tensors = true,
                Some("pickle") => has_pickle = true,
                _ => {}
            }
        }
        return has_storages && has_tensors && has_pickle;
    }
    false
}

fn validate_custom_checkpoint_file(path: &Path) -> AppResult<()> {
    let err = || unreadable_checkpoint_error(path);
    let meta = fs::metadata(path).map_err(|_| err())?;
    if !meta.is_file() || meta.len() == 0 {
        return Err(err());
    }
    let mut file = fs::File::open(path).map_err(|_| err())?;
    let file_len = meta.len();
    let readable = match extension(path).as_deref() {
        Some("safetensors") => is_readable_safetensors(&mut file, file_len),
        Some("pth" | "pt" | "ckpt") => is_readable_pytorch_checkpoint(&mut file, file_len),
        _ => false,
    };
    if readable {
        Ok(())
    } else {
        Err(err())
    }
}

fn custom_checkpoint_trusted(state: &AppState, path: &Path) -> AppResult<bool> {
    state.grants.check_model_file(path)?;
    let digest = catalog::sha256_file(path)?;
    checkpoint_approved(state, &digest)
}

fn set_custom_checkpoint_consent(state: &AppState, path: &Path, allow: bool) -> AppResult<bool> {
    set_custom_checkpoint_consent_for_build(state, path, allow, &crate::types::BuildInfo::current())
}

pub(crate) fn set_custom_checkpoint_consent_for_build(
    state: &AppState,
    path: &Path,
    allow: bool,
    build: &crate::types::BuildInfo,
) -> AppResult<bool> {
    state.grants.check_model_file(path)?;
    if !matches!(extension(path).as_deref(), Some("pth" | "pt" | "ckpt")) {
        return Err(AppError::Validation(
            "Only pickle-based checkpoints need confirmation.".into(),
        ));
    }
    if allow {
        ensure_checkpoint_approval_allowed(build)?;
    }
    let digest = catalog::sha256_file(path)?;
    let _io = lock(&state.settings_io)?;
    let was_approved = checkpoint_approved(state, &digest)?;
    // Sealed before it is listed: a list entry without a seal approves nothing.
    if allow {
        crate::checkpoint_approvals::record(&state.paths, &digest, true)?;
    }
    let previous = lock(&state.settings)?.trusted_checkpoint_sha256.clone();
    {
        let mut settings = lock(&state.settings)?;
        settings
            .trusted_checkpoint_sha256
            .retain(|item| item != &digest);
        if allow {
            settings.trusted_checkpoint_sha256.push(digest.clone());
        }
    }
    if let Err(error) = state.write_settings() {
        lock(&state.settings)?.trusted_checkpoint_sha256 = previous;
        if allow && !was_approved {
            let _ = crate::checkpoint_approvals::record(&state.paths, &digest, false);
        }
        return Err(error);
    }
    if !allow {
        crate::checkpoint_approvals::record(&state.paths, &digest, false)?;
    }
    Ok(allow)
}

#[tauri::command]
pub async fn checkpoint_consent(
    state: State<'_, Arc<AppState>>,
    path: String,
    allow: Option<bool>,
) -> AppResult<bool> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        let path = Path::new(&path);
        match allow {
            Some(value) => set_custom_checkpoint_consent(&state, path, value),
            None => custom_checkpoint_trusted(&state, path),
        }
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not check checkpoint: {error}")))?
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct EditModelFilePick {
    pub path: String,
    pub size_bytes: u64,
    pub detected_family: Option<String>,
}

/// Let the user pick one component file for a custom editing model.
#[tauri::command]
pub async fn choose_edit_model_file(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    role: String,
) -> AppResult<Option<EditModelFilePick>> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let title = match role.as_str() {
        "diffusion" => strings.get(
            "native.dialog.chooseDiffusionModelTitle",
            "Choose diffusion model",
        ),
        "text_encoder" => strings.get(
            "native.dialog.chooseTextEncoderTitle",
            "Choose text encoder",
        ),
        "vision" => strings.get(
            "native.dialog.chooseVisionProjectorTitle",
            "Choose vision projector",
        ),
        "vae" => strings.get("native.dialog.chooseVaeTitle", "Choose VAE"),
        _ => return Err(AppError::Validation("Unknown edit model file role.".into())),
    };
    let dialog = app.dialog().file().set_title(title).add_filter(
        strings.get("native.dialog.editWeightsFilter", "Edit model weights"),
        &["gguf", "safetensors"],
    );
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_file())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let path = picked
        .into_path()
        .map_err(|error| AppError::Validation(format!("that is not a file path: {error}")))?;
    state.grants.grant_model_file(&path);
    let size_bytes = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
    let detected_family = if role == "diffusion" {
        crate::editing::detect_gguf_edit_family(&path).map(str::to_owned)
    } else {
        None
    };
    Ok(Some(EditModelFilePick {
        path: path.to_string_lossy().into_owned(),
        size_bytes,
        detected_family,
    }))
}

pub(crate) fn save_custom_edit_model_checked(
    state: &AppState,
    custom: crate::types::CustomEditModel,
    runtime_path: &str,
) -> AppResult<()> {
    crate::updates::ensure_not_installing(state)?;
    // Saved also while jobs run (EQ H-5): a queued edit names the files it was queued with.
    validate_custom_edit_model(&custom)?;
    for path in custom.non_empty_paths() {
        state.grants.check_model_file(Path::new(path))?;
    }
    let runtime = edit_runtime(state, runtime_path)?;
    crate::editing::verify_custom_edit_load(&runtime, &custom).map_err(AppError::Validation)?;
    let mut updated = lock(&state.settings)?.clone();
    updated.custom_edit_model = custom;
    updated.edit_model_id = crate::editing::CUSTOM_EDIT_MODEL_ID.into();
    updated.edit_steps = 0;
    replace_settings(state, updated)
}

/// Verify a custom editing model with sd-cli and save its paths in settings.
#[tauri::command]
pub async fn save_custom_edit_model(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    custom: crate::types::CustomEditModel,
    runtime_path: String,
) -> AppResult<()> {
    let state_arc = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _scheduler = lock(&state_arc.scheduler)?;
        save_custom_edit_model_checked(&state_arc, custom, &runtime_path)
    })
    .await
    .map_err(|error| AppError::Config(format!("the model check failed: {error}")))??;
    emit_state_changed(&app);
    Ok(())
}

/// The folder the benchmark export save dialog starts in where the system keeps none (Linux):
/// the configured output folder when local and present, otherwise the default output folder,
/// otherwise the user's home folder so GTK never opens in an AppImage's read-only mount.
fn benchmark_export_start_folder(
    configured_output: &str,
    default_output: &Path,
    home: Option<&Path>,
) -> Option<PathBuf> {
    let configured = configured_output.trim();
    if !configured.is_empty() && crate::grants::is_local(configured) {
        let path = Path::new(configured);
        if path.is_absolute() && path.is_dir() {
            return Some(path.to_path_buf());
        }
    }
    if default_output.is_dir() {
        return Some(default_output.to_path_buf());
    }
    home.filter(|dir| dir.is_dir()).map(Path::to_path_buf)
}

#[tauri::command]
pub async fn choose_benchmark_export(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> AppResult<Option<String>> {
    use tauri_plugin_dialog::DialogExt;

    let Some(_dialog_guard) = state.try_acquire_file_dialog() else {
        return Ok(None);
    };
    let strings = state.native_strings_snapshot();
    let default_name = if lock(&state.latest_benchmark)?
        .as_ref()
        .is_some_and(crate::types::BenchmarkResult::is_v4)
    {
        "localsr-benchmark-v4.json"
    } else {
        "localsr-benchmark-v3.json"
    };
    let mut dialog = app
        .dialog()
        .file()
        .set_title(strings.get("native.dialog.exportBenchmarkTitle", "Export benchmark"))
        .set_file_name(default_name)
        .add_filter("JSON", &["json"]);
    if cfg!(target_os = "linux") {
        let configured = lock(&state.settings)?.output_directory.clone();
        let home = directories::UserDirs::new().map(|dirs| dirs.home_dir().to_path_buf());
        if let Some(folder) =
            benchmark_export_start_folder(&configured, &state.paths.default_output, home.as_deref())
        {
            dialog = dialog.set_directory(folder);
        }
    }
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_save_file())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let path = picked
        .into_path()
        .map_err(|error| AppError::Validation(format!("that is not a file path: {error}")))?;
    state.grants.grant_export_file(&path);
    Ok(Some(path.to_string_lossy().into_owned()))
}

async fn pick_folder(app: AppHandle, title: &str, current: &str) -> AppResult<Option<PathBuf>> {
    use tauri_plugin_dialog::DialogExt;

    let mut dialog = app.dialog().file().set_title(title);
    let current_path = Path::new(current);
    // A hint that names a share or device is ignored before it reaches the filesystem.
    if !current.trim().is_empty()
        && crate::grants::is_local(current)
        && current_path.is_absolute()
        && current_path.is_dir()
    {
        dialog = dialog.set_directory(current_path);
    }
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_folder())
        .await
        .map_err(|error| AppError::Config(format!("the folder dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let path = picked
        .into_path()
        .map_err(|error| AppError::Validation(format!("that is not a folder path: {error}")))?;
    Ok(Some(path))
}

/// The host's own file dialog for one program, opened beside `current` when that
/// names a file in an existing folder.
async fn pick_program(app: AppHandle, title: &str, current: &str) -> AppResult<Option<String>> {
    use tauri_plugin_dialog::DialogExt;

    let mut dialog = app.dialog().file().set_title(title);
    if let Some(folder) = Path::new(current)
        .parent()
        .filter(|folder| crate::grants::is_local(current) && folder.is_dir())
    {
        dialog = dialog.set_directory(folder);
    }
    let picked = tauri::async_runtime::spawn_blocking(move || dialog.blocking_pick_file())
        .await
        .map_err(|error| AppError::Config(format!("the file dialog failed: {error}")))?;
    let Some(picked) = picked else {
        return Ok(None);
    };
    let path = picked
        .into_path()
        .map_err(|error| AppError::Validation(format!("that is not a file path: {error}")))?
        .to_string_lossy()
        .into_owned();
    Ok(Some(path))
}

#[tauri::command]
pub fn open_bug_report(url: String) -> AppResult<()> {
    open_bug_report_with(&url, |target| {
        crate::host_open::that_detached(target)?;
        Ok(())
    })
}

pub(crate) fn open_bug_report_with(
    url: &str,
    open_fn: impl FnOnce(&str) -> AppResult<()>,
) -> AppResult<()> {
    let parsed =
        reqwest::Url::parse(url).map_err(|error| AppError::Validation(error.to_string()))?;
    if parsed.scheme() != "https"
        || parsed.host_str() != Some("github.com")
        || parsed.port_or_known_default() != Some(443)
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.path() != "/HerRei/local-upscale/issues/new"
        || !parsed
            .query_pairs()
            .any(|(key, value)| key == "template" && value == "bug_report.yml")
    {
        return Err(AppError::Validation("Invalid report URL".into()));
    }
    open_fn(parsed.as_str())
}

pub(crate) const USER_GUIDE_URL: &str = "https://localsr.com/guide/";

#[tauri::command]
pub fn open_user_guide() -> AppResult<()> {
    open_detached_coded(
        USER_GUIDE_URL,
        USER_GUIDE_URL,
        "could not open the user guide",
    )
}

/// The editions that use a GPU this one cannot (CUDA, DirectML, ROCm) are on this page;
/// ci/public-beta-release.json publishes the same address.
pub(crate) const DOWNLOAD_PAGE_URL: &str = "https://localsr.com/download/";

/// The download page, at its portable section for a portable copy.
pub(crate) fn download_page_for(paths: &crate::paths::AppPaths) -> &'static str {
    if paths.is_portable_copy() {
        crate::portable_copy::DOWNLOAD_PAGE_URL
    } else {
        DOWNLOAD_PAGE_URL
    }
}

pub(crate) fn is_allowed_download_page_url(url: &str) -> bool {
    url == DOWNLOAD_PAGE_URL
        || url == crate::portable_copy::DOWNLOAD_PAGE_URL
        || url == "https://localsr.com/download"
}

#[tauri::command]
pub fn open_download_page(state: State<'_, Arc<AppState>>, url: Option<String>) -> AppResult<()> {
    if let Some(requested) = url.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        if !is_allowed_download_page_url(requested) {
            return Err(AppError::Validation(
                "That is not LocalSR's download page.".into(),
            ));
        }
        return open_detached_coded(requested, requested, "could not open the download page");
    }
    let target = download_page_for(&state.paths);
    open_detached_coded(target, target, "could not open the download page")
}

/// Show a portable copy's data folder in the system's file manager. Not locked while a job
/// runs: it changes nothing.
#[tauri::command]
pub fn reveal_data_folder(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    let data = state
        .paths
        .portable_data()
        .ok_or_else(|| AppError::Validation("This copy of LocalSR is not portable.".into()))?;
    let display = data.to_string_lossy().into_owned();
    open_detached_coded(data, &display, "could not show the data folder")
}

pub(crate) const CUSTOM_MODEL_TUTORIAL_URL: &str = "https://localsr.com/help/#custom-model";

#[tauri::command]
pub fn open_custom_model_tutorial() -> AppResult<()> {
    open_detached_coded(
        CUSTOM_MODEL_TUTORIAL_URL,
        CUSTOM_MODEL_TUTORIAL_URL,
        "could not open the tutorial",
    )
}

/// Why editing cannot start when the engine lists no edit step. The Intel Mac edition never
/// has one (no editing runtime in its build), so an update would not help there.
pub(crate) fn edit_unsupported_message(build: &crate::types::BuildInfo) -> String {
    if build.is_intel_mac() {
        "Editing is not in the Intel Mac edition. Use Fix.".into()
    } else if build.edition.as_deref() == Some("windows-arm") {
        "Editing is not in the Windows on ARM edition. Use Fix.".into()
    } else {
        "This worker does not support editing. Update LocalSR.".into()
    }
}

pub(crate) const INTEL_MAC_HELP_URL: &str = "https://localsr.com/help/#intel-mac";

#[tauri::command]
pub fn open_intel_mac_help() -> AppResult<()> {
    open_detached_coded(
        INTEL_MAC_HELP_URL,
        INTEL_MAC_HELP_URL,
        "could not open the Intel Mac help page",
    )
}

pub(crate) const PRIVACY_PAGE_URL: &str = "https://localsr.com/privacy/";

#[tauri::command]
pub fn open_privacy_page() -> AppResult<()> {
    open_detached_coded(
        PRIVACY_PAGE_URL,
        PRIVACY_PAGE_URL,
        "could not open the privacy page",
    )
}

pub(crate) const LICENCES_PAGE_URL: &str =
    "https://github.com/HerRei/local-upscale/blob/main/THIRD_PARTY_NOTICES.md";

#[tauri::command]
pub fn open_licences_page() -> AppResult<()> {
    open_detached_coded(
        LICENCES_PAGE_URL,
        LICENCES_PAGE_URL,
        "could not open the licences page",
    )
}

#[tauri::command]
pub fn open_nvidia_licence(wheel: bool) -> AppResult<()> {
    let url = if wheel {
        "https://github.com/NVIDIA/TensorRT/blob/d0faf303ba766f20cd9fd8c413a112fc2e5a397b/python/packaging/libs_wheel/LICENSE.txt"
    } else {
        "https://docs.nvidia.com/deeplearning/tensorrt/10.x.x/reference/sla.html"
    };
    open_detached_coded(url, url, "could not open the NVIDIA licence")
}

pub(crate) const SOURCE_CODE_URL: &str = "https://github.com/HerRei/local-upscale";

#[tauri::command]
pub fn open_source_page() -> AppResult<()> {
    open_detached_coded(
        SOURCE_CODE_URL,
        SOURCE_CODE_URL,
        "could not open the source code page",
    )
}

pub(crate) const RELEASE_NOTES_URL: &str = "https://localsr.com/release-notes/#release-v0.8.0-beta";

#[tauri::command]
pub fn open_release_notes_page() -> AppResult<()> {
    open_detached_coded(
        RELEASE_NOTES_URL,
        RELEASE_NOTES_URL,
        "could not open the release notes",
    )
}

/// FFmpeg stays the user's own action: LocalSR never downloads or bundles it.
#[tauri::command]
pub fn open_ffmpeg_download_page() -> AppResult<()> {
    const URL: &str = "https://ffmpeg.org/download.html";
    open_detached_coded(URL, URL, "could not open the FFmpeg download page")
}

/// Whether something other than the user's selected FFmpeg can handle H.264/HEVC:
/// the system codecs (macOS) or an FFmpeg the worker found on this computer.
pub(crate) fn external_codecs_available(state: &AppState) -> bool {
    let Ok(capabilities) = state.capabilities.lock() else {
        return false;
    };
    let media = &capabilities.media;
    media["system_codecs"].is_object()
        || media["external_ffmpeg"]["detected"]
            .as_array()
            .is_some_and(|found| !found.is_empty())
}

/// How to install FFmpeg on this computer: the package manager's command and,
/// where a distribution needs an extra repository, a note about it.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub struct FfmpegInstallHint {
    pub command: String,
    pub note: String,
    pub system: String,
}

pub(crate) fn install_hint_for(os: &str, os_release: &str) -> FfmpegInstallHint {
    let hint = |command: &str, note: &str, system: &str| FfmpegInstallHint {
        command: command.into(),
        note: note.into(),
        system: system.into(),
    };
    match os {
        "macos" => return hint("brew install ffmpeg", "Needs Homebrew (brew.sh).", "macOS"),
        "windows" => {
            return hint(
                "winget install Gyan.FFmpeg",
                "Open a new terminal afterwards so PATH is refreshed.",
                "Windows",
            )
        }
        _ => {}
    }
    let field = |name: &str| -> String {
        os_release
            .lines()
            .find_map(|line| {
                line.strip_prefix(name)
                    .and_then(|rest| rest.strip_prefix('='))
            })
            .map(|value| value.trim().trim_matches('"').to_ascii_lowercase())
            .unwrap_or_default()
    };
    let id = field("ID");
    let like = format!("{id} {}", field("ID_LIKE"));
    let has = |name: &str| like.split_whitespace().any(|word| word == name);
    if has("fedora") {
        hint(
            "sudo dnf install ffmpeg",
            "Fedora's own ffmpeg-free package has no H.264; enable RPM Fusion first.",
            "Fedora",
        )
    } else if has("rhel") || has("centos") {
        hint(
            "sudo dnf install ffmpeg",
            "Needs the RPM Fusion or EPEL repository.",
            "RHEL",
        )
    } else if has("arch") {
        hint("sudo pacman -S ffmpeg", "", "Arch Linux")
    } else if has("suse") || has("opensuse") {
        hint(
            "sudo zypper install ffmpeg",
            "Needs the Packman repository for H.264.",
            "openSUSE",
        )
    } else if has("alpine") {
        hint("sudo apk add ffmpeg", "", "Alpine")
    } else if has("nixos") {
        hint("nix-env -iA nixpkgs.ffmpeg", "", "NixOS")
    } else if has("debian") || has("ubuntu") || id.is_empty() {
        hint(
            "sudo apt install ffmpeg",
            "",
            if has("ubuntu") { "Ubuntu" } else { "Debian" },
        )
    } else {
        hint(
            "sudo apt install ffmpeg",
            "Use your distribution's package manager if it is not apt.",
            "Linux",
        )
    }
}

#[tauri::command]
pub fn ffmpeg_install_hint() -> FfmpegInstallHint {
    let release = std::fs::read_to_string("/etc/os-release").unwrap_or_default();
    install_hint_for(std::env::consts::OS, &release)
}

/// Open the user's terminal with the install command typed in, so they can
/// read it and approve any password prompt themselves. Only the command from
/// `ffmpeg_install_hint` is accepted.
#[tauri::command]
pub fn open_terminal_with_install_command(command: String) -> AppResult<()> {
    if command != ffmpeg_install_hint().command {
        return Err(AppError::Validation("unexpected install command".into()));
    }
    open_terminal(&command).map_err(|error| {
        AppError::Config(format!(
            "could not open a terminal for the install command: {error}"
        ))
    })
}

#[cfg(target_os = "macos")]
fn open_terminal(command: &str) -> std::io::Result<()> {
    let script = format!("tell application \"Terminal\" to do script \"{command}\"");
    std::process::Command::new("osascript")
        .args([
            "-e",
            "tell application \"Terminal\" to activate",
            "-e",
            &script,
        ])
        .status()
        .and_then(|status| {
            if status.success() {
                Ok(())
            } else {
                Err(std::io::Error::other("osascript failed"))
            }
        })
}

/// How the Windows install terminal is started. cmd.exe looks a bare program name
/// up in its working folder before PATH, and LocalSR inherits the folder it was
/// started from (a double-clicked video's folder), so a planted `cmd.bat` or
/// `winget.bat` there would run. Both cmd.exe are named by their System32 path,
/// both run in System32, and `NoDefaultCurrentDirectoryInExePath` makes cmd.exe
/// skip the working folder when it looks up `winget`. winget itself stays a bare
/// name: it is a per-user app alias whose folder Windows does not fix.
#[cfg(any(target_os = "windows", test))]
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct WindowsTerminalLaunch {
    pub(crate) program: PathBuf,
    pub(crate) arguments: Vec<String>,
    pub(crate) current_dir: PathBuf,
    pub(crate) environment: Vec<(&'static str, &'static str)>,
}

#[cfg(any(target_os = "windows", test))]
pub(crate) fn windows_terminal_launch(system_dir: &Path, command: &str) -> WindowsTerminalLaunch {
    let cmd = PathBuf::from(format!(r"{}\cmd.exe", system_dir.to_string_lossy()));
    WindowsTerminalLaunch {
        program: cmd.clone(),
        arguments: vec![
            "/c".into(),
            "start".into(),
            // `start` takes its first quoted argument as the window title.
            String::new(),
            "/D".into(),
            system_dir.to_string_lossy().into_owned(),
            cmd.to_string_lossy().into_owned(),
            "/k".into(),
            command.into(),
        ],
        current_dir: system_dir.to_path_buf(),
        environment: vec![("NoDefaultCurrentDirectoryInExePath", "1")],
    }
}

#[cfg(target_os = "windows")]
fn open_terminal(command: &str) -> std::io::Result<()> {
    let launch = windows_terminal_launch(&crate::system_dir::system_directory(), command);
    let mut process = std::process::Command::new(&launch.program);
    process
        .args(&launch.arguments)
        .current_dir(&launch.current_dir);
    for (name, value) in &launch.environment {
        process.env(name, value);
    }
    process.spawn().map(|_| ())
}

#[cfg(target_os = "linux")]
fn open_terminal(command: &str) -> std::io::Result<()> {
    let script = format!("{command}; echo; read -r -p 'Press Enter to close this window'");
    // xfce4-terminal takes the whole command as one -e argument, so it needs its
    // own string; binding it here keeps it alive for as long as the array.
    let single_argument = format!("bash -c \"{script}\"");
    let attempts: [(&str, Vec<&str>); 5] = [
        ("x-terminal-emulator", vec!["-e", "bash", "-c", &script]),
        ("gnome-terminal", vec!["--", "bash", "-c", &script]),
        ("konsole", vec!["-e", "bash", "-c", &script]),
        ("xfce4-terminal", vec!["-e", &single_argument]),
        ("xterm", vec!["-e", "bash", "-c", &script]),
    ];
    let mut last = std::io::Error::other("no terminal emulator found");
    // The terminal outlives LocalSR: it gets the system's environment, not the AppImage's.
    let environment = crate::host_open::host_environment();
    for (program, arguments) in attempts {
        let mut command = std::process::Command::new(program);
        command.args(&arguments);
        if let Some(environment) = environment.as_deref() {
            crate::host_open::with_environment(&mut command, environment);
        }
        match command.spawn() {
            Ok(_) => return Ok(()),
            Err(error) => last = error,
        }
    }
    Err(last)
}

#[tauri::command]
pub async fn diagnostic_summary(
    state: State<'_, Arc<AppState>>,
    local_timings: Option<bool>,
) -> AppResult<String> {
    let state = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        diagnostic_summary_checked(&state, local_timings.unwrap_or(false))
    })
    .await
    .map_err(|error| AppError::Config(format!("Could not collect diagnostics: {error}")))?
}

pub(crate) fn diagnostic_summary_checked(
    state: &AppState,
    local_timings: bool,
) -> AppResult<String> {
    let snapshot = state.snapshot()?;
    let installed_images = snapshot
        .catalog
        .models
        .iter()
        .filter(|model| model.installed)
        .count();
    let installed_video = snapshot
        .catalog
        .video_models
        .iter()
        .filter(|model| model.installed)
        .count();
    let installed_photo_bundles = snapshot
        .catalog
        .photo_models
        .iter()
        .filter(|model| model.installed)
        .count();
    let jobs = snapshot
        .jobs
        .iter()
        .fold(std::collections::BTreeMap::new(), |mut counts, job| {
            *counts.entry(job.status.clone()).or_insert(0_u64) += 1;
            counts
        });
    let devices: Vec<Value> = snapshot
        .capabilities
        .devices
        .iter()
        .map(|device| {
            json!({
                "id": device.id,
                "type": device.device_type,
                "name": device.name,
                "total_memory": device.total_memory,
                "supports_fp16": device.supports_fp16
            })
        })
        .collect();
    let mut summary = json!({
        "privacy": "File paths and media names omitted",
        "video_memory": snapshot.runtime.video_memory,
        "app_version": snapshot.app_version,
        "protocol_version": snapshot.protocol_version,
        "platform": std::env::consts::OS,
        "architecture": std::env::consts::ARCH,
        "worker": snapshot.runtime.worker,
        "engine": snapshot.engine,
        "catalog_revision": snapshot.catalog.catalog_revision,
        "installed_image_models": installed_images,
        "installed_video_models": installed_video,
        "installed_photo_bundles": installed_photo_bundles,
        "media_count": snapshot.media.len(),
        "job_status_counts": jobs,
        "memory_pressure": snapshot.capabilities.system_memory_pressure_level,
        "devices": devices,
        "preview_crops": state.crop_trace.summary()
    });
    if local_timings {
        if let Some(timing) = state
            .photo_timings
            .as_ref()
            .and_then(|timing| timing.lock().ok())
        {
            summary["timing_stamps"] = timing.diagnostics();
        }
    }
    #[cfg(target_os = "linux")]
    {
        summary["amdgpu_kernel_faults"] = json!(crate::diagnostics::amdgpu_kernel_faults());
    }
    Ok(serde_json::to_string_pretty(&summary)?)
}

fn ensure_not_moving_models(state: &AppState) -> AppResult<()> {
    if state
        .moving_models
        .load(std::sync::atomic::Ordering::SeqCst)
    {
        Err(AppError::Validation(
            "Wait for the model folder move to finish first.".into(),
        ))
    } else {
        Ok(())
    }
}

fn ensure_not_missing_model_root(state: &AppState) -> AppResult<()> {
    if state.model_root_missing() {
        Err(AppError::Validation(
            "The model folder is unavailable. Reconnect the drive, choose another folder, or reset to default."
                .into(),
        ))
    } else {
        Ok(())
    }
}

fn ensure_queue_idle(state: &AppState) -> AppResult<()> {
    ensure_not_moving_models(state)?;
    if lock(&state.database)?.has_inflight_jobs()? {
        Err(AppError::Validation(
            "the processing queue is already active; cancel it before starting another batch"
                .into(),
        ))
    } else {
        Ok(())
    }
}

fn clear_completed_result_locked(runtime: &mut crate::types::RuntimeStatus) {
    runtime.progress = 0.0;
    runtime.last_output_path.clear();
    runtime.result_preview_data_url.clear();
    runtime.elapsed_seconds = 0.0;
    runtime.estimated_remaining_seconds = 0.0;
    runtime.throughput = 0.0;
    runtime.throughput_unit.clear();
    runtime.active_tile_size = 0;
    if runtime.worker == "ready" {
        runtime.status_title = "Ready".into();
        runtime.status_detail = "The isolated inference engine is ready.".into();
    }
}

/// HEIC, MOV and ProRes are written by macOS's own encoders, so only macOS accepts them.
fn output_format_is_valid(format: &str) -> bool {
    matches!(format, "png" | "jpg" | "tif" | "webp" | "dng" | "fits")
        || (format == "heic" && cfg!(target_os = "macos"))
}

fn video_container_is_valid(container: &str) -> bool {
    matches!(container, "mp4" | "mkv" | "mov" | "sequence")
}

fn video_codec_is_valid(codec: &str) -> bool {
    matches!(
        codec,
        "auto" | "av1" | "vp9" | "ffv1" | "h264" | "hevc" | "prores_hq" | "png16" | "tiff16"
    ) || (codec == "prores" && cfg!(target_os = "macos"))
}

/// Whether the engine announced `name` in the list `media[key]` (or in `media[key][sub]`).
fn announced(list: &Value, name: &str) -> bool {
    list.as_array()
        .is_some_and(|items| items.iter().any(|item| item == name))
}

/// HEIC images and MOV/ProRes videos need the macOS codecs the engine reports. The
/// engine says so in the capabilities; a host that has not heard from it offers neither.
fn validate_system_outputs(input: &StartBatchInput, media: &Value) -> AppResult<()> {
    if input.task == "video" {
        if input.video_container == "mov"
            && input.video_codec != "prores_hq"
            && input.video_bit_depth == 8
            && !announced(&media["system_codecs"]["encode"], "prores")
        {
            return Err(AppError::Validation(
                "MOV and ProRes export use the codecs of macOS, which this computer does not have."
                    .into(),
            ));
        }
    } else if input.output_format == "heic" && !announced(&media["image_output"], "heic") {
        return Err(AppError::Validation(
            "HEIC output needs macOS, which provides the HEIC encoder.".into(),
        ));
    }
    Ok(())
}

/// The device a run uses. A device this computer does not report is refused, except
/// the one saved in the settings: it stays saved, since the device may come back,
/// and the run uses the CPU, which is always there.
pub(crate) fn resolve_device(state: &AppState, requested: &str) -> AppResult<String> {
    resolve_device_for_build(state, requested, &crate::types::BuildInfo::current())
}

pub(crate) fn resolve_device_for_build(
    state: &AppState,
    requested: &str,
    build: &crate::types::BuildInfo,
) -> AppResult<String> {
    let capabilities = lock(&state.capabilities)?;
    let reported = |id: &str| {
        (id != "mps" || build.allows_mps())
            && capabilities.devices.iter().any(|device| device.id == id)
    };
    if reported(requested) {
        return Ok(requested.to_owned());
    }
    if capabilities.system_ram_total == 0 {
        return Err(AppError::Validation(
            "LocalSR is still detecting this computer's hardware. Try again in a moment.".into(),
        ));
    }
    if requested == lock(&state.settings)?.device_id && reported("cpu") {
        return Ok("cpu".into());
    }
    Err(AppError::Validation(
        "The selected device is not available on this computer. Choose another one in Settings."
            .into(),
    ))
}

/// A photo job with a step that sets the alpha saves in a format that keeps it, as its plan
/// says (`job_plan::output_format_keeping_alpha`).
fn keep_alpha_output_format(input: &mut StartBatchInput) {
    if input.task != "video" {
        let chosen = std::mem::take(&mut input.output_format);
        input.output_format = crate::job_plan::output_format_keeping_alpha(
            crate::steps::registry(),
            &input.step_stages,
            &chosen,
        );
        if chosen == "dng" && input.output_format != "dng" {
            input.output_bit_depth = crate::job_plan::output_bit_depth_for(
                &chosen,
                &input.output_format,
                input.output_bit_depth,
            );
        }
    }
}

const RECOVER_LABS_OFF: &str =
    "Recover is a Labs experiment. Turn it on in Settings › Labs, or choose another model.";
const RECOVER_NO_PATCH: &str =
    "Recover has no preview patch: it loads its model for each photo. Start the job to see it.";

/// Recover (Labs) runs only once the user turned it on in Settings › Labs, and not in the
/// preview patch, which would load its model for every square.
fn validate_recover_labs(
    catalog: &crate::types::CatalogManifest,
    input: &StartBatchInput,
    settings: &crate::types::UiSettings,
    scope: StartScope,
) -> AppResult<()> {
    let recover = input.task == "upscale"
        && crate::catalog::photo_model(catalog, &input.model_id)
            .is_some_and(|model| model.engine_kind == crate::catalog::RECOVER_ENGINE_KIND);
    if !recover {
        return Ok(());
    }
    if !settings.photo_recover {
        return Err(AppError::Validation(RECOVER_LABS_OFF.into()));
    }
    if scope == StartScope::Patch {
        return Err(AppError::Validation(RECOVER_NO_PATCH.into()));
    }
    Ok(())
}

const FLASH_LABS_OFF: &str = "Kandinsky ImageSR 2.0 Flash is a Labs experiment. Turn it on in Settings › Labs, or choose another model.";

/// Kandinsky ImageSR 2.0 Flash (Labs) runs, in a job or the preview patch, only once the user
/// turned it on in Settings › Labs.
fn validate_flash_labs(
    catalog: &crate::types::CatalogManifest,
    input: &StartBatchInput,
    settings: &crate::types::UiSettings,
) -> AppResult<()> {
    let flash = input.task == "upscale"
        && crate::catalog::photo_model(catalog, &input.model_id)
            .is_some_and(crate::catalog::is_flash);
    if flash && !settings.photo_flash {
        return Err(AppError::Validation(FLASH_LABS_OFF.into()));
    }
    Ok(())
}

const LIVE_LABS_OFF: &str =
    "Live ×2 is a Labs experiment. Turn it on in Settings › Labs, or choose another model.";

/// Live ×2 (Labs) runs only once the user turned it on in Settings › Labs.
fn validate_live_labs(
    catalog: &crate::types::CatalogManifest,
    input: &StartBatchInput,
    settings: &crate::types::UiSettings,
) -> AppResult<()> {
    let live = input.task == "video"
        && catalog.video_models.iter().any(|model| {
            model.model_id == input.video_model_id
                && model.engine_kind == crate::catalog::LIVE_ENGINE_KIND
        });
    if live && !settings.live_video {
        return Err(AppError::Validation(LIVE_LABS_OFF.into()));
    }
    Ok(())
}

/// Which checks `prepare_start_input` runs: a job (queued, tried or timed) writes a file, the
/// preview patch writes none, so its output folder, format and programs are not checked.
#[derive(Clone, Copy, PartialEq, Eq)]
enum StartScope {
    Job,
    Patch,
}

/// The Start settings as every plan of them sees them: the device resolved, the output format
/// kept for an alpha step, the main stage left with only the parameters its model declares,
/// and the whole set checked against this build and the running engine. Start, Try others
/// (once for the settings, again per candidate), the time estimate and the preview patch all
/// come through here, so none of them sends the worker what Start would refuse. The resolved
/// checkpoint is checked after the selection (`validate_checkpoint_engine`).
fn prepare_start_input(
    state: &AppState,
    input: &mut StartBatchInput,
    scope: StartScope,
) -> AppResult<()> {
    input.device = resolve_device(state, &input.device)?;
    if scope == StartScope::Job {
        keep_alpha_output_format(input);
    }
    keep_declared_primary_params(&*lock(&state.catalog)?, input);
    validate_recover_labs(
        &*lock(&state.catalog)?,
        input,
        &*lock(&state.settings)?,
        scope,
    )?;
    validate_flash_labs(&*lock(&state.catalog)?, input, &*lock(&state.settings)?)?;
    validate_live_labs(&*lock(&state.catalog)?, input, &*lock(&state.settings)?)?;
    match scope {
        StartScope::Job => validate_start(input, state)?,
        StartScope::Patch => validate_start_input(input, external_codecs_available(state))?,
    }
    validate_bit_depth_engine(input, lock(&state.engine)?.as_ref())?;
    validate_target_size_engine(input, lock(&state.engine)?.as_ref())?;
    validate_speed_mode_engine(input, lock(&state.engine)?.as_ref())?;
    if let Some(target) = input
        .target_size
        .as_ref()
        .filter(|_| input.task == "upscale")
    {
        target
            .validate_for_format(&input.output_format)
            .map_err(|reason| AppError::Validation(format!("Size: {reason}.")))?;
    }
    validate_fix_engine(input, lock(&state.engine)?.as_ref())?;
    validate_stage_params_engine(&input.fix_stages, lock(&state.engine)?.as_ref())?;
    validate_step_stages_engine(&input.step_stages, lock(&state.engine)?.as_ref())?;
    if input
        .step_stages
        .iter()
        .any(|selection| selection.step == "dereflect")
        && !(input.device == "mps" || input.device == "cuda" || input.device.starts_with("cuda:"))
    {
        return Err(AppError::Validation(
            "Reflections needs Apple silicon or a CUDA or ROCm graphics card.".into(),
        ));
    }
    // Lock order: `catalog` before `engine`. Both guards live to the end of this statement;
    // nothing may take `catalog` while it holds `engine` (see `queued_engine_refusal`).
    validate_photo_bundle_engine(
        &*lock(&state.catalog)?,
        input,
        lock(&state.engine)?.as_ref(),
    )?;
    let steps = crate::steps::registry();
    if input.task == "video"
        && input.video_interpolation != "off"
        && !lock(&state.engine)?.as_ref().is_some_and(|engine| {
            steps
                .required_feature("interpolate")
                .is_some_and(|required| engine.features.iter().any(|f| f == required))
        })
    {
        return Err(AppError::Validation(
            "This worker does not support frame interpolation. Update LocalSR or turn interpolation off.".into(),
        ));
    }
    validate_slow_motion_engine(input, lock(&state.engine)?.as_ref())?;
    if input.task == "video"
        && input.video_clean_audio
        && !lock(&state.engine)?.as_ref().is_some_and(|engine| {
            steps
                .required_feature("audio_denoise")
                .is_some_and(|required| engine.features.iter().any(|f| f == required))
        })
    {
        return Err(AppError::Validation(
            "This worker does not support audio cleanup. Update LocalSR or turn Clean up audio off.".into(),
        ));
    }
    Ok(())
}

fn validate_start(input: &StartBatchInput, state: &AppState) -> AppResult<()> {
    validate_start_input(input, external_codecs_available(state))?;
    state.programs.check(&input.external_ffmpeg_path)?;
    // A captured Folder destination also belongs to the request used by estimates.
    // Beside, Ask, launch folders and section clips resolve their own destination at admission.
    if !input.output_directory.trim().is_empty()
        && input.launch_ids.is_empty()
        && input.video_range.is_none()
        && lock(&state.settings)?.output_location.unwrap_or_default()
            == crate::types::OutputLocation::Folder
    {
        state
            .grants
            .check_output_folder(Path::new(&input.output_directory))?;
    }
    if input.model_id == "__custom__" {
        state
            .grants
            .check_model_file(Path::new(&input.custom_model_path))?;
    }
    check_stage_masks_granted(input, state)?;
    let media = state
        .capabilities
        .lock()
        .map(|capabilities| capabilities.media.clone())
        .unwrap_or(Value::Null);
    validate_system_outputs(input, &media)
}

fn validate_custom_edit_model(custom: &crate::types::CustomEditModel) -> AppResult<()> {
    if !custom.family.is_empty() && crate::editing::find_family_spec(&custom.family).is_none() {
        return Err(AppError::Validation(
            "unsupported editing model family".into(),
        ));
    }
    for path in [
        custom.diffusion_path.as_str(),
        custom.text_encoder_path.as_str(),
        custom.vision_path.as_str(),
        custom.vae_path.as_str(),
    ] {
        if path.len() > 4096 || path.contains('\0') {
            return Err(AppError::Validation(
                "the custom editing model path is invalid".into(),
            ));
        }
    }
    Ok(())
}

fn validate_settings(settings: &UiSettings) -> AppResult<()> {
    let steps = crate::steps::registry();
    let limits = steps.limits();
    validate_fix_selections(&settings.fix_stages)?;
    validate_step_stages(&settings.step_stages, None)?;
    validate_primary_params(settings.primary_params.as_ref())?;
    if !matches!(
        settings.preview_patch.as_str(),
        "auto" | "live" | "manual" | "off"
    ) {
        return Err(AppError::Validation("unknown preview patch setting".into()));
    }
    if !crate::types::is_valid_preview_patch_size(settings.preview_patch_size) {
        return Err(AppError::Validation("unknown preview patch size".into()));
    }
    if !crate::speed_modes::is_known(settings.speed_mode.as_deref()) {
        return Err(AppError::Validation("unknown speed setting".into()));
    }
    if !matches!(settings.interface_scale, 100 | 110 | 125 | 150) {
        return Err(AppError::Validation(
            "interface scale must be 100, 110, 125, or 150 percent".into(),
        ));
    }
    if !matches!(
        settings.interface_font.as_str(),
        "plex" | "legible" | "lexend"
    ) {
        return Err(AppError::Validation("unknown interface font".into()));
    }
    if !matches!(
        settings.folder_frames.as_str(),
        "ask" | "sequence" | "photos"
    ) {
        return Err(AppError::Validation("unknown folder frames setting".into()));
    }
    if !matches!(
        settings.language.as_str(),
        "system" | "en" | "zh-CN" | "de" | "ja"
    ) {
        return Err(AppError::Validation("unknown language".into()));
    }
    if !settings.task.is_empty()
        && !matches!(
            settings.task.as_str(),
            "upscale" | "denoise" | "edit" | "video"
        )
    {
        return Err(AppError::Validation("unknown task".into()));
    }
    if !matches!(settings.video_task.as_str(), "" | "upscale" | "denoise") {
        return Err(AppError::Validation("unknown video task".into()));
    }
    // Zero steps means the chosen model's own default.
    if (settings.edit_max_dimension != 0
        && !steps.param_has_int_choice("edit", "max_dimension", settings.edit_max_dimension))
        || !steps.param_ui_int_in_range("edit", "steps", settings.edit_steps)
        || !steps.param_int_in_range("edit", "seed", settings.edit_seed)
        || settings.edit_model_id.len() > 64
    {
        return Err(AppError::Validation(
            "unsupported edit size, step count, seed or model".into(),
        ));
    }
    if settings.edit_vram_limit_mb != 0 && settings.edit_vram_limit_mb < 1024 {
        return Err(AppError::Validation(
            "Edit VRAM limit must be 0 (automatic) or at least 1024 MiB.".into(),
        ));
    }
    if settings
        .edit_speed
        .as_deref()
        .is_some_and(|speed| speed.parse::<crate::protocol::EditSpeed>().is_err())
    {
        return Err(AppError::Validation("unknown edit quality".into()));
    }
    if settings
        .then_scale
        .is_some_and(|scale| !matches!(scale, 2..=4))
    {
        return Err(AppError::Validation(
            "Choose 2×, 3× or 4× for the upscale after editing.".into(),
        ));
    }
    if settings
        .edit_text_encoder
        .parse::<crate::protocol::EditPlacement>()
        .is_err()
        || settings
            .edit_vae
            .parse::<crate::protocol::EditPlacement>()
            .is_err()
    {
        return Err(AppError::Validation(
            "Invalid text encoder or VAE placement.".into(),
        ));
    }
    validate_custom_edit_model(&settings.custom_edit_model)?;
    crate::name_pattern::validate_for_settings(&settings.output_name_pattern)
        .map_err(AppError::Validation)?;
    for (list, limit, name) in [
        (
            &settings.recipe_pins,
            crate::types::MAX_RECIPE_PINS,
            "pinned",
        ),
        (
            &settings.recipe_recent,
            crate::types::MAX_RECIPE_RECENT,
            "recent",
        ),
    ] {
        let mut seen = HashSet::new();
        if list.len() > limit
            || !list
                .iter()
                .all(|id| crate::types::is_valid_recipe_list_id(id) && seen.insert(id))
        {
            return Err(AppError::Validation(format!(
                "{name} recipes must be at most {limit} different ids of 1 to 64 characters"
            )));
        }
    }
    if !matches!(settings.quality.as_str(), "" | "quick" | "best" | "custom")
        || !matches!(
            settings.content.as_str(),
            "" | "photo" | "illustration" | "film" | "old_video" | "astro" | "scan"
        )
        || settings.fixes.len() > limits.max_fix_chips
        || !settings
            .fixes
            .iter()
            .all(|fix| steps.is_valid_fix_chip(fix))
        || settings.preset_pins.len() > 64
        || !settings
            .preset_pins
            .iter()
            .all(|(slot, model_id)| slot.len() <= 64 && model_id.len() <= 64)
    {
        return Err(AppError::Validation(
            "unsupported quality, content, fix, or preset pin setting".into(),
        ));
    }
    if !output_format_is_valid(&settings.output_format)
        || !matches!(settings.output_bit_depth, 8 | 16)
        || !matches!(settings.photo_bit_depth.as_str(), "auto" | "8" | "16")
        || !matches!(settings.fits_stretch.as_str(), "auto" | "none")
        || !video_container_is_valid(&settings.video_container)
        || !video_codec_is_valid(&settings.video_codec)
        || !matches!(settings.video_bit_depth, 8 | 10)
        || !matches!(settings.video_hdr_mode.as_str(), "tone_map" | "preserve")
        || !matches!(
            settings.precision.as_str(),
            "auto" | "fp32" | "fp16" | "bf16"
        )
        || !interpolation_choice_is_valid(
            &settings.video_interpolation,
            &settings.video_interpolation_order,
        )
    {
        return Err(AppError::Validation(
            "unsupported output or precision setting".into(),
        ));
    }
    if settings.task != "video"
        && settings.output_bit_depth == 16
        && !matches!(
            settings.output_format.as_str(),
            "png" | "tif" | "dng" | "fits"
        )
    {
        return Err(AppError::Validation(
            "16-bit output is only supported for PNG and TIFF images.".into(),
        ));
    }
    if settings.video_codec == "ffv1" && settings.video_container != "mkv" {
        return Err(AppError::Validation(
            "Lossless FFV1 video requires the MKV container.".into(),
        ));
    }
    if settings.video_container == "mov"
        && settings.video_bit_depth == 8
        && settings.video_codec != "prores_hq"
        && !cfg!(target_os = "macos")
    {
        return Err(AppError::Validation(
            "This MOV export needs the macOS system codecs.".into(),
        ));
    }
    if settings.video_container == "mov"
        && !matches!(
            settings.video_codec.as_str(),
            "hevc" | "prores" | "prores_hq"
        )
    {
        return Err(AppError::Validation(
            "MOV holds only HEVC or Apple ProRes video.".into(),
        ));
    }
    if matches!(settings.video_codec.as_str(), "prores" | "prores_hq")
        && settings.video_container != "mov"
    {
        return Err(AppError::Validation(
            "Apple ProRes video requires the MOV container.".into(),
        ));
    }
    if (settings.video_container == "sequence")
        != matches!(settings.video_codec.as_str(), "png16" | "tiff16")
    {
        return Err(AppError::Validation(
            "PNG16 and TIFF16 require the image sequence output format.".into(),
        ));
    }
    if settings.video_bit_depth == 10 && matches!(settings.video_codec.as_str(), "h264" | "prores")
    {
        return Err(AppError::Validation(
            "Choose a codec that supports 10-bit SDR.".into(),
        ));
    }
    if settings.external_ffmpeg_path.len() > 4096 || settings.external_ffmpeg_path.contains('\0') {
        return Err(AppError::Validation(
            "the external FFmpeg path is invalid".into(),
        ));
    }
    if let Some(target) = &settings.target_size {
        target
            .validate_for_format(&settings.output_format)
            .map_err(|reason| AppError::Validation(format!("Size: {reason}.")))?;
    }
    if !steps.param_int_in_range("upscale", "output_scale", settings.output_scale)
        || !(32..=2048).contains(&settings.tile_size)
        || settings.halo > 256
        || !steps.param_int_in_range("deflicker", "deflicker_window", settings.deflicker_window)
        || !(0..=51).contains(&settings.video_crf)
        || !(1..=100).contains(&settings.jpeg_quality)
        || !matches!(
            settings.video_target_resolution,
            0 | 256 | 512 | 720 | 1080 | 1440 | 2160
        )
    {
        return Err(AppError::Validation(
            "one or more numeric settings are out of range".into(),
        ));
    }
    Ok(())
}

/// A photo job with a target size needs an engine that lists the feature: an older one would
/// refuse the fields (and must not be sent a job it would run at the wrong size).
fn validate_target_size_engine(
    input: &StartBatchInput,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if input.task == "upscale"
        && input.target_size.is_some()
        && !engine.is_some_and(|engine| {
            engine
                .features
                .iter()
                .any(|f| f == crate::target_size::FEATURE)
        })
    {
        return Err(AppError::Validation(
            "This engine cannot make a photo an exact size. Update LocalSR or choose a size of 2× to 4×."
                .into(),
        ));
    }
    Ok(())
}

/// Faster or Finest needs an engine that lists the feature: an older one would refuse the
/// field, and running the job as Balanced would ignore the choice without a word.
fn validate_speed_mode_engine(
    input: &StartBatchInput,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if crate::speed_modes::engine_runs(input.speed_mode.as_deref(), engine) {
        return Ok(());
    }
    Err(AppError::Validation(
        "This engine cannot run Faster or Finest. Update LocalSR or choose Balanced in Speed."
            .into(),
    ))
}

fn validate_bit_depth_engine(
    input: &StartBatchInput,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    let has =
        |feature: &str| engine.is_some_and(|engine| engine.features.iter().any(|f| f == feature));
    if input.task != "video" && input.output_bit_depth == 16 && !has("image_16bit") {
        return Err(AppError::Validation(
            "This engine does not support 16-bit output. Update LocalSR or choose 8-bit output."
                .into(),
        ));
    }
    if input.task != "video" && input.output_format == "dng" && !has("image_dng") {
        return Err(AppError::Validation(
            "This engine cannot save DNG files. Update LocalSR or choose another format.".into(),
        ));
    }
    if input.task != "video" && input.output_format == "fits" && !has("image_fits") {
        return Err(AppError::Validation(
            "This engine cannot save FITS files. Update LocalSR or choose another format.".into(),
        ));
    }
    Ok(())
}

/// The step whose parameters the main model's stage carries (`primary_params`).
const PRIMARY_PARAMS_STEP: &str = "upscale";
/// The engine feature that runs photo bundles (Kandinsky ImageSR).
pub(crate) const PHOTO_BUNDLE_FEATURE: &str = "image_kandinsky_sr";
const STEP_AREAS_UNSUPPORTED: &str =
    "This engine cannot run a step on a painted area. Update LocalSR, or run the job again without the area.";
const PHOTO_BUNDLE_UNSUPPORTED: &str =
    "This engine cannot run Kandinsky ImageSR. Update LocalSR or choose another model.";
/// Kandinsky ImageSR's creativity (`steps.json`): it changes the picture, never the work.
pub(crate) const CREATIVITY_PARAM: &str = "creativity";

/// The main model's stage parameters are parameters of the `upscale` step, valid by the
/// registry's bounds. Which model may carry them is checked with the catalog at start.
fn validate_primary_params(
    params: Option<&serde_json::Map<String, serde_json::Value>>,
) -> AppResult<()> {
    let Some(params) = params else {
        return Ok(());
    };
    crate::steps::registry()
        .validate_stage_params(PRIMARY_PARAMS_STEP, Some(params))
        .map_err(AppError::Validation)?;
    if params.contains_key("output_scale") {
        return Err(AppError::Validation(
            "the output scale is a setting of its own, not a stage parameter".into(),
        ));
    }
    Ok(())
}

/// The main model's stage keeps the parameters its model declares (Kandinsky ImageSR's
/// creativity) and no others: the setting stays saved for when that model is chosen again,
/// and every other main model takes none.
fn keep_declared_primary_params(
    catalog: &crate::types::CatalogManifest,
    input: &mut StartBatchInput,
) {
    let declared = crate::catalog::photo_model(catalog, &input.model_id)
        .filter(|_| input.task == "upscale")
        .map(|bundle| bundle.parameters.as_slice())
        .unwrap_or_default();
    if let Some(params) = input.primary_params.as_mut() {
        params.retain(|name, _| declared.contains(name));
    }
    if input
        .primary_params
        .as_ref()
        .is_some_and(|params| params.is_empty())
    {
        input.primary_params = None;
    }
}

fn photo_bundle_feature(model: &crate::types::CatalogVideoModel) -> (&'static str, &'static str) {
    if model.engine_kind == crate::catalog::RECOVER_ENGINE_KIND {
        (
            crate::catalog::RECOVER_FEATURE,
            "This engine cannot run Recover. Update LocalSR or choose another model.",
        )
    } else if crate::catalog::is_flash(model) {
        (
            crate::catalog::FLASH_FEATURE,
            "This engine cannot run Kandinsky ImageSR 2.0 Flash. Update LocalSR or choose another model.",
        )
    } else if model.engine_kind == "vosr" {
        (
            "image_vosr",
            "This engine cannot run VOSR 2.0. Update LocalSR or choose another model.",
        )
    } else {
        (PHOTO_BUNDLE_FEATURE, PHOTO_BUNDLE_UNSUPPORTED)
    }
}

/// A photo bundle runs only on an engine that lists its feature.
fn validate_photo_bundle_engine(
    catalog: &crate::types::CatalogManifest,
    input: &StartBatchInput,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if let Some(model) = crate::catalog::photo_model(catalog, &input.model_id) {
        let (feature, message) = photo_bundle_feature(model);
        if !engine.is_some_and(|engine| engine.features.iter().any(|f| f == feature)) {
            return Err(AppError::Validation(message.into()));
        }
    }
    Ok(())
}

/// Engines without image_multi_fix run at most one fix; a longer plan would only fail in the
/// worker after it was queued.
fn validate_fix_engine(
    input: &StartBatchInput,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    let multi_fix_feature = crate::steps::registry().limits().multi_fix_feature.as_str();
    if input.fix_stages.len() > 1
        && !engine.is_some_and(|engine| {
            engine
                .features
                .iter()
                .any(|feature| feature == multi_fix_feature)
        })
    {
        return Err(AppError::Validation(
            "This engine runs one fix at a time. Update LocalSR to run several.".into(),
        ));
    }
    Ok(())
}

/// The parameter that mixes a fix with its input, and the engine feature that runs it.
pub(crate) const FIX_STRENGTH_PARAM: &str = "strength";
/// Low light's strength (`steps.json`): applied after the photo's analysis, so another value
/// costs no new run of the model, in the preview patch or in a job's time.
pub(crate) const LOWLIGHT_STRENGTH_PARAM: &str = "lowlight_strength";
const FIX_STRENGTH_FEATURE: &str = "fix_strength";
const FIX_STRENGTH_UNSUPPORTED: &str =
    "This engine cannot change a fix's strength. Update LocalSR.";

/// The fix's strength when it asks for less than the whole fix. An older engine would run
/// the whole fix and ignore the number, so it is refused before the job is queued.
pub(crate) fn fix_strength_below_full(stage: &crate::types::FixStageSelection) -> Option<f64> {
    stage
        .params
        .as_ref()
        .and_then(|params| params.get(FIX_STRENGTH_PARAM))
        .and_then(serde_json::Value::as_f64)
        .filter(|strength| *strength < 1.0)
}

fn validate_stage_params_engine(
    stages: &[crate::types::FixStageSelection],
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if stages
        .iter()
        .any(|stage| fix_strength_below_full(stage).is_some())
        && !engine.is_some_and(|engine| engine.features.iter().any(|f| f == FIX_STRENGTH_FEATURE))
    {
        return Err(AppError::Validation(FIX_STRENGTH_UNSUPPORTED.into()));
    }
    validate_stage_params_engine_for(
        stages
            .iter()
            .any(|stage| stage.params.is_some() || stage.mask_path.is_some()),
        engine,
    )
}

fn validate_stage_params_engine_for(
    uses_params_or_masks: bool,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if !uses_params_or_masks {
        return Ok(());
    }
    let feature = crate::steps::registry()
        .limits()
        .stage_params_feature
        .as_str();
    if !engine.is_some_and(|engine| engine.features.iter().any(|f| f == feature)) {
        return Err(AppError::Validation(
            "This engine does not support stage parameters or masks. Update LocalSR.".into(),
        ));
    }
    Ok(())
}

/// Each step stage is a known step, at most once, with registry-valid parameters and
/// mask, and (when `media` is given) one that runs on that media.
fn validate_step_stages(
    stages: &[crate::types::StepStageSelection],
    media: Option<&str>,
) -> AppResult<()> {
    let steps = crate::steps::registry();
    if stages.len() > steps.limits().max_step_stages {
        return Err(AppError::Validation("too many added steps".into()));
    }
    let mut seen = HashSet::new();
    for stage in stages {
        let step = steps
            .validate_step_stage(
                &stage.step,
                stage.params.as_ref(),
                stage.mask_path.as_deref(),
            )
            .map_err(AppError::Validation)?;
        if !seen.insert(stage.step.as_str()) {
            return Err(AppError::Validation(format!(
                "{} can run only once",
                step.label
            )));
        }
        if stage.model_id.as_ref().is_some_and(|id| id.len() > 64) {
            return Err(AppError::Validation(format!(
                "the model of {} is invalid",
                step.label
            )));
        }
        if !step.needs_model && stage.chosen_model().is_some() {
            return Err(AppError::Validation(format!(
                "{} runs without a model",
                step.label
            )));
        }
        if let Some(media) = media {
            if !step.media.iter().any(|candidate| candidate == media) {
                return Err(AppError::Validation(format!(
                    "{} does not run on {}",
                    step.label,
                    if media == "video" { "videos" } else { "photos" }
                )));
            }
            // As with a fix, settings may wait for a choice; a start may not.
            if step.needs_model && stage.chosen_model().is_none() {
                return Err(AppError::Validation(format!(
                    "Choose a model for {}.",
                    step.label
                )));
            }
        }
    }
    Ok(())
}

fn validate_step_stages_engine(
    stages: &[crate::types::StepStageSelection],
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    let steps = crate::steps::registry();
    let has =
        |feature: &str| engine.is_some_and(|engine| engine.features.iter().any(|f| f == feature));
    for stage in stages {
        let Some((step, _)) = steps.step_stage(&stage.step) else {
            return Err(AppError::Validation(format!(
                "unknown step '{}'",
                stage.step
            )));
        };
        if step
            .required_feature
            .as_deref()
            .is_some_and(|feature| !has(feature))
        {
            return Err(AppError::Validation(if step.dev_only {
                format!(
                    "{} is a development step. Start LocalSR with LOCALSR_DEV_STEPS=1 to run it.",
                    step.label
                )
            } else {
                format!("This engine cannot run {}. Update LocalSR.", step.label)
            }));
        }
    }
    validate_stage_params_engine_for(
        // The host adds the mask of a step that needs paint, so the engine needs the feature too.
        stages.iter().any(|stage| {
            stage.params.is_some()
                || stage.mask_path.is_some()
                || steps
                    .step(&stage.step)
                    .is_some_and(|step| step.requires_mask)
        }),
        engine,
    )
}

/// The worker opens a stage mask itself, so it must be a media file the user chose.
fn check_stage_masks_granted(input: &StartBatchInput, state: &AppState) -> AppResult<()> {
    let masks = input
        .fix_stages
        .iter()
        .filter_map(|stage| stage.mask_path.as_deref())
        .chain(
            input
                .step_stages
                .iter()
                .filter_map(|stage| stage.mask_path.as_deref()),
        );
    for mask in masks {
        state.grants.check_media_input(Path::new(mask))?;
    }
    Ok(())
}

fn validate_fix_selections(stages: &[crate::types::FixStageSelection]) -> AppResult<()> {
    let steps = crate::steps::registry();
    let mut fixes = HashSet::new();
    if stages.len() > steps.limits().max_fix_stages
        || stages.iter().any(|stage| {
            !steps.is_valid_fix_stage(&stage.fix)
                || !fixes.insert(&stage.fix)
                || stage.model_id.len() > 64
        })
    {
        return Err(AppError::Validation(
            "choose up to four different fixes: JPEG, noise, blur or colour".into(),
        ));
    }
    for stage in stages {
        steps
            .validate_stage_params(&stage.fix, stage.params.as_ref())
            .map_err(AppError::Validation)?;
        if let Some(mask) = stage.mask_path.as_deref() {
            if mask.trim().is_empty() || mask.contains('\0') {
                return Err(AppError::Validation("stage mask path is invalid".into()));
            }
            if !steps
                .step(&stage.fix)
                .is_some_and(|step| step.supports_mask)
            {
                return Err(AppError::Validation(format!(
                    "the {} stage does not support a mask",
                    stage.fix
                )));
            }
        }
    }
    Ok(())
}

/// The engine feature that plays added frames as slow motion.
const SLOW_MOTION_FEATURE: &str = "video_slow_motion";
const SLOW_MOTION_UNSUPPORTED: &str = "This engine cannot make slow motion. Update LocalSR.";

fn validate_slow_motion_engine(
    input: &StartBatchInput,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if input.video_slow_motion
        && !engine.is_some_and(|engine| engine.features.iter().any(|f| f == SLOW_MOTION_FEATURE))
    {
        return Err(AppError::Validation(SLOW_MOTION_UNSUPPORTED.into()));
    }
    Ok(())
}

/// Frame interpolation targets and orders the worker accepts.
fn interpolation_choice_is_valid(target: &str, order: &str) -> bool {
    let steps = crate::steps::registry();
    steps.param_has_choice("interpolate", "interpolation", target)
        && steps.param_has_choice("interpolate", "interpolation_order", order)
}

fn validate_start_input(input: &StartBatchInput, external_codecs: bool) -> AppResult<()> {
    let settings = UiSettings {
        interface_scale: 100,
        batch_mode: input.batch_mode,
        task: input.task.clone(),
        video_task: input.video_task.clone(),
        selected_model_id: input.model_id.clone(),
        selected_video_model_id: input.video_model_id.clone(),
        fix_stages: input.fix_stages.clone(),
        step_stages: input.step_stages.clone(),
        primary_params: input.primary_params.clone(),
        custom_model_path: input.custom_model_path.clone(),
        output_scale: input.output_scale,
        target_size: input.target_size.clone(),
        output_directory: input.output_directory.clone(),
        output_format: input.output_format.clone(),
        output_bit_depth: input.output_bit_depth,
        photo_bit_depth: input
            .photo_bit_depth
            .clone()
            .unwrap_or_else(|| "auto".into()),
        fits_stretch: if input.fits_stretch.is_empty() {
            "auto".into()
        } else {
            input.fits_stretch.clone()
        },
        preserve_metadata: input.preserve_metadata,
        jpeg_quality: input.jpeg_quality,
        device_id: input.device.clone(),
        automatic_device: input.automatic_device,
        tile_size: input.tile_size,
        halo: input.halo,
        precision: input.precision.clone(),
        safe_memory: input.safe_memory,
        deflicker: input.deflicker,
        deflicker_window: input.deflicker_window,
        video_container: input.video_container.clone(),
        video_codec: input.video_codec.clone(),
        video_bit_depth: input.video_bit_depth,
        video_av1_film_grain: input.video_av1_film_grain,
        external_ffmpeg_path: input.external_ffmpeg_path.clone(),
        video_hdr_mode: input.video_hdr_mode.clone(),
        video_target_resolution: input.video_target_resolution,
        video_low_memory: input.video_low_memory,
        video_crf: input.video_crf,
        neural_engine: input.neural_engine,
        speed_mode: input.speed_mode.clone(),
        enable_live_preview: input.enable_live_preview,
        allow_unsafe_pickle_model: input.allow_unsafe_pickle_model,
        video_interpolation: input.video_interpolation.clone(),
        video_interpolation_order: input.video_interpolation_order.clone(),
        video_slow_motion: input.video_slow_motion,
        video_clean_audio: input.video_clean_audio,
        video_audio_model: input.video_audio_model.clone(),
        ..UiSettings::default()
    };
    validate_settings(&settings)?;
    if !input.step_stages.is_empty() {
        let temporal = input.task == "video" && input.video_model_id != "frame_by_frame";
        let Some(media) = crate::job_plan::step_stage_media(&input.task, temporal) else {
            return Err(AppError::Validation(
                "Added steps run on photos and with the Frame-by-frame video engine.".into(),
            ));
        };
        validate_step_stages(&input.step_stages, Some(media))?;
    }
    if input.task == "video"
        && input.video_task == "denoise"
        && input.video_model_id != "frame_by_frame"
    {
        return Err(AppError::Validation(
            "Restore uses the Frame-by-frame video engine with 1× restoration models.".into(),
        ));
    }
    if input.task == "video"
        && input.video_interpolation != "off"
        && input.video_model_id != "frame_by_frame"
    {
        return Err(AppError::Validation(
            "Frame interpolation works with the Frame-by-frame video engine in this version. Choose Per frame or turn interpolation off.".into(),
        ));
    }
    if input.video_slow_motion
        && (input.task != "video" || !matches!(input.video_interpolation.as_str(), "x2" | "x4"))
    {
        return Err(AppError::Validation(
            "Slow motion needs 2× or 4× added frames.".into(),
        ));
    }
    if input.task == "video"
        && matches!(input.video_codec.as_str(), "h264" | "hevc")
        && input.external_ffmpeg_path.trim().is_empty()
        && !external_codecs
    {
        return Err(AppError::Validation(
            "H.264 and HEVC export use the codecs of this system or an FFmpeg installed on this computer. Install FFmpeg and select it under Settings → Storage, or choose AV1, VP9 or FFV1.".into(),
        ));
    }
    if input.media_ids.is_empty() || input.media_ids.len() > MAX_MEDIA_ITEMS {
        return Err(AppError::Validation("invalid batch size".into()));
    }
    if no_restore_model(input) && !has_work_at_1x(input) {
        return Err(AppError::Validation(if input.task == "video" {
            "Nothing to run. Pick what to fix, or turn on De-flicker, Frames or Clean up audio."
                .into()
        } else {
            "Nothing to run. Pick what to fix, or choose a larger size.".into()
        }));
    }
    if upscale_skips_sr(input) && !has_work_at_1x(input) {
        return Err(AppError::Validation(
            "Nothing to run at 1×. Turn on Restore first, a video option or audio cleanup, or choose 2× or higher.".into(),
        ));
    }
    Ok(())
}

/// True when Restore has no fix selected and runs only added steps or video/audio options.
fn no_restore_model(input: &StartBatchInput) -> bool {
    (input.task == "denoise" || (input.task == "video" && input.video_task == "denoise"))
        && input.fix_stages.is_empty()
        && input.model_id.is_empty()
}

/// True when the Upscale task is set to 1× and therefore runs no upscaling model.
fn upscale_skips_sr(input: &StartBatchInput) -> bool {
    let restoring =
        input.task == "denoise" || (input.task == "video" && input.video_task == "denoise");
    if restoring {
        return false;
    }
    match input.task.as_str() {
        // Kandinsky ImageSR has a mode of its own at the same size.
        "upscale" => {
            // A target size is resolved per photo by the engine (and by
            // `target_needs_no_model` for the model, which needs the photos' sizes).
            input.target_size.is_none()
                && input.output_scale == 1
                && !crate::catalog::photo_model_runs_at_1x(&input.model_id)
        }
        "video" => {
            let temporal = input.video_model_id != "frame_by_frame";
            if temporal && input.video_target_resolution > 0 {
                return false;
            }
            input.output_scale == 1
        }
        _ => false,
    }
}

fn has_work_at_1x(input: &StartBatchInput) -> bool {
    let temporal = input.task == "video" && input.video_model_id != "frame_by_frame";
    if !temporal && (!input.fix_stages.is_empty() || !input.step_stages.is_empty()) {
        return true;
    }
    if input.task == "video" {
        if input.video_clean_audio {
            return true;
        }
        if !temporal && (input.deflicker || input.video_interpolation != "off") {
            return true;
        }
    }
    false
}

#[derive(Clone)]
enum ModelSelection {
    Image {
        model_id: String,
        path: String,
        approved_checkpoint_sha256: Option<String>,
        preprocess: Vec<ResolvedImageStage>,
        step_models: Vec<ResolvedStepModel>,
        native_scale: u32,
        skip_upscale: bool,
        interpolation: Option<ResolvedBundle>,
        audio_denoise: Option<ResolvedBundle>,
    },
    Temporal {
        model_id: String,
        engine_kind: String,
        bundle_dir: String,
        temporal_window: u32,
        temporal_overlap: u32,
        audio_denoise: Option<ResolvedBundle>,
    },
}

fn validate_checkpoint_engine(
    selection: &ModelSelection,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<()> {
    if matches!(
        selection,
        ModelSelection::Image {
            approved_checkpoint_sha256: Some(_),
            ..
        }
    ) && !engine.is_some_and(|engine| {
        engine
            .features
            .iter()
            .any(|feature| feature == "checkpoint_sha256_consent")
    }) {
        return Err(AppError::Validation(
            "Update the inference engine before using this pickle-based checkpoint.".into(),
        ));
    }
    Ok(())
}

/// A downloaded multi-file bundle used by an optional video pipeline stage.
#[derive(Clone)]
struct ResolvedBundle {
    model_id: String,
    bundle_dir: String,
}

#[derive(Clone)]
struct ResolvedImageStage {
    kind: &'static str,
    fix: String,
    model_id: String,
    path: String,
    params: Option<serde_json::Map<String, serde_json::Value>>,
    mask_path: Option<String>,
}

/// The catalog model a step stage runs, resolved as a fix's is (`installed_stage_model`).
#[derive(Clone, Debug, PartialEq)]
struct ResolvedStepModel {
    step: String,
    model_id: String,
    path: String,
}

/// A catalog model a fix or a step stage runs: known, fit for it and installed. Like the
/// main model, it travels as a catalog path; the worker checks the file against the
/// catalog's SHA-256 before it reads it.
fn coming_soon_name_for_id(
    catalog: &crate::types::CatalogManifest,
    edit_entries: &[crate::editing::EditModel],
    model_id: &str,
) -> Option<String> {
    if model_id.is_empty() {
        return None;
    }
    catalog
        .models
        .iter()
        .chain(&catalog.step_downloads)
        .find(|model| model.is_coming_soon() && model.model_id == model_id)
        .map(|model| model.name.clone())
        .or_else(|| {
            crate::catalog::bundles(catalog)
                .find(|model| model.is_coming_soon() && model.model_id == model_id)
                .map(|model| model.name.clone())
        })
        .or_else(|| {
            edit_entries
                .iter()
                .find(|model| model.is_coming_soon() && model.model_id == model_id)
                .map(|model| model.name.clone())
        })
}

fn refuse_if_coming_soon(
    catalog: &crate::types::CatalogManifest,
    edit_entries: &[crate::editing::EditModel],
    model_id: &str,
) -> AppResult<()> {
    if let Some(name) = coming_soon_name_for_id(catalog, edit_entries, model_id) {
        return Err(AppError::Validation(
            crate::types::coming_soon_error_message(&name),
        ));
    }
    Ok(())
}

fn installed_stage_model<'a>(
    catalog: &'a crate::types::CatalogManifest,
    model_id: &str,
    what: &str,
    fits: impl FnOnce(&CatalogModel) -> bool,
    misfit: String,
    missing: Option<&mut Vec<String>>,
) -> AppResult<(&'a CatalogModel, String)> {
    let model = catalog
        .models
        .iter()
        .find(|model| model.model_id == model_id)
        .ok_or_else(|| AppError::Validation(format!("choose a model for {what}")))?;
    if model.is_coming_soon() {
        return Err(AppError::Validation(
            crate::types::coming_soon_error_message(&model.name),
        ));
    }
    if !fits(model) {
        return Err(AppError::Validation(misfit));
    }
    match model.installed_path.as_deref() {
        Some(path) if model.installed && !path.is_empty() => Ok((model, path.to_owned())),
        // The preview patch runs the steps before a missing model and names it.
        _ => match missing {
            Some(missing) => {
                missing.push(model.model_id.clone());
                Ok((model, String::new()))
            }
            None => Err(AppError::Validation(format!(
                "download and verify the model for {what} first"
            ))),
        },
    }
}

/// The step model a native-bundle step's entry names (Reflections' size) and the folder its
/// files are installed in. An entry that names no step model of the step is refused; one that
/// is not installed refuses the start, or with `missing` is recorded there (the preview patch).
fn installed_step_bundle(
    model_root: &Path,
    step: &crate::steps::StepDefinition,
    model_id: &str,
    missing: Option<&mut Vec<String>>,
) -> AppResult<(String, String)> {
    let models = crate::editing::step_models_in(model_root)?;
    if let Some(soon) = models
        .iter()
        .find(|model| model.is_coming_soon() && model.model_id == model_id)
    {
        return Err(AppError::Validation(
            crate::types::coming_soon_error_message(&soon.name),
        ));
    }
    let model = crate::editing::step_model(
        &models,
        step.model_task.as_deref().unwrap_or_default(),
        model_id,
    )
    .ok_or_else(|| {
        AppError::Validation(format!("{} must use one of its own models", step.label))
    })?;
    if model.installed {
        let folder = model_root.join(&model.family);
        return Ok((
            model.model_id.clone(),
            folder.to_string_lossy().into_owned(),
        ));
    }
    match missing {
        Some(missing) => {
            missing.push(model.model_id.clone());
            Ok((model.model_id.clone(), String::new()))
        }
        None => Err(AppError::Validation(REQUIRED_MODELS_MISSING.into())),
    }
}

/// What a start that cannot run says while a model it needs is not installed (the window's
/// own text for the same state).
const REQUIRED_MODELS_MISSING: &str = "Choose or download the required models before starting.";

/// Remove objects (`core/remove_objects.py`).
pub(crate) const REMOVE_STEP: &str = "remove";
/// The editing catalog's task of the generative fill bundles, and the engine's feature for them.
pub(crate) const REMOVE_BUNDLE_TASK: &str = "remove";
pub(crate) const REMOVE_GENERATIVE_FEATURE: &str = "image_remove_objects_generative";
/// The catalog's inpainting model (MI-GAN), which a GAN removal stage names.
pub(crate) const INPAINT_MODEL_ID: &str = "migan";

/// The model a Remove objects stage carries, by its `remove_method`.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum RemovalModel {
    /// Classic: no model.
    None,
    /// GAN: MI-GAN, as Dust & scratches takes it (`optional_step_model`).
    Gan,
    /// Generative: the installed fill bundle's id and folder.
    Generative(String, String),
}

/// The removal method a selection asks for (`auto` when it names none).
fn removal_method(selection: &crate::types::StepStageSelection) -> &str {
    selection
        .params
        .as_ref()
        .and_then(|params| params.get("remove_method"))
        .and_then(Value::as_str)
        .unwrap_or("auto")
}

/// The generative fill bundles of the editing catalog with their install state, in catalog
/// order.
fn removal_bundles(model_root: &Path) -> AppResult<Vec<crate::editing::EditModel>> {
    Ok(crate::editing::step_models_in(model_root)?
        .into_iter()
        .filter(|model| model.task.as_deref() == Some(REMOVE_BUNDLE_TASK))
        .collect())
}

/// What a Remove objects stage carries. Classic carries nothing. Generative needs the engine's
/// generative feature and an installed fill bundle (the first installed one of the catalog's);
/// without one it is refused, or with `missing` the catalog's first bundle is recorded there.
/// Auto takes an installed bundle when the engine can run it (it never downloads one) and
/// otherwise MI-GAN, as GAN does.
pub(crate) fn removal_model(
    model_root: &Path,
    features: &[String],
    selection: &crate::types::StepStageSelection,
    remove_generative: Option<crate::types::RemoveGenerativeLimit>,
    missing: Option<&mut Vec<String>>,
) -> AppResult<RemovalModel> {
    let method = removal_method(selection);
    if method == "classic" {
        return Ok(RemovalModel::None);
    }
    if method == "gan" {
        return Ok(RemovalModel::Gan);
    }
    if let Some(over) = remove_generative {
        if method == "generative" {
            let share = (over.share * 100.0).ceil() as u32;
            let limit = (over.limit * 100.0).floor() as u32;
            return Err(AppError::Validation(format!(
                "One painted object covers {share}% of the photo. Generative fills up to {limit}%; above that it tends to invent something new. Paint less, or use MI-GAN."
            )));
        }
        // Automatic never picks the generative bundle above the limit (C12 / W-15).
        return Ok(RemovalModel::Gan);
    }
    let can_run = features
        .iter()
        .any(|feature| feature == REMOVE_GENERATIVE_FEATURE);
    let bundles = removal_bundles(model_root)?;
    let installed = bundles.iter().find(|model| model.installed);
    if let (true, Some(model)) = (can_run, installed) {
        let folder = model_root.join(&model.family);
        return Ok(RemovalModel::Generative(
            model.model_id.clone(),
            folder.to_string_lossy().into_owned(),
        ));
    }
    if method != "generative" {
        return Ok(RemovalModel::Gan);
    }
    if !can_run {
        return Err(AppError::Validation(
            "This engine cannot run the generative fill. Choose Classic or MI-GAN.".into(),
        ));
    }
    match (missing, bundles.first()) {
        (Some(missing), Some(model)) => {
            missing.push(model.model_id.clone());
            Ok(RemovalModel::None)
        }
        _ => Err(AppError::Validation(
            "Download the generative fill model in the model library first.".into(),
        )),
    }
}

/// The models the steps of one photo's input use without needing them (Dust & scratches fills
/// wider marks with MI-GAN): one per such step that has paint (`mask_path`, so the photo is
/// painted), when the engine lists the step's `_model` feature and the catalog has a model for
/// it. They are resolved here, at send time, from the installed catalog entry. A model that is
/// not installed refuses the photo, or with `missing` is recorded there (the preview patch and the
/// time estimate, which never run it).
fn optional_step_models(
    catalog: &crate::types::CatalogManifest,
    model_root: &Path,
    features: &[String],
    input: &StartBatchInput,
    missing: Option<&mut Vec<String>>,
) -> AppResult<Vec<ResolvedStepModel>> {
    optional_step_models_for_media(catalog, model_root, features, input, None, missing)
}

fn optional_step_models_for_media(
    catalog: &crate::types::CatalogManifest,
    model_root: &Path,
    features: &[String],
    input: &StartBatchInput,
    media: Option<&crate::types::MediaItem>,
    mut missing: Option<&mut Vec<String>>,
) -> AppResult<Vec<ResolvedStepModel>> {
    let steps = crate::steps::registry();
    let mut models = Vec::new();
    for selection in input
        .step_stages
        .iter()
        .filter(|selection| selection.mask_path.is_some())
    {
        let Some((step, _)) = steps.step_stage(&selection.step) else {
            continue;
        };
        if step.id == REMOVE_STEP {
            match removal_model(
                model_root,
                features,
                selection,
                media.and_then(|item| item.remove_generative),
                missing.as_deref_mut(),
            )? {
                RemovalModel::Generative(model_id, path) => {
                    models.push(ResolvedStepModel {
                        step: step.id.clone(),
                        model_id,
                        path,
                    });
                    continue;
                }
                RemovalModel::None => continue,
                RemovalModel::Gan => {}
            }
        }
        let Some(model) = crate::job_plan::optional_step_model(catalog, step, features) else {
            continue;
        };
        let path = match model.installed_path.as_deref() {
            Some(path) if model.installed && !path.is_empty() => path.to_owned(),
            _ => match missing.as_deref_mut() {
                Some(missing) => {
                    missing.push(model.model_id.clone());
                    String::new()
                }
                None => return Err(AppError::Validation(REQUIRED_MODELS_MISSING.into())),
            },
        };
        models.push(ResolvedStepModel {
            step: step.id.clone(),
            model_id: model.model_id.clone(),
            path,
        });
    }
    Ok(models)
}

/// The engine's features, for `optional_step_models`.
fn engine_features(state: &AppState) -> AppResult<Vec<String>> {
    Ok(lock(&state.engine)?
        .as_ref()
        .map(|engine| engine.features.clone())
        .unwrap_or_default())
}

/// `selection` with the models a photo's own steps add (`optional_step_models`).
fn selection_with_step_models(
    selection: &ModelSelection,
    extra: Vec<ResolvedStepModel>,
) -> ModelSelection {
    let mut selection = selection.clone();
    if let ModelSelection::Image { step_models, .. } = &mut selection {
        step_models.extend(extra);
    }
    selection
}

/// A target size that no selected photo needs enlarged for: they are only resized, so no
/// upscaling model is required (the engine decides the same per photo from the same pixels).
fn target_needs_no_model(state: &AppState, input: &StartBatchInput) -> AppResult<bool> {
    let Some(target) = input
        .target_size
        .as_ref()
        .filter(|_| input.task == "upscale")
    else {
        return Ok(false);
    };
    let target = target.to_box().map_err(AppError::Validation)?;
    if input.media_ids.is_empty() {
        return Ok(false);
    }
    let database = lock(&state.database)?;
    for id in &input.media_ids {
        let Some(item) = database.get_media(id)? else {
            return Ok(false);
        };
        if !target
            .plan(item.width, item.height)
            .is_ok_and(|plan| plan.resample_only)
        {
            return Ok(false);
        }
    }
    Ok(true)
}

fn resolve_model_selection(state: &AppState, input: &StartBatchInput) -> AppResult<ModelSelection> {
    resolve_model_selection_with(state, input, None)
}

/// With `missing`, a catalog model that is not installed is recorded there instead of
/// refusing the plan (the preview patch shows the steps before it).
fn resolve_model_selection_with(
    state: &AppState,
    input: &StartBatchInput,
    mut missing: Option<&mut Vec<String>>,
) -> AppResult<ModelSelection> {
    validate_fix_selections(&input.fix_stages)?;
    let restoring =
        input.task == "denoise" || (input.task == "video" && input.video_task == "denoise");
    if !input.fix_stages.is_empty()
        && (!matches!(input.task.as_str(), "upscale" | "denoise" | "video")
            || (input.task == "video" && input.video_model_id != "frame_by_frame"))
    {
        return Err(AppError::Validation(
            "fixes run only before an upscale or restore".into(),
        ));
    }
    let features = engine_features(state)?;
    let target_skips_model = target_needs_no_model(state, input)?;
    let catalog = lock(&state.catalog)?;
    if input.task == "video" && input.video_model_id != "frame_by_frame" {
        if let Some(soon) = catalog
            .video_models
            .iter()
            .find(|model| model.is_coming_soon() && model.model_id == input.video_model_id)
        {
            return Err(AppError::Validation(
                crate::types::coming_soon_error_message(&soon.name),
            ));
        }
    } else if input.model_id != "__custom__" && !input.model_id.is_empty() {
        if let Some(name) = catalog
            .models
            .iter()
            .find(|model| model.is_coming_soon() && model.model_id == input.model_id)
            .map(|model| model.name.as_str())
            .or_else(|| {
                catalog
                    .photo_models
                    .iter()
                    .find(|model| model.is_coming_soon() && model.model_id == input.model_id)
                    .map(|model| model.name.as_str())
            })
        {
            return Err(AppError::Validation(
                crate::types::coming_soon_error_message(name),
            ));
        }
    }
    if input.task == "video" && input.video_clean_audio && !input.video_audio_model.is_empty() {
        if let Some(soon) = catalog
            .audio_models
            .iter()
            .find(|model| model.is_coming_soon() && model.model_id == input.video_audio_model)
        {
            return Err(AppError::Validation(
                crate::types::coming_soon_error_message(&soon.name),
            ));
        }
    }
    for selection in &input.fix_stages {
        if let Some(soon) = catalog
            .models
            .iter()
            .find(|model| model.is_coming_soon() && model.model_id == selection.model_id)
        {
            return Err(AppError::Validation(
                crate::types::coming_soon_error_message(&soon.name),
            ));
        }
    }
    for selection in &input.step_stages {
        if let Some(id) = selection.chosen_model() {
            if let Some(name) = catalog
                .models
                .iter()
                .find(|model| model.is_coming_soon() && model.model_id == id)
                .map(|model| model.name.clone())
                .or_else(|| {
                    crate::editing::step_models_in(&state.model_root())
                        .ok()
                        .and_then(|models| {
                            models
                                .into_iter()
                                .find(|model| model.is_coming_soon() && model.model_id == id)
                                .map(|model| model.name)
                        })
                })
            {
                return Err(AppError::Validation(
                    crate::types::coming_soon_error_message(&name),
                ));
            }
        }
    }
    let skip_upscale = upscale_skips_sr(input) || no_restore_model(input) || target_skips_model;
    if input.task == "video" && input.video_model_id != "frame_by_frame" && !skip_upscale {
        if input.video_task == "denoise" {
            return Err(AppError::Validation(
                "Restore uses the Frame-by-frame video engine with 1× restoration models.".into(),
            ));
        }
        let model = catalog
            .video_models
            .iter()
            .find(|model| model.model_id == input.video_model_id)
            .ok_or_else(|| AppError::Validation("unknown temporal video model".into()))?;
        if !model.installed {
            if let Some(missing) = missing.as_deref_mut() {
                missing.push(model.model_id.clone());
            } else {
                return Err(AppError::Validation(
                    "download and verify the video model first".into(),
                ));
            }
        }
        return Ok(ModelSelection::Temporal {
            model_id: model.model_id.clone(),
            engine_kind: model.engine_kind.clone(),
            bundle_dir: model.installed_path.clone().unwrap_or_default(),
            temporal_window: model.temporal_window,
            temporal_overlap: model.temporal_overlap,
            audio_denoise: resolve_audio_denoise(&catalog, input)?,
        });
    }

    let mut approved_checkpoint_sha256 = None;
    let (path, selected_model) = if skip_upscale {
        // At 1×, the upscaling model is never loaded or required.
        (String::new(), None)
    } else if input.model_id == "__custom__" {
        state
            .grants
            .check_model_file(Path::new(&input.custom_model_path))?;
        let path = fs::canonicalize(&input.custom_model_path)
            .map_err(|_| AppError::Validation("custom checkpoint is unavailable".into()))?;
        state.grants.check_model_file(&path)?;
        if !path.is_file() {
            return Err(AppError::Validation(
                "custom checkpoint is not a file".into(),
            ));
        }
        let extension = extension(&path).unwrap_or_default();
        if extension != "safetensors" {
            ensure_checkpoint_approval_allowed(&crate::types::BuildInfo::current())?;
        }
        if extension != "safetensors" && input.allow_unsafe_pickle_model {
            let digest = catalog::sha256_file(&path)?;
            if checkpoint_approved(state, &digest)? {
                approved_checkpoint_sha256 = Some(digest);
            }
        }
        if extension != "safetensors" && approved_checkpoint_sha256.is_none() {
            return Err(AppError::Validation(
                "pickle-based checkpoints require the explicit unsafe checkpoint confirmation"
                    .into(),
            ));
        }
        if !matches!(extension.as_str(), "safetensors" | "pth" | "pt" | "ckpt") {
            return Err(AppError::Validation(
                "unsupported custom checkpoint format".into(),
            ));
        }
        (path.to_string_lossy().into_owned(), None)
    } else if let Some(bundle) = crate::catalog::photo_model(&catalog, &input.model_id) {
        // Kandinsky ImageSR: a bundle directory, resolved from the installed catalog entry.
        if restoring || input.task != "upscale" {
            return Err(AppError::Validation(format!(
                "{} runs in Upscale on photos",
                bundle.name.split(" — ").next().unwrap_or(&bundle.name)
            )));
        }
        let largest = bundle.scales.iter().copied().max().unwrap_or(1);
        if crate::job_plan::exceeds_model_scale(
            &input.task,
            restoring,
            input.target_size.is_some(),
            input.output_scale,
            largest,
        ) {
            return Err(AppError::Validation(format!(
                "the selected model supports output scales up to {largest}×"
            )));
        }
        let path = match bundle.installed_path.as_deref() {
            Some(path) if bundle.installed && !path.is_empty() => path.to_owned(),
            _ => {
                let Some(missing) = missing.as_deref_mut() else {
                    return Err(AppError::Validation(
                        "download and verify the selected model first".into(),
                    ));
                };
                missing.push(bundle.model_id.clone());
                String::new()
            }
        };
        (path, None)
    } else {
        let model = catalog
            .models
            .iter()
            .find(|model| model.model_id == input.model_id)
            .ok_or_else(|| AppError::Validation("unknown image model".into()))?;
        validate_model_for_task(model, if restoring { "denoise" } else { &input.task })?;
        if crate::job_plan::exceeds_model_scale(
            &input.task,
            restoring,
            input.target_size.is_some(),
            input.output_scale,
            model.native_scale,
        ) {
            return Err(AppError::Validation(format!(
                "the selected model supports output scales up to {}×",
                model.native_scale
            )));
        }
        if !model.installed {
            let Some(missing) = missing.as_deref_mut() else {
                return Err(AppError::Validation(
                    "download and verify the selected model first".into(),
                ));
            };
            missing.push(model.model_id.clone());
        }
        (
            model.installed_path.clone().unwrap_or_default(),
            Some(model),
        )
    };

    let steps = crate::steps::registry();
    let mut preprocess = Vec::with_capacity(input.fix_stages.len());
    for selection in &input.fix_stages {
        let (model, path) = installed_stage_model(
            &catalog,
            &selection.model_id,
            &format!("the {} fix", selection.fix),
            |model| {
                model.native_scale == 1
                    && !model
                        .purposes
                        .iter()
                        .any(|purpose| purpose == "face" || purpose == "background")
                    && model.fixes.contains(&selection.fix)
            },
            format!(
                "the {} fix must use a 1× restoration model that fixes it",
                selection.fix
            ),
            missing.as_deref_mut(),
        )?;
        preprocess.push(ResolvedImageStage {
            // As the plan card names it (plan.ts resolvePlan).
            kind: steps.fix_stage_kind(&model.stage, &selection.fix),
            fix: selection.fix.clone(),
            model_id: model.model_id.clone(),
            path,
            params: selection.params.clone(),
            mask_path: selection.mask_path.clone(),
        });
    }
    let mut step_models = Vec::new();
    for selection in &input.step_stages {
        let Some((step, _)) = steps
            .step_stage(&selection.step)
            .filter(|(step, _)| step.needs_model)
        else {
            continue;
        };
        if step.native_bundle {
            // The bundle's folder, as an edit sends its bundle; the engine checks each file.
            let (model_id, path) = installed_step_bundle(
                &state.model_root(),
                step,
                selection.chosen_model().unwrap_or_default(),
                missing.as_deref_mut(),
            )?;
            step_models.push(ResolvedStepModel {
                step: step.id.clone(),
                model_id,
                path,
            });
            continue;
        }
        let (model, path) = installed_stage_model(
            &catalog,
            selection.chosen_model().unwrap_or_default(),
            &step.label,
            |model| crate::job_plan::serves_step(model, step),
            format!("{} must use one of its own models", step.label),
            missing.as_deref_mut(),
        )?;
        step_models.push(ResolvedStepModel {
            step: step.id.clone(),
            model_id: model.model_id.clone(),
            path,
        });
    }
    // The preview patch resolves one photo's input, which carries its mask.
    step_models.extend(optional_step_models(
        &catalog,
        &state.model_root(),
        &features,
        input,
        missing,
    )?);
    if restoring && !preprocess.is_empty() {
        if preprocess
            .last()
            .is_none_or(|stage| stage.model_id != input.model_id)
        {
            // Restore's model is its last fix; the fixes before it run first.
            return Err(AppError::Validation(
                "Restore must use the last fix as its model.".into(),
            ));
        }
        preprocess.pop();
    }
    let temporal_at_1x =
        skip_upscale && input.task == "video" && input.video_model_id != "frame_by_frame";
    Ok(ModelSelection::Image {
        model_id: if skip_upscale {
            String::new()
        } else {
            input.model_id.clone()
        },
        path,
        approved_checkpoint_sha256,
        preprocess,
        step_models,
        native_scale: if skip_upscale {
            1
        } else {
            selected_model
                .map(|model| model.native_scale)
                .unwrap_or(input.output_scale)
        },
        skip_upscale,
        interpolation: if temporal_at_1x {
            None
        } else {
            resolve_interpolation(&catalog, input)?
        },
        audio_denoise: resolve_audio_denoise(&catalog, input)?,
    })
}

fn resolve_interpolation(
    catalog: &crate::types::CatalogManifest,
    input: &StartBatchInput,
) -> AppResult<Option<ResolvedBundle>> {
    if input.task != "video" || input.video_interpolation == "off" {
        return Ok(None);
    }
    let model = catalog
        .interpolation_models
        .iter()
        .find(|model| !model.is_coming_soon())
        .ok_or_else(|| {
            AppError::Validation("this build has no frame interpolation model".into())
        })?;
    if !model.installed {
        return Err(AppError::Validation(
            "download the frame interpolation model first".into(),
        ));
    }
    Ok(Some(ResolvedBundle {
        model_id: model.model_id.clone(),
        bundle_dir: model.installed_path.clone().unwrap_or_default(),
    }))
}

fn resolve_audio_denoise(
    catalog: &crate::types::CatalogManifest,
    input: &StartBatchInput,
) -> AppResult<Option<ResolvedBundle>> {
    if input.task != "video" || !input.video_clean_audio {
        return Ok(None);
    }
    let model = (!input.video_audio_model.is_empty())
        .then(|| {
            catalog
                .audio_models
                .iter()
                .find(|model| !model.is_coming_soon() && model.model_id == input.video_audio_model)
        })
        .flatten()
        .or_else(|| {
            catalog
                .audio_models
                .iter()
                .find(|model| !model.is_coming_soon())
        })
        .ok_or_else(|| AppError::Validation("this build has no audio cleanup model".into()))?;
    if !model.installed {
        return Err(AppError::Validation(
            "download the audio cleanup model first".into(),
        ));
    }
    Ok(Some(ResolvedBundle {
        model_id: model.model_id.clone(),
        bundle_dir: model.installed_path.clone().unwrap_or_default(),
    }))
}

fn validate_model_for_task(model: &CatalogModel, task: &str) -> AppResult<()> {
    if model.purposes.iter().any(|purpose| purpose == "background") {
        return Err(AppError::Validation(
            "background removal checkpoints cannot be used as the primary model".into(),
        ));
    }
    if model.purposes.iter().any(|purpose| purpose == "inpaint") {
        return Err(AppError::Validation(
            "the Dust & scratches model cannot be used as the primary model".into(),
        ));
    }
    if model.purposes.iter().any(|purpose| purpose == "lowlight") {
        return Err(AppError::Validation(
            "the Low light model cannot be used as the primary model".into(),
        ));
    }
    if model.purposes.iter().any(|purpose| purpose == "rawdenoise") {
        return Err(AppError::Validation(
            "the RAW denoise models cannot be used as the primary model".into(),
        ));
    }
    if model.purposes.iter().any(|purpose| purpose == "face") {
        return Err(AppError::Validation(
            "face checkpoints cannot be used as the primary model".into(),
        ));
    }
    if model
        .purposes
        .iter()
        .any(|purpose| purpose == "face_recovery")
    {
        return Err(AppError::Validation(
            "the Faces model cannot be used as the primary model".into(),
        ));
    }
    if model.purposes.iter().any(|purpose| purpose == "diagnosis") {
        return Err(AppError::Validation(
            "the Photo Check model cannot be used as the primary model".into(),
        ));
    }
    match task {
        "upscale" | "video" if model.native_scale <= 1 => Err(AppError::Validation(
            "choose an upscaling model for this task".into(),
        )),
        "denoise" if model.native_scale != 1 => Err(AppError::Validation(
            "choose a restoration or denoising model for this task".into(),
        )),
        _ => Ok(()),
    }
}

#[cfg(test)]
fn build_job_message(
    job_id: &str,
    media: &crate::types::MediaItem,
    output: &Path,
    scratch_directory: &Path,
    input: &StartBatchInput,
    selection: &ModelSelection,
) -> AppResult<Value> {
    build_job_message_for_engine(
        job_id,
        media,
        output,
        scratch_directory,
        input,
        selection,
        None,
    )
}

/// Whether any cleanup step (`BeforeFixes`) runs in the native editing runtime and therefore
/// releases every loaded model before the upscaler (`release_for_native_runtime` in `image_job.py`).
fn cleanup_uses_native_runtime(
    state: &AppState,
    features: &[String],
    step_stages: &[crate::types::StepStageSelection],
) -> bool {
    let steps = crate::steps::registry();
    step_stages.iter().any(|selection| {
        let Some((step, crate::steps::StepPlacement::BeforeFixes)) =
            steps.step_stage(&selection.step)
        else {
            return false;
        };
        if step.native_bundle {
            return true;
        }
        step.id == REMOVE_STEP
            && !matches!(
                removal_model(&state.model_root(), features, selection, None, None),
                Ok(RemovalModel::None | RemovalModel::Gan)
            )
    })
}

/// The settings a photo job started now would run with, when a prepare can help it, from the
/// checks that read nothing but the settings and the engine: None for an engine without the
/// feature, a video or edit task, safe-memory mode (the engine then loads one model at a time
/// and keeps nothing it does not need), a recipe with a fix (the fix runs alone first: the
/// job releases every other model before it, image_job.py), a cleanup step that releases every
/// model for the native editing runtime, Kandinsky ImageSR (a bundle the engine loads its own
/// way), or a device Start would refuse. The device is the one the job runs on
/// (`resolve_device`, with its fallback to the CPU).
fn prepare_input(state: &AppState) -> AppResult<Option<(StartBatchInput, Vec<String>)>> {
    let features = match lock(&state.engine)?.as_ref() {
        Some(info) => info.features.clone(),
        None => return Ok(None),
    };
    if !features.iter().any(|feature| feature == "model_prepare") {
        return Ok(None);
    }
    let extended = features
        .iter()
        .any(|feature| feature == "model_prepare_extended");
    let settings = lock(&state.settings)?.clone();
    let task = if settings.task.is_empty() {
        "upscale"
    } else {
        settings.task.as_str()
    };
    if settings.safe_memory || task == "edit" || (task == "video" && !extended) {
        return Ok(None);
    }
    let mut input = preview_batch_input(state, &settings, None, task)?;
    if !input.fix_stages.is_empty()
        || cleanup_uses_native_runtime(state, &features, &input.step_stages)
        || (!extended
            && crate::catalog::photo_model(&*lock(&state.catalog)?, &input.model_id).is_some())
    {
        return Ok(None);
    }
    let Ok(device) = resolve_device(state, &input.device) else {
        return Ok(None);
    };
    input.device = device;
    Ok(Some((input, features)))
}

/// The prepare_request for the model a photo job started now with the current settings would
/// load, at its device, tile size and precision, or None when there is nothing to prepare
/// (`prepare_input`, or a recipe without an upscaling model). The app asks through
/// `prepare_next_photo_job`, which checks its dedupe between the two steps.
#[cfg(test)]
pub(crate) fn prepare_request(state: &AppState) -> AppResult<Option<Value>> {
    let Some((input, features)) = prepare_input(state)? else {
        return Ok(None);
    };
    prepare_request_for(state, input, &features)
}

/// The prepare_request for these settings. Resolving the model reads a custom checkpoint
/// whole (its digest), so this runs after the checks and the once-a-minute dedupe.
fn prepare_request_for(
    state: &AppState,
    mut input: StartBatchInput,
    features: &[String],
) -> AppResult<Option<Value>> {
    let extended = features
        .iter()
        .any(|feature| feature == "model_prepare_extended");
    // Settings a job would refuse leave nothing to prepare.
    let Ok(selection) = resolve_model_selection(state, &input) else {
        return Ok(None);
    };
    let precision = if input.precision == "auto" && !features.iter().any(|f| f == "precision_auto")
    {
        "fp32".to_owned()
    } else {
        input.precision.clone()
    };
    match &selection {
        ModelSelection::Image {
            model_id,
            path,
            approved_checkpoint_sha256,
            skip_upscale,
            preprocess,
            ..
        } => {
            if *skip_upscale || path.is_empty() || !preprocess.is_empty() {
                return Ok(None);
            }
            if Path::new(path).is_dir() {
                if !extended {
                    return Ok(None);
                }
                let kind = {
                    let catalog = lock(&state.catalog)?;
                    crate::catalog::photo_model(&catalog, model_id).map(|m| m.engine_kind.clone())
                };
                // Recover loads its model inside each photo's job: nothing to prepare.
                let Some(model_kind) =
                    kind.filter(|kind| kind != crate::catalog::RECOVER_ENGINE_KIND)
                else {
                    return Ok(None);
                };
                return Ok(Some(json!({"type": "prepare_request", "data": {
                    "model_path": path,
                    "bundle_dir": path,
                    "model_id": model_id,
                    "model_kind": model_kind,
                    "device": input.device,
                    "precision": precision,
                    "tile_size": input.tile_size,
                    "halo": input.halo,
                    "neural_engine": input.neural_engine,
                    "approved_checkpoint_sha256": approved_checkpoint_sha256,
                }})));
            }
            apply_effective_tile_size(state, &mut input, &selection)?;
            let mut data = json!({
                "model_path": path,
                "device": input.device,
                "precision": precision,
                "tile_size": input.tile_size,
                "halo": input.halo,
                "neural_engine": input.neural_engine,
                "approved_checkpoint_sha256": approved_checkpoint_sha256,
            });
            if extended && !model_id.is_empty() {
                data["model_id"] = json!(model_id);
                data["model_kind"] = json!("spandrel_image");
            }
            Ok(Some(json!({"type": "prepare_request", "data": data})))
        }
        ModelSelection::Temporal {
            model_id,
            engine_kind,
            bundle_dir,
            ..
        } => {
            if !extended || bundle_dir.is_empty() {
                return Ok(None);
            }
            Ok(Some(json!({"type": "prepare_request", "data": {
                "model_path": bundle_dir,
                "bundle_dir": bundle_dir,
                "model_id": model_id,
                "model_kind": engine_kind,
                "device": input.device,
                "precision": precision,
                "tile_size": input.tile_size,
                "halo": input.halo,
                "neural_engine": input.neural_engine,
                "approved_checkpoint_sha256": null,
            }})))
        }
    }
}

/// One-time post-download preparation request (Core ML compile or MLX weight conversion) for
/// a freshly downloaded catalog model, or None when no one-time Mac preparation applies.
pub(crate) fn install_prepare_request(
    state: &AppState,
    model_id: &str,
) -> AppResult<Option<Value>> {
    if std::env::var("LOCALSR_POST_DOWNLOAD_PREPARE")
        .ok()
        .is_some_and(|v| v.trim() == "0")
    {
        return Ok(None);
    }
    let has_feature = lock(&state.engine)?.as_ref().is_some_and(|info| {
        info.features
            .iter()
            .any(|feature| feature == "model_install_prepare")
    });
    if !has_feature {
        return Ok(None);
    }
    let has_mps = lock(&state.capabilities)?
        .devices
        .iter()
        .any(|d| d.device_type == "mps");
    if !has_mps {
        return Ok(None);
    }
    let catalog = lock(&state.catalog)?.clone();
    if let Some(bundle) = crate::catalog::bundles(&catalog).find(|b| b.model_id == model_id) {
        if matches!(bundle.engine_kind.as_str(), "kandinsky_sr" | "flashvsr") && bundle.installed {
            let bundle_dir = state.model_root().join(&bundle.family);
            return Ok(Some(json!({"type": "prepare_request", "data": {
                "model_path": bundle_dir.to_string_lossy(),
                "bundle_dir": bundle_dir.to_string_lossy(),
                "model_id": model_id,
                "model_kind": bundle.engine_kind,
                "device": "mps",
                "precision": "auto",
                "tile_size": 256,
                "halo": 32,
                "neural_engine": true,
                "approved_checkpoint_sha256": null,
                "install_prepare": true,
            }})));
        }
        return Ok(None);
    }
    let Some(model) = catalog
        .models
        .iter()
        .chain(&catalog.step_downloads)
        .find(|m| m.model_id == model_id && m.installed)
    else {
        return Ok(None);
    };
    if !crate::estimate::runs_on_core_ml(model) {
        return Ok(None);
    }
    let model_path = model.installed_path.clone().unwrap_or_else(|| {
        state
            .model_root()
            .join(&model.filename)
            .to_string_lossy()
            .into_owned()
    });
    let tile_size = if model.model_id == "localsr_faces_x1" {
        512
    } else {
        DEFAULT_TILE_SIZE
    };
    let halo = if model.model_id == "localsr_faces_x1" {
        0
    } else {
        model.recommended_halo.max(16)
    };
    Ok(Some(json!({"type": "prepare_request", "data": {
        "model_path": model_path,
        "model_id": model_id,
        "model_kind": "spandrel_image",
        "device": "mps",
        "precision": "auto",
        "tile_size": tile_size,
        "halo": halo,
        "neural_engine": true,
        "approved_checkpoint_sha256": null,
        "install_prepare": true,
    }})))
}

/// Trigger one-time post-download preparation when the engine is idle, and clear any stale
/// `last_prepare` dedupe slot so selecting the freshly installed model prepares immediately.
pub(crate) fn trigger_post_download_prepare(state: &AppState, model_id: &str) {
    if let Ok(mut last) = state.worker.last_prepare.lock() {
        *last = None;
    }
    let idle = lock(&state.runtime)
        .ok()
        .is_some_and(|rt| rt.active_job_id.is_empty())
        && lock(&state.database)
            .ok()
            .and_then(|db| db.has_inflight_jobs().ok())
            .is_some_and(|inflight| !inflight);
    if !idle {
        return;
    }
    if let Ok(Some(request)) = install_prepare_request(state, model_id) {
        let _ = crate::worker::send(state, &request);
    }
}

/// The same settings ask again only after this long: many photos added at once ask once, and
/// a photo selected after the engine gave its idle models back asks again.
pub(crate) const PREPARE_AGAIN_AFTER: std::time::Duration = std::time::Duration::from_secs(60);

/// Ask an idle engine to get the next photo job's model ready (`prepare_request`). The engine
/// keeps a prepared model as it keeps a job's. Called from select_media, a sync command, so
/// the same settings within the minute return before the model is resolved.
pub(crate) fn prepare_next_photo_job(state: &AppState) -> AppResult<()> {
    if !lock(&state.runtime)?.active_job_id.is_empty() {
        return Ok(());
    }
    // A job that waits (between two jobs, or with the queue paused) loads its own model when
    // it is sent; the panel's model would only take its memory meanwhile (EQ H-7).
    if lock(&state.database)?.has_inflight_jobs()? {
        return Ok(());
    }
    let Some((input, features)) = prepare_input(state)? else {
        return Ok(());
    };
    let settings = serde_json::to_value(&input)?;
    let now = std::time::Instant::now();
    {
        let last = lock(&state.worker.last_prepare)?;
        if last.as_ref().is_some_and(|(sent, at)| {
            *sent == settings && now.duration_since(*at) < PREPARE_AGAIN_AFTER
        }) {
            return Ok(());
        }
    }
    let Some(request) = prepare_request_for(state, input, &features)? else {
        return Ok(());
    };
    crate::worker::send(state, &request)?;
    *lock(&state.worker.last_prepare)? = Some((settings, now));
    Ok(())
}

const DEFAULT_TILE_SIZE: u32 = 256;
const AUTO_LARGE_TILE_SIZE: u32 = 512;

/// The tile a job gets when the person left it at 256 px: 512 px when its models have a
/// catalog memory estimate and the device has the memory free (`large_tile_fits`). While a
/// job runs or waits, the free memory now says nothing about a new job's turn: the job keeps
/// 256 px here and gets its tile when it is sent (`tile_at_turn`, EQ H-6).
fn apply_effective_tile_size(
    state: &AppState,
    input: &mut StartBatchInput,
    selection: &ModelSelection,
) -> AppResult<()> {
    if input.tile_size != DEFAULT_TILE_SIZE || input.safe_memory {
        return Ok(());
    }
    if !lock(&state.runtime)?.active_job_id.is_empty()
        || lock(&state.database)?.has_inflight_jobs()?
    {
        return Ok(());
    }
    let ModelSelection::Image {
        model_id,
        preprocess,
        step_models,
        skip_upscale,
        ..
    } = selection
    else {
        return Ok(());
    };

    let (free_memory, skip_large_tile) = {
        let capabilities = lock(&state.capabilities)?;
        capabilities
            .devices
            .iter()
            .find(|device| device.id == input.device)
            .map(|device| {
                // Integrated Intel GPUs on OpenVINO hit i915 kernel fence timeouts on
                // 256+ px tiles; never auto-promote them to 512 px.
                let is_openvino_igpu = device.device_type == "openvino" && device.is_integrated;
                (device.free_memory, is_openvino_igpu)
            })
            .unwrap_or((0, false))
    };
    if free_memory == 0 || skip_large_tile {
        return Ok(());
    }

    let catalog = lock(&state.catalog)?;
    let find_model = |id: &str| catalog.models.iter().find(|model| model.model_id == id);

    // Custom checkpoints and bundle upscalers lack a catalog VRAM estimate here; keep 256 px.
    let mut stage_models = Vec::new();
    if !*skip_upscale && !model_id.is_empty() {
        let Some(primary) = find_model(model_id) else {
            return Ok(());
        };
        stage_models.push(primary);
    }
    for stage in preprocess {
        let Some(model) = find_model(&stage.model_id) else {
            return Ok(());
        };
        stage_models.push(model);
    }
    for step in step_models {
        if let Some(model) = find_model(&step.model_id) {
            if model_uses_job_tile_size(model) {
                stage_models.push(model);
            }
        }
    }
    if stage_models.is_empty() {
        return Ok(());
    }

    let is_coreml = input.neural_engine && input.device == "mps";
    if large_tile_fits(free_memory, is_coreml, input.halo, &stage_models) {
        input.tile_size = AUTO_LARGE_TILE_SIZE;
    }
    Ok(())
}

/// Whether a catalog model runs through the tiled image engine (`tile_size`).
/// Step models with their own geometry (background removal, inpainting, RAW denoise,
/// diagnosis, low light, face recovery, text) never use the job's tile size and must not
/// veto 512 px tiles for tiled stages.
fn model_uses_job_tile_size(model: &crate::types::CatalogModel) -> bool {
    const UNTILED_STAGES: &[&str] = &[
        "background",
        "inpaint",
        "rawdenoise",
        "diagnosis",
        "lowlight",
        "face_recovery",
        "text",
        "raw",
    ];
    if !model.stage.is_empty() {
        return !UNTILED_STAGES.contains(&model.stage.as_str());
    }
    if model.purposes.is_empty() {
        return true;
    }
    !model
        .purposes
        .iter()
        .all(|purpose| UNTILED_STAGES.contains(&purpose.as_str()))
}

/// Whether 512 px tiles fit: every tiled model has a catalog memory estimate and no shared tile
/// statistics, Core ML takes the tile with its halo, and `free_memory` is at least four times
/// the largest tiled estimate (4 GiB at least). Untiled step models are ignored.
fn large_tile_fits(
    free_memory: u64,
    is_coreml: bool,
    halo: u32,
    models: &[&crate::types::CatalogModel],
) -> bool {
    const MIN_FREE_BYTES: u64 = 4 * 1024 * 1024 * 1024;
    const VRAM_MULTIPLIER: u64 = 4;
    const COREML_MAX_SIDE: u32 = 576;
    const COREML_ESRGAN_MAX_SIDE: u32 = 544;

    if free_memory == 0 || models.is_empty() {
        return false;
    }
    let mut has_tiled = false;
    let mut max_vram_mb = 0u64;
    for model in models {
        if !model_uses_job_tile_size(model) {
            continue;
        }
        has_tiled = true;
        if model.shared_tile_statistics || model.vram_estimate_mb == 0 {
            return false;
        }
        if is_coreml {
            let eff_halo = halo.max(model.recommended_halo);
            let tile_side = AUTO_LARGE_TILE_SIZE.saturating_add(eff_halo.saturating_mul(2));
            let is_esrgan = matches!(model.architecture.as_str(), "ESRGAN" | "RealESRGAN");
            if (is_esrgan && tile_side > COREML_ESRGAN_MAX_SIDE) || tile_side > COREML_MAX_SIDE {
                return false;
            }
        }
        max_vram_mb = max_vram_mb.max(model.vram_estimate_mb);
    }
    if !has_tiled {
        return false;
    }
    let required_bytes = max_vram_mb
        .saturating_mul(1024 * 1024)
        .saturating_mul(VRAM_MULTIPLIER)
        .max(MIN_FREE_BYTES);
    free_memory >= required_bytes
}

/// A queued photo job's request with the tile picked when its turn comes (EQ H-6), or None
/// when it stays as queued: a tile the person chose, safe memory, a model without a catalog
/// estimate, or memory that is short. The rule is `apply_effective_tile_size`'s, read from
/// the request: each stage's catalog model (a step's model only when the catalog has one),
/// the device's free memory in the last report, Core ML and the halo.
pub(crate) fn tile_at_turn(state: &AppState, request_json: &str) -> AppResult<Option<String>> {
    let Ok(mut request) = serde_json::from_str::<Value>(request_json) else {
        return Ok(None);
    };
    let data = &request["data"];
    if request["type"] != "job_request"
        || data["tile_size"].as_u64() != Some(u64::from(DEFAULT_TILE_SIZE))
        || data["safe_memory"].as_bool() == Some(true)
    {
        return Ok(None);
    }
    let device = data["device"].as_str().unwrap_or_default();
    let (free_memory, skip_large_tile) = lock(&state.capabilities)?
        .devices
        .iter()
        .find(|candidate| candidate.id == device)
        .map_or((0, false), |candidate| {
            let is_openvino_igpu = candidate.device_type == "openvino" && candidate.is_integrated;
            (candidate.free_memory, is_openvino_igpu)
        });
    if skip_large_tile {
        return Ok(None);
    }
    let is_coreml = data["neural_engine"].as_bool() == Some(true) && device == "mps";
    let halo = data["halo"]
        .as_u64()
        .and_then(|halo| u32::try_from(halo).ok())
        .unwrap_or(0);
    let fits = {
        let catalog = lock(&state.catalog)?;
        let mut models = Vec::new();
        for stage in data["stages"].as_array().into_iter().flatten() {
            let id = stage["model_id"].as_str().unwrap_or_default();
            let is_step_stage = stage.get("step").is_some_and(Value::is_string);
            match catalog.models.iter().find(|model| model.model_id == id) {
                Some(model) if is_step_stage && !model_uses_job_tile_size(model) => {}
                Some(model) => models.push(model),
                // A step without a catalog model of its own (a filter or native bundle) adds no tiled memory.
                None if is_step_stage => {}
                None => return Ok(None),
            }
        }
        large_tile_fits(free_memory, is_coreml, halo, &models)
    };
    if !fits {
        return Ok(None);
    }
    request["data"]["tile_size"] = json!(AUTO_LARGE_TILE_SIZE);
    Ok(Some(request.to_string()))
}

fn build_job_message_for_engine(
    job_id: &str,
    media: &crate::types::MediaItem,
    output: &Path,
    scratch_directory: &Path,
    input: &StartBatchInput,
    selection: &ModelSelection,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<Value> {
    let request = build_job_request(
        job_id,
        media,
        output,
        scratch_directory,
        input,
        selection,
        engine,
    )?;
    Ok(serde_json::to_value(request)?)
}

fn build_job_request(
    job_id: &str,
    media: &crate::types::MediaItem,
    output: &Path,
    scratch_directory: &Path,
    input: &StartBatchInput,
    selection: &ModelSelection,
    engine: Option<&crate::types::EngineInfo>,
) -> AppResult<crate::protocol::WorkerJobRequest> {
    use crate::protocol::{
        HdrMode, ImageJobRequest, InterpolationMode, InterpolationOrder, OutputFormat, Precision,
        VideoCodec, VideoContainer, VideoJobRequest, VideoModelKind, WorkerJobRequest,
    };

    let output = output.to_string_lossy().into_owned();
    let precision: Precision = if input.precision == "auto"
        && !engine.is_some_and(|info| info.features.iter().any(|f| f == "precision_auto"))
    {
        Precision::Fp32
    } else {
        input.precision.parse()?
    };
    let automatic_device = input.automatic_device
        && engine.is_some_and(|info| info.features.iter().any(|f| f == "automatic_device"));
    match selection {
        ModelSelection::Image {
            model_id,
            path,
            approved_checkpoint_sha256,
            preprocess,
            step_models,
            native_scale,
            skip_upscale,
            ..
        } if input.task != "video" => Ok(WorkerJobRequest::Job(ImageJobRequest {
            job_id: job_id.to_owned(),
            image_path: media.path.clone(),
            model_path: path.clone(),
            output_path: output,
            scratch_directory: Some(scratch_directory.to_string_lossy().into_owned()),
            output_temporary_directory: None,
            expected_output_dir_identity: None,
            expected_scratch_dir_identity: None,
            expected_source_file_identity: None,
            output_format: input.output_format.parse::<OutputFormat>()?,
            output_bit_depth: input.output_bit_depth,
            photo_bit_depth: None,
            fits_stretch: if engine
                .is_some_and(|info| info.features.iter().any(|f| f == "image_fits"))
            {
                input.fits_stretch.clone()
            } else {
                "auto".into()
            },
            device: input.device.clone(),
            automatic_device,
            tile_size: input.tile_size,
            halo: input.halo,
            precision,
            jpeg_quality: input.jpeg_quality,
            preserve_metadata: input.preserve_metadata,
            safe_memory: input.safe_memory,
            neural_engine: input.neural_engine,
            speed_mode: crate::speed_modes::for_engine(input.speed_mode.as_deref(), engine),
            preview_enabled: input.enable_live_preview,
            preview_max_fps: 2.0,
            preview_max_dimension: 1280,
            // The engine that runs the job is known only when it is sent (`dispatch_once`).
            stage_picture_max_dimension: None,
            stage_results_directory: None,
            output_scale: match &input.target_size {
                // The engine resolves the box against the photo's own pixels.
                Some(_) if input.task == "upscale" => None,
                _ => Some(if input.task == "denoise" || *skip_upscale {
                    1
                } else {
                    input.output_scale.min(*native_scale).max(1)
                }),
            },
            target_size: match input
                .target_size
                .as_ref()
                .filter(|_| input.task == "upscale")
            {
                Some(target) => {
                    if media.width > 0 && media.height > 0 {
                        target
                            .validate_for_photo(&input.output_format, media.width, media.height)
                            .map_err(|reason| AppError::Validation(format!("Size: {reason}.")))?;
                    }
                    Some(target.to_box().map_err(AppError::Validation)?)
                }
                None => None,
            },
            output_ppi: input
                .target_size
                .as_ref()
                .filter(|_| input.task == "upscale")
                .and_then(crate::target_size::TargetSizeSetting::ppi),
            face_model_path: None,
            face_fidelity: crate::protocol::default_face_fidelity(),
            stages: Some(image_pipeline_stages(
                preprocess,
                step_models,
                model_id,
                path,
                *skip_upscale,
                input,
            )),
            allow_unverified_checkpoint: Some(input.allow_unsafe_pickle_model),
            approved_checkpoint_sha256: approved_checkpoint_sha256.clone(),
        })),
        ModelSelection::Image {
            model_id,
            path,
            approved_checkpoint_sha256,
            preprocess,
            step_models,
            native_scale,
            skip_upscale,
            interpolation,
            audio_denoise,
        } => {
            refuse_finish_steps_on_preserved_hdr(input, media)?;
            if interpolation.is_some()
                && input.video_hdr_mode == "preserve"
                && !media.hdr_format.is_empty()
            {
                return Err(AppError::Validation(format!(
                    "Frame interpolation is not yet available with HDR preservation. Choose Convert to SDR for {}, or turn interpolation off.",
                    media.name
                )));
            }
            let restoring = input.video_task == "denoise";
            let temporal_at_1x = *skip_upscale && input.video_model_id != "frame_by_frame";
            let output_scale = if restoring || *skip_upscale {
                1
            } else {
                input.output_scale.min(*native_scale).max(1)
            };
            let hdr_mode_str = if *skip_upscale && input.video_hdr_mode == "preserve" {
                "tone_map"
            } else {
                input.video_hdr_mode.as_str()
            };
            let active_audio = audio_denoise
                .as_ref()
                .filter(|_| media.has_audio && !input.video_slow_motion);
            Ok(WorkerJobRequest::Video(Box::new(VideoJobRequest {
                job_id: job_id.to_owned(),
                video_path: media.path.clone(),
                hdr_mode: hdr_mode_str.parse::<HdrMode>()?,
                model_path: path.clone(),
                output_video_path: output,
                container: input.video_container.parse::<VideoContainer>()?,
                video_codec: input.video_codec.parse::<VideoCodec>()?,
                video_bit_depth: input.video_bit_depth,
                av1_film_grain: input.video_av1_film_grain
                    && input.step_stages.iter().any(|stage| stage.step == "grain"),
                image_sequence: media.image_sequence,
                sequence_fps: media.sequence_fps,
                external_ffmpeg: Some(input.external_ffmpeg_path.clone()),
                crf: input.video_crf,
                fps: None,
                device: input.device.clone(),
                automatic_device,
                tile_size: input.tile_size,
                halo: input.halo,
                precision,
                safe_memory: input.safe_memory,
                neural_engine: input.neural_engine,
                speed_mode: crate::speed_modes::for_engine(input.speed_mode.as_deref(), engine),
                keyframe_interval: None,
                start_frame: section_frames(input.video_range).0,
                end_frame: section_frames(input.video_range).1,
                face_model_path: None,
                face_fidelity: None,
                deflicker: if temporal_at_1x {
                    false
                } else {
                    input.deflicker
                },
                deflicker_window: input.deflicker_window,
                model_kind: VideoModelKind::SpandrelImage,
                video_model_id: None,
                bundle_dir: None,
                temporal_window: 0,
                temporal_overlap: 0,
                target_resolution: 0,
                video_low_memory: None,
                output_scale: Some(output_scale),
                stages: Some(image_pipeline_stages(
                    preprocess,
                    step_models,
                    model_id,
                    path,
                    *skip_upscale,
                    input,
                )),
                allow_unverified_checkpoint: Some(input.allow_unsafe_pickle_model),
                approved_checkpoint_sha256: approved_checkpoint_sha256.clone(),
                preview_enabled: input.enable_live_preview,
                preview_max_fps: 2.0,
                preview_max_dimension: 1280,
                interpolation: if interpolation.is_some() {
                    input.video_interpolation.parse::<InterpolationMode>()?
                } else {
                    InterpolationMode::Off
                },
                interpolation_order: Some(
                    input
                        .video_interpolation_order
                        .parse::<InterpolationOrder>()?,
                ),
                slow_motion: input.video_slow_motion && interpolation.is_some(),
                interpolation_model_id: interpolation
                    .as_ref()
                    .map(|resolved| resolved.model_id.clone()),
                interpolation_bundle_dir: interpolation
                    .as_ref()
                    .map(|resolved| resolved.bundle_dir.clone()),
                audio_denoise: active_audio.is_some(),
                audio_denoise_model_id: active_audio.map(|resolved| resolved.model_id.clone()),
                audio_denoise_bundle_dir: active_audio.map(|resolved| resolved.bundle_dir.clone()),
                scratch_directory: None,
                output_temporary_directory: None,
                expected_output_dir_identity: None,
                temporary_directory: None,
            })))
        }
        ModelSelection::Temporal {
            model_id,
            engine_kind,
            bundle_dir,
            temporal_window,
            temporal_overlap,
            audio_denoise,
        } => {
            let shortest = u64::from(media.width.min(media.height));
            let target = if input.video_target_resolution > 0 {
                u64::from(input.video_target_resolution)
            } else {
                shortest
                    .saturating_mul(u64::from(input.output_scale))
                    .min(u64::from(u32::MAX))
            };
            let active_audio = audio_denoise.as_ref().filter(|_| media.has_audio);
            Ok(WorkerJobRequest::Video(Box::new(VideoJobRequest {
                job_id: job_id.to_owned(),
                video_path: media.path.clone(),
                hdr_mode: input.video_hdr_mode.parse::<HdrMode>()?,
                model_path: String::new(),
                output_video_path: output,
                container: input.video_container.parse::<VideoContainer>()?,
                video_codec: input.video_codec.parse::<VideoCodec>()?,
                video_bit_depth: input.video_bit_depth,
                av1_film_grain: false,
                image_sequence: media.image_sequence,
                sequence_fps: media.sequence_fps,
                external_ffmpeg: Some(input.external_ffmpeg_path.clone()),
                crf: input.video_crf,
                fps: None,
                device: input.device.clone(),
                automatic_device,
                tile_size: input.tile_size,
                halo: input.halo,
                precision,
                safe_memory: input.safe_memory,
                neural_engine: input.neural_engine,
                speed_mode: crate::speed_modes::for_engine(input.speed_mode.as_deref(), engine),
                keyframe_interval: None,
                start_frame: section_frames(input.video_range).0,
                end_frame: section_frames(input.video_range).1,
                face_model_path: None,
                face_fidelity: None,
                deflicker: false,
                deflicker_window: input.deflicker_window,
                model_kind: engine_kind.parse::<VideoModelKind>()?,
                video_model_id: Some(model_id.clone()),
                bundle_dir: Some(bundle_dir.clone()),
                temporal_window: *temporal_window,
                temporal_overlap: *temporal_overlap,
                target_resolution: target,
                video_low_memory: Some(input.video_low_memory),
                output_scale: Some(input.output_scale),
                stages: None,
                allow_unverified_checkpoint: Some(false),
                approved_checkpoint_sha256: None,
                preview_enabled: input.enable_live_preview,
                preview_max_fps: 2.0,
                preview_max_dimension: 1280,
                interpolation: InterpolationMode::Off,
                interpolation_order: None,
                slow_motion: false,
                interpolation_model_id: None,
                interpolation_bundle_dir: None,
                audio_denoise: active_audio.is_some(),
                audio_denoise_model_id: active_audio.map(|resolved| resolved.model_id.clone()),
                audio_denoise_bundle_dir: active_audio.map(|resolved| resolved.bundle_dir.clone()),
                scratch_directory: None,
                output_temporary_directory: None,
                expected_output_dir_identity: None,
                temporary_directory: None,
            })))
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn image_pipeline_stages(
    preprocess: &[ResolvedImageStage],
    step_models: &[ResolvedStepModel],
    model_id: &str,
    model_path: &str,
    skip_upscale: bool,
    input: &StartBatchInput,
) -> Vec<crate::protocol::PipelineStageRequest> {
    use crate::protocol::PipelineStageRequest;
    use crate::steps::StepPlacement;

    let steps = crate::steps::registry();
    // In run order, whatever order they were ticked in: Dust & scratches ahead of the background.
    let mut ordered: Vec<_> = input.step_stages.iter().collect();
    ordered.sort_by_key(|selection| {
        steps
            .step(&selection.step)
            .map(|step| (steps.phase_index(&step.phase), step.order))
    });
    let ordered = &ordered;
    let step_stages = |placement: StepPlacement| {
        ordered.iter().filter_map(move |selection| {
            let (step, at) = steps.step_stage(&selection.step)?;
            let model = step_models.iter().find(|model| model.step == step.id);
            (at == placement).then(|| PipelineStageRequest {
                kind: Some(step.stage_kind.clone().unwrap_or_else(|| step.id.clone())),
                step: Some(step.id.clone()),
                model_id: model.map(|model| model.model_id.clone()),
                model_path: model.map(|model| model.path.clone()),
                params: selection.params.clone(),
                mask_path: selection.mask_path.clone(),
                ..Default::default()
            })
        })
    };
    let mut stages =
        Vec::with_capacity(steps.limits().max_recipe_stages + steps.limits().max_step_stages);
    stages.extend(step_stages(StepPlacement::BeforeFixes));
    for stage in preprocess {
        stages.push(PipelineStageRequest {
            kind: Some(stage.kind.to_owned()),
            role: Some("fix".to_owned()),
            fix: Some(stage.fix.clone()),
            model_id: Some(stage.model_id.clone()),
            model_path: Some(stage.path.clone()),
            params: stage.params.clone(),
            // The photo's own paint for the fix (`input_for_photo`), not the one the models were
            // resolved with for the whole batch.
            mask_path: input
                .fix_stages
                .iter()
                .find(|selection| selection.fix == stage.fix)
                .and_then(|selection| selection.mask_path.clone())
                .or_else(|| stage.mask_path.clone()),
            ..Default::default()
        });
    }
    if skip_upscale {
        stages.extend(step_stages(StepPlacement::AfterPrimary));
        return stages;
    }
    let restoring =
        input.task == "denoise" || (input.task == "video" && input.video_task == "denoise");
    let primary_selection = if restoring {
        input.fix_stages.last()
    } else {
        None
    };
    stages.push(PipelineStageRequest {
        kind: Some(if restoring { "restore" } else { "upscale" }.to_owned()),
        role: Some("primary".to_owned()),
        fix: primary_selection.map(|stage| stage.fix.clone()),
        model_id: Some(model_id.to_owned()),
        model_path: Some(model_path.to_owned()),
        params: if restoring {
            primary_selection.and_then(|stage| stage.params.clone())
        } else {
            // Kandinsky ImageSR's creativity; start validation lets no other model carry any.
            input
                .primary_params
                .clone()
                .filter(|params| !params.is_empty())
        },
        mask_path: primary_selection.and_then(|stage| stage.mask_path.clone()),
        ..Default::default()
    });
    stages.extend(step_stages(StepPlacement::AfterPrimary));
    stages
}

/// What the preview patch runs for an input: the job's own stages and scale, and the
/// catalog models of the plan that are not installed.
pub(crate) struct PatchPlan {
    pub stages: Vec<crate::protocol::PipelineStageRequest>,
    pub output_scale: u32,
    pub missing: Vec<String>,
    pub device: String,
    pub precision: String,
}

/// The plan of a preview patch: validated as Start validates it, without the output
/// checks, and resolved to the same stages `build_job_request` sends for `media`.
/// Faces, Dehalo, Natural sharpen and Film grain work on SDR pictures: an HDR clip whose HDR is to be
/// kept is refused for them, whatever the size (a Same size job without a model would otherwise be
/// rewritten to tone mapping and save an SDR file the user did not ask for). Job and patch
/// share this check.
fn refuse_finish_steps_on_preserved_hdr(
    input: &StartBatchInput,
    media: &crate::types::MediaItem,
) -> AppResult<()> {
    let finishing = input.step_stages.iter().any(|selection| {
        matches!(
            selection.step.as_str(),
            "faces" | "dehalo" | "sharpen" | "grain"
        )
    });
    if finishing && input.video_hdr_mode == "preserve" && !media.hdr_format.is_empty() {
        return Err(AppError::Validation(format!(
            "Faces, Dehalo, Natural sharpen and Film grain are not available with HDR preservation. Choose Convert to SDR for {}, or turn off the finish steps.",
            media.name
        )));
    }
    Ok(())
}

pub(crate) const TAEF1_MODEL_ID: &str = "taef1";

pub(crate) fn patch_plan(
    state: &AppState,
    mut input: StartBatchInput,
    media: &crate::types::MediaItem,
) -> AppResult<PatchPlan> {
    let video = input.task == "video";
    if !video && !matches!(input.task.as_str(), "upscale" | "denoise") {
        return Err(AppError::Validation(
            "the preview patch shows photos and video frames in Upscale & restore".into(),
        ));
    }
    if video {
        if input.video_model_id == "frame_by_frame" {
            refuse_finish_steps_on_preserved_hdr(&input, media)?;
        } else {
            // Temporal video models (FlashVSR, SeedVR2) run on their own without per-frame image fixes.
            input.fix_stages.clear();
            input.step_stages.clear();
        }
        // A still cannot show changes over time or sound; these stages are not run.
        input.deflicker = false;
        input.video_interpolation = "off".into();
        input.video_slow_motion = false;
        input.video_clean_audio = false;
    }
    // The patch is one decoded picture: a step that only runs on video (Scan) is not run, and an
    // id this build does not know stays for the validation below to name.
    let registry = crate::steps::registry();
    input.step_stages.retain(|selection| {
        registry
            .step(&selection.step)
            .is_none_or(|step| step.media.iter().any(|media| media == "image"))
    });
    prepare_start_input(state, &mut input, StartScope::Patch)?;
    // A step that needs paint gets the photo's mask, as the photo's job would.
    let input = input_for_photo(state, &input, media, true)?;
    let mut missing = Vec::new();
    let has_patch_remove = lock(&state.engine)?
        .as_ref()
        .is_some_and(|engine| engine.features.iter().any(|f| f == "patch_remove"));
    let selection = if has_patch_remove {
        resolve_model_selection_with(state, &input, Some(&mut missing))?
    } else {
        // Old engines without `patch_remove` skip Remove objects in the worker, so its fill
        // model is not resolved here.
        let mut resolving = input.clone();
        for selection in &mut resolving.step_stages {
            if selection.step == REMOVE_STEP {
                selection.mask_path = None;
            }
        }
        resolve_model_selection_with(state, &resolving, Some(&mut missing))?
    };
    validate_checkpoint_engine(&selection, lock(&state.engine)?.as_ref())?;
    let precision = if input.precision == "auto"
        && !lock(&state.engine)?
            .as_ref()
            .is_some_and(|info| info.features.iter().any(|f| f == "precision_auto"))
    {
        "fp32".to_owned()
    } else {
        input.precision.clone()
    };
    if let ModelSelection::Temporal {
        model_id,
        engine_kind,
        bundle_dir,
        ..
    } = &selection
    {
        let shortest = media.width.min(media.height).max(1);
        let target_resolution = if input.video_target_resolution > 0 {
            input.video_target_resolution
        } else {
            shortest.saturating_mul(input.output_scale.max(1))
        };
        let scale =
            ((f64::from(target_resolution) / f64::from(shortest)).round() as u32).clamp(1, 4);
        let mut params = serde_json::Map::new();
        params.insert("engine_kind".into(), json!(engine_kind));
        params.insert("target_resolution".into(), json!(target_resolution));
        params.insert("frame_count".into(), json!(media.frame_count));
        return Ok(PatchPlan {
            stages: vec![crate::protocol::PipelineStageRequest {
                kind: Some("video_ai".into()),
                step: None,
                role: Some("primary".into()),
                fix: None,
                model_id: Some(model_id.clone()),
                model_path: Some(bundle_dir.clone()),
                params: Some(params),
                mask_path: None,
                execution: None,
                fidelity: None,
            }],
            output_scale: scale,
            missing,
            device: input.device,
            precision,
        });
    }
    let ModelSelection::Image {
        model_id,
        path,
        preprocess,
        step_models,
        native_scale,
        skip_upscale,
        ..
    } = &selection
    else {
        return Err(AppError::Validation(
            "the preview patch needs an image or video plan".into(),
        ));
    };
    if !*skip_upscale
        && input
            .primary_params
            .as_ref()
            .and_then(|params| params.get("fast_preview_decoder"))
            .and_then(Value::as_bool)
            == Some(true)
    {
        let catalog = lock(&state.catalog)?;
        let supports_taef1 = catalog.photo_models.iter().any(|bundle| {
            bundle.model_id == *model_id
                && bundle
                    .parameters
                    .iter()
                    .any(|param| param == "fast_preview_decoder")
        });
        let taef1_missing = catalog
            .step_downloads
            .iter()
            .find(|entry| entry.model_id == TAEF1_MODEL_ID)
            .is_some_and(|entry| !entry.installed);
        if supports_taef1 && taef1_missing && !missing.iter().any(|entry| entry == TAEF1_MODEL_ID) {
            missing.push(TAEF1_MODEL_ID.to_owned());
        }
    }
    Ok(PatchPlan {
        stages: image_pipeline_stages(
            preprocess,
            step_models,
            model_id,
            path,
            *skip_upscale,
            &input,
        ),
        output_scale: if input.task == "denoise"
            || (video && input.video_task == "denoise")
            || *skip_upscale
        {
            1
        } else if let Some(plan) = input
            .target_size
            .as_ref()
            .filter(|_| input.task == "upscale")
            .and_then(|target| target.to_box().ok())
            .and_then(|target| target.plan(media.width, media.height).ok())
        {
            // The square shows the model's own mode for this photo; the resize to the exact
            // size is not part of it.
            plan.model_scale.min(*native_scale).max(1)
        } else {
            input.output_scale.min(*native_scale).max(1)
        },
        missing,
        device: input.device.clone(),
        precision,
    })
}

/// The folder the clips of video sections go to: LocalSR's cache, which its cleanup empties
/// (`cache_cleanup::entries`).
fn prepare_section_directory(state: &AppState) -> AppResult<PathBuf> {
    let root = &state.paths.sections_root;
    fs::create_dir_all(root)?;
    // A link in the cache folder must not send a clip somewhere else; the cleanup refuses
    // links too.
    let metadata = fs::symlink_metadata(root)?;
    if metadata.file_type().is_symlink() || !metadata.is_dir() {
        return Err(AppError::Validation(
            "The folder for section previews is not usable.".into(),
        ));
    }
    Ok(fs::canonicalize(root)?)
}

/// A frame range on Start: one video, a range inside it that ends after it starts.
fn validate_video_range(
    range: crate::types::VideoRange,
    input: &StartBatchInput,
    media: &[crate::types::MediaItem],
) -> AppResult<()> {
    let refuse = |text: String| Err(AppError::Validation(text));
    if input.task != "video" {
        return refuse("A section can be run on a video only.".into());
    }
    let [item] = media else {
        return refuse("A section runs on one video at a time. Choose a single video.".into());
    };
    if item.kind != "video" {
        return refuse("A section can be run on a video only.".into());
    }
    if range.end_frame <= range.start_frame {
        return refuse("The section has to end after it starts.".into());
    }
    // The engine counts frames in 32 bits; a larger number must not turn into "no limit".
    if range.end_frame > u64::from(u32::MAX) {
        return refuse(format!("A section cannot reach past frame {}.", u32::MAX));
    }
    if item.frame_count == 0 {
        return refuse(format!(
            "LocalSR does not know how many frames {} has, so it cannot run a part of it.",
            item.name
        ));
    }
    if range.start_frame >= item.frame_count {
        return refuse(format!(
            "The section starts after the end of {}, which has {} frames.",
            item.name, item.frame_count
        ));
    }
    if range.end_frame > item.frame_count {
        return refuse(format!(
            "The section ends after the last frame of {}, which has {} frames.",
            item.name, item.frame_count
        ));
    }
    Ok(())
}

/// The engine's own frames of a section: it counts the last frame as part of the range (end
/// inclusive), the range the window and this host's input send ends after it (end exclusive), so
/// the host takes one off the end.
fn section_frames(range: Option<crate::types::VideoRange>) -> (Option<u32>, Option<u32>) {
    match range {
        Some(range) => (
            u32::try_from(range.start_frame).ok(),
            u32::try_from(range.end_frame.saturating_sub(1)).ok(),
        ),
        None => (None, None),
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct VerifiedLaunchFolder {
    path: PathBuf,
    identity: crate::verified_dir::FileIdentity,
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct VerifiedLaunchBinding {
    folder: Option<VerifiedLaunchFolder>,
    source_file_id: Option<crate::verified_dir::FileIdentity>,
}

/// Validate (without consuming) the folders and source identities that a launch asked for the
/// files of this start, by media id: only in the launch's own automatic start (`input.launch_ids`).
/// Callers MUST invoke `state.run_outputs.consume_for_media(launch_ids, &paths)` ONLY after job
/// admission succeeds. Rejects immediately if any named launch plan is missing/expired or any
/// selected item lost its bound folder, and verifies both intake ancestor/directory identities
/// before creating or using the output directory.
#[allow(clippy::type_complexity)]
fn validate_launch_outputs(
    state: &AppState,
    media_ids: &[String],
    launch_ids: &[String],
) -> AppResult<(
    std::collections::HashMap<String, VerifiedLaunchBinding>,
    Vec<(String, String)>,
)> {
    let paths = {
        let database = lock(&state.database)?;
        let mut paths = Vec::with_capacity(media_ids.len());
        for id in media_ids {
            if let Some(media) = database.get_media(id)? {
                paths.push((id.clone(), media.path));
            }
        }
        paths
    };
    let asked = state
        .run_outputs
        .validate_for_media(launch_ids, &paths)
        .map_err(AppError::Validation)?;
    let mut bindings = std::collections::HashMap::new();
    for (id, _) in &paths {
        if let Some(binding) = asked.get(id) {
            let folder = match &binding.folder {
                Some(approved) => Some(prepare_launch_folder(approved)?),
                None => None,
            };
            bindings.insert(
                id.clone(),
                VerifiedLaunchBinding {
                    folder,
                    source_file_id: binding.source_file_id,
                },
            );
        }
    }
    Ok((bindings, paths))
}

#[cfg(test)]
fn launch_output_directories(
    state: &AppState,
    media_ids: &[String],
    launch_ids: &[String],
) -> AppResult<std::collections::HashMap<String, VerifiedLaunchFolder>> {
    let (bindings, paths) = validate_launch_outputs(state, media_ids, launch_ids)?;
    state.run_outputs.consume_for_media(launch_ids, &paths);
    Ok(bindings
        .into_iter()
        .filter_map(|(id, binding)| binding.folder.map(|folder| (id, folder)))
        .collect())
}

fn prepare_launch_folder(
    approved: &crate::run_report::ApprovedFolder,
) -> AppResult<VerifiedLaunchFolder> {
    let handle = approved.open_verified().map_err(AppError::Validation)?;
    let canonical = fs::canonicalize(handle.path())?;
    let expected = fs::canonicalize(&approved.path)?;
    if canonical != expected || !canonical.is_dir() {
        return Err(AppError::Validation(format!(
            "The output folder {} that the plugin asked for has changed since. Start the photos again from the plugin.",
            approved.path.display()
        )));
    }
    Ok(VerifiedLaunchFolder {
        path: canonical,
        identity: handle.identity(),
    })
}

fn prepare_output_directory(state: &AppState, requested: &str) -> AppResult<PathBuf> {
    let path = if requested.trim().is_empty() {
        state.paths.default_output.clone()
    } else {
        PathBuf::from(requested)
    };
    // A relative folder would be made below the working directory, which for a
    // desktop app is wherever the system started it.
    if !path.is_absolute() {
        return Err(AppError::Validation(
            "choose the full path of the output folder".into(),
        ));
    }
    let engine_roots = crate::settings::state_engine_roots(state);
    crate::settings::reject_engine_folder(&path, "output folder", &engine_roots)?;
    state.grants.check_output_folder(&path)?;
    fs::create_dir_all(&path)
        .map_err(|error| crate::cancellation::output_dir_error(&path, error))?;
    let canonical = fs::canonicalize(path)?;
    crate::settings::reject_engine_folder(&canonical, "output folder", &engine_roots)?;
    state.grants.check_output_folder(&canonical)?;
    if !canonical.is_dir() {
        return Err(AppError::Validation(
            "output path is not a directory".into(),
        ));
    }
    Ok(canonical)
}

#[cfg_attr(not(test), allow(dead_code))]
fn unique_output_path(
    directory: &Path,
    input_path: &str,
    input: &StartBatchInput,
    reserved: &mut ReservedOutputs,
) -> PathBuf {
    unique_output_path_within(
        directory,
        input_path,
        input,
        reserved,
        platform_path_limit(),
    )
}

fn unique_output_path_with_pattern(
    directory: &Path,
    input_path: &str,
    input: &StartBatchInput,
    reserved: &mut ReservedOutputs,
    pattern: &str,
    date: &str,
) -> PathBuf {
    unique_output_path_named(
        directory,
        input_path,
        input,
        reserved,
        platform_path_limit(),
        "",
        pattern,
        date,
    )
}

/// A restore job with no model, no fix and a step that sets the alpha: the cut-out is all of it.
fn is_cutout_alone(input: &StartBatchInput) -> bool {
    input.model_id.is_empty()
        && input.fix_stages.is_empty()
        && input.step_stages.iter().any(|selection| {
            crate::steps::registry()
                .step_stage(&selection.step)
                .is_some_and(|(step, _)| step.output_alpha)
        })
}

/// A restore job with no model and no fix whose added steps include one that needs paint: the
/// repair is all of it.
fn is_repair_alone(input: &StartBatchInput) -> bool {
    input.model_id.is_empty()
        && input.fix_stages.is_empty()
        && input.step_stages.iter().any(|selection| {
            crate::steps::registry()
                .step_stage(&selection.step)
                .is_some_and(|(step, _)| step.requires_mask)
        })
}

/// A restore job with no model and no fix whose added steps include Remove objects: the removal
/// is all of it (a repair beside it names the result after the removal).
fn is_removal_alone(input: &StartBatchInput) -> bool {
    input.model_id.is_empty()
        && input.fix_stages.is_empty()
        && input
            .step_stages
            .iter()
            .any(|selection| selection.step == REMOVE_STEP)
}

/// A restore job with no model and no fix whose added steps include Reflections: the removal
/// is all of it (after a cut-out or a repair, which name the result first; before Low light,
/// which runs after it).
fn is_dereflect_alone(input: &StartBatchInput) -> bool {
    input.model_id.is_empty()
        && input.fix_stages.is_empty()
        && input
            .step_stages
            .iter()
            .any(|selection| selection.step == "dereflect")
}

/// A restore job with no model and no fix whose added steps include Low light: the
/// brightening is all of it (after a cut-out or a repair, which name the result first).
fn is_brightening_alone(input: &StartBatchInput) -> bool {
    input.model_id.is_empty()
        && input.fix_stages.is_empty()
        && input
            .step_stages
            .iter()
            .any(|selection| selection.step == "lowlight")
}

/// The name and extension a result of `input` ends with, before any counter.
fn output_ending(input: &StartBatchInput) -> (String, &str) {
    let mut suffix = match input.task.as_str() {
        "denoise" if is_cutout_alone(input) => "_cutout".to_owned(),
        "denoise" if is_removal_alone(input) => "_removed".to_owned(),
        "denoise" if is_repair_alone(input) => "_repaired".to_owned(),
        "denoise" if is_dereflect_alone(input) => "_dereflected".to_owned(),
        "denoise" if is_brightening_alone(input) => "_brightened".to_owned(),
        "denoise" => "_denoised".to_owned(),
        "video" if input.video_task == "denoise" => "_video_restored".to_owned(),
        "video"
            if input.video_model_id != "frame_by_frame" && input.video_target_resolution > 0 =>
        {
            format!("_video_{}px", input.video_target_resolution)
        }
        "video" if input.video_slow_motion => format!("_video_{}x_slow", input.output_scale),
        "video" => format!("_video_{}x", input.output_scale),
        "upscale" if input.target_size.is_some() => input
            .target_size
            .as_ref()
            .map(crate::target_size::TargetSizeSetting::name_suffix)
            .unwrap_or_default(),
        // Kandinsky ImageSR's x1 enhances the photo at its own size.
        "upscale"
            if input.output_scale == 1
                && crate::catalog::photo_model_runs_at_1x(&input.model_id) =>
        {
            "_enhanced".to_owned()
        }
        _ => format!("_upscaled_{}x", input.output_scale),
    };
    if input.name_by_model && input.task != "video" {
        suffix.push('_');
        suffix.push_str(&model_slug(&input.model_id));
    }
    if input.video_range.is_some() {
        suffix.push_str("_section");
    }
    let extension = if input.task == "video" {
        if input.video_container == "sequence" {
            "frames"
        } else {
            input.video_container.as_str()
        }
    } else {
        input.output_format.as_str()
    };
    (suffix, extension)
}

/// `unique_output_path` for a given limit on the whole path (see `path_room`).
#[cfg_attr(not(test), allow(dead_code))]
fn unique_output_path_within(
    directory: &Path,
    input_path: &str,
    input: &StartBatchInput,
    reserved: &mut ReservedOutputs,
    path_limit: Option<usize>,
) -> PathBuf {
    unique_output_path_tagged(directory, input_path, input, reserved, path_limit, "")
}

/// A name for a video section's clip: the job's id (its first 8 characters) is in it, so a clip
/// whose file was cleaned away never gives its name to the next section (a result row names its
/// clip by path).
#[cfg_attr(not(test), allow(dead_code))]
fn section_output_path(
    directory: &Path,
    input_path: &str,
    input: &StartBatchInput,
    reserved: &mut ReservedOutputs,
    job_id: &str,
) -> PathBuf {
    section_output_path_with_pattern(directory, input_path, input, reserved, job_id, "", "")
}

fn section_output_path_with_pattern(
    directory: &Path,
    input_path: &str,
    input: &StartBatchInput,
    reserved: &mut ReservedOutputs,
    job_id: &str,
    pattern: &str,
    date: &str,
) -> PathBuf {
    let tag = if input.video_range.is_some() {
        format!("_{}", job_id.chars().take(8).collect::<String>())
    } else {
        String::new()
    };
    unique_output_path_named(
        directory,
        input_path,
        input,
        reserved,
        platform_path_limit(),
        &tag,
        pattern,
        date,
    )
}

struct OwnedPatternValues {
    task: String,
    scale: String,
    model: String,
    date: String,
    seed: String,
}

impl OwnedPatternValues {
    fn as_ref(&self) -> crate::name_pattern::PatternValues<'_> {
        crate::name_pattern::PatternValues {
            task: &self.task,
            scale: &self.scale,
            model: &self.model,
            date: &self.date,
            seed: &self.seed,
        }
    }
}

fn batch_pattern_owned_values(input: &StartBatchInput, date: &str) -> OwnedPatternValues {
    let task = match input.task.as_str() {
        "denoise" if is_cutout_alone(input) => "cutout",
        "denoise" if is_removal_alone(input) => "removed",
        "denoise" if is_repair_alone(input) => "repaired",
        "denoise" if is_dereflect_alone(input) => "dereflected",
        "denoise" if is_brightening_alone(input) => "brightened",
        "denoise" => "denoised",
        "video" if input.video_task == "denoise" => "video_restored",
        "video" => "video",
        "upscale"
            if input.target_size.is_none()
                && input.output_scale == 1
                && crate::catalog::photo_model_runs_at_1x(&input.model_id) =>
        {
            "enhanced"
        }
        _ => "upscaled",
    }
    .to_owned();

    let scale = match input.task.as_str() {
        "denoise" => String::new(),
        "video" if input.video_task == "denoise" => String::new(),
        "video"
            if input.video_model_id != "frame_by_frame" && input.video_target_resolution > 0 =>
        {
            format!("{}px", input.video_target_resolution)
        }
        "video" if input.video_slow_motion => format!("{}x_slow", input.output_scale),
        "video" => format!("{}x", input.output_scale),
        "upscale" if input.target_size.is_some() => input
            .target_size
            .as_ref()
            .map(|target| target.name_suffix().trim_start_matches('_').to_owned())
            .unwrap_or_default(),
        "upscale"
            if input.output_scale == 1
                && crate::catalog::photo_model_runs_at_1x(&input.model_id) =>
        {
            String::new()
        }
        _ => format!("{}x", input.output_scale),
    };

    let raw_model_id = if input.task == "video"
        && input.video_task != "denoise"
        && input.video_model_id != "frame_by_frame"
        && !input.video_model_id.is_empty()
    {
        input.video_model_id.as_str()
    } else if !input.model_id.is_empty() {
        input.model_id.as_str()
    } else if let Some(last) = input
        .fix_stages
        .last()
        .filter(|stage| !stage.model_id.is_empty())
    {
        last.model_id.as_str()
    } else {
        input
            .step_stages
            .iter()
            .find_map(crate::types::StepStageSelection::chosen_model)
            .unwrap_or_default()
    };

    OwnedPatternValues {
        task,
        scale,
        model: model_slug(raw_model_id),
        date: date.to_owned(),
        seed: String::new(),
    }
}

/// `unique_output_path_within` with `tag` after the name's ending (and before the number that
/// keeps it unique).
#[cfg_attr(not(test), allow(dead_code))]
fn unique_output_path_tagged(
    directory: &Path,
    input_path: &str,
    input: &StartBatchInput,
    reserved: &mut ReservedOutputs,
    path_limit: Option<usize>,
    tag: &str,
) -> PathBuf {
    unique_output_path_named(
        directory, input_path, input, reserved, path_limit, tag, "", "",
    )
}

/// Strips trailing copies of `suffix` (each optionally followed by a `_<counter>` number, or a
/// `_<8-char job id>` section tag when `suffix` ends with `_section`) from `stem` so repeated
/// "Use as input" chains produce `photo_upscaled_2x_1.png` instead of
/// `photo_upscaled_2x_5_upscaled_2x_1_upscaled_2x.png`. Never strips `stem` to empty.
fn strip_repeated_suffix<'a>(stem: &'a str, suffix: &str) -> &'a str {
    if suffix.is_empty() {
        return stem;
    }
    let mut current = stem;
    loop {
        if let Some(stripped) = current.strip_suffix(suffix) {
            if !stripped.is_empty() {
                current = stripped;
                continue;
            }
            break;
        }
        let mut candidate = current;
        if let Some((head, tail)) = candidate.rsplit_once('_') {
            if !tail.is_empty() && tail.bytes().all(|b| b.is_ascii_digit()) {
                candidate = head;
            }
        }
        if suffix.ends_with("_section") {
            if let Some((head, tail)) = candidate.rsplit_once('_') {
                if tail.len() == 8 && tail.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-') {
                    candidate = head;
                }
            }
        }
        let Some(stripped) = candidate.strip_suffix(suffix) else {
            break;
        };
        if stripped.is_empty() {
            break;
        }
        current = stripped;
    }
    current
}

fn strip_repeated_edit_suffix(stem: &str) -> &str {
    const MARKER: &str = "_localsr_edit_";
    fn strip_once(text: &str) -> Option<&str> {
        let (head, tag) = text.rsplit_once(MARKER)?;
        if !head.is_empty()
            && tag.len() == 8
            && tag.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        {
            Some(head)
        } else {
            None
        }
    }
    let mut current = stem;
    loop {
        if let Some(head) = strip_once(current) {
            current = head;
            continue;
        }
        let Some((without_counter, tail)) = current.rsplit_once('_') else {
            break;
        };
        if tail.is_empty() || !tail.bytes().all(|b| b.is_ascii_digit()) {
            break;
        }
        let Some(head) = strip_once(without_counter) else {
            break;
        };
        current = head;
    }
    current
}

#[allow(clippy::too_many_arguments)]
fn unique_output_path_named(
    directory: &Path,
    input_path: &str,
    input: &StartBatchInput,
    reserved: &mut ReservedOutputs,
    path_limit: Option<usize>,
    tag: &str,
    pattern: &str,
    date: &str,
) -> PathBuf {
    let stem = Path::new(input_path)
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("output");
    let (mut suffix, extension) = output_ending(input);
    let room = path_limit.map(|limit| path_room(directory, limit));
    if !pattern.is_empty() {
        if let Ok(segments) = crate::name_pattern::parse_pattern(pattern) {
            let owned_values = batch_pattern_owned_values(input, date);
            let values = owned_values.as_ref();
            let section = if input.video_range.is_some() {
                format!("_section{tag}")
            } else {
                tag.to_owned()
            };
            let mut counter = 0_u32;
            loop {
                let numbered = if counter == 0 {
                    String::new()
                } else {
                    format!("_{counter}")
                };
                let tail = format!("{section}{numbered}.{extension}");
                let file_name = crate::name_pattern::render_fitted(
                    &segments,
                    stem,
                    &values,
                    &crate::name_pattern::RenderOptions {
                        model_id: &input.model_id,
                        name_by_model: input.name_by_model,
                        task: &input.task,
                        suffix_after_base: &tail,
                        room_units: room,
                        sanitize_reserved: true,
                    },
                );
                let candidate = directory.join(file_name);
                if !path_occupied(&candidate) && reserved.insert(&candidate) {
                    return candidate;
                }
                counter = counter.saturating_add(1);
            }
        }
    }
    let stem = strip_repeated_suffix(stem, &suffix);
    suffix.push_str(tag);
    let mut counter = 0_u32;
    loop {
        let numbered = if counter == 0 {
            String::new()
        } else {
            format!("_{counter}")
        };
        let ending = format!("{suffix}{numbered}.{extension}");
        let stem = fit_stem(stem, MAX_FILE_NAME_BYTES.saturating_sub(ending.len()));
        let stem = match room {
            Some(room) => fit_stem_units(stem, room.saturating_sub(ending.encode_utf16().count())),
            None => stem,
        };
        let candidate = directory.join(format!("{stem}{ending}"));
        if !path_occupied(&candidate) && reserved.insert(&candidate) {
            return candidate;
        }
        counter = counter.saturating_add(1);
    }
}

fn path_occupied(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok()
}

fn media_source_available(item: &crate::types::MediaItem) -> bool {
    let path = Path::new(&item.path);
    path.is_file() || (item.image_sequence && path.is_dir())
}

/// What an Edit result's name has after the source's stem, before the job id's first
/// 8 characters.
const EDIT_NAME_ENDING: &str = "_localsr_edit_.png";

/// An Edit result: the source's stem, cut as Start cuts it so that the name and the whole
/// path fit (`unique_output_path_within`), then `_localsr_edit_` and the job id's first
/// 8 characters, which keep it unique.
#[cfg_attr(not(test), allow(dead_code))]
fn edit_output_path(
    directory: &Path,
    input_path: &str,
    id: &str,
    path_limit: Option<usize>,
) -> PathBuf {
    let stem = Path::new(input_path)
        .file_stem()
        .unwrap_or_default()
        .to_string_lossy();
    let stem = strip_repeated_edit_suffix(&stem);
    let ending = format!("_localsr_edit_{}.png", &id[..8]);
    let stem = fit_stem(stem, MAX_FILE_NAME_BYTES.saturating_sub(ending.len()));
    let stem = match path_limit.map(|limit| path_room(directory, limit)) {
        Some(room) => fit_stem_units(stem, room.saturating_sub(ending.encode_utf16().count())),
        None => stem,
    };
    directory.join(format!("{stem}{ending}"))
}

fn edit_output_path_with_pattern(
    directory: &Path,
    input_path: &str,
    id: &str,
    pattern: &str,
    values: &crate::name_pattern::PatternValues<'_>,
    reserved: &mut ReservedOutputs,
    path_limit: Option<usize>,
) -> PathBuf {
    if pattern.is_empty() {
        return edit_output_path(directory, input_path, id, path_limit);
    }
    let Ok(segments) = crate::name_pattern::parse_pattern(pattern) else {
        return edit_output_path(directory, input_path, id, path_limit);
    };
    let stem = Path::new(input_path)
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("output");
    let room = path_limit.map(|limit| path_room(directory, limit));
    let mut counter = 0_u32;
    loop {
        let numbered = if counter == 0 {
            String::new()
        } else {
            format!("_{counter}")
        };
        let tail = format!("{numbered}.png");
        let file_name = crate::name_pattern::render_fitted(
            &segments,
            stem,
            values,
            &crate::name_pattern::RenderOptions {
                model_id: "",
                name_by_model: false,
                task: "edit",
                suffix_after_base: &tail,
                room_units: room,
                sanitize_reserved: true,
            },
        );
        let candidate = directory.join(file_name);
        if !path_occupied(&candidate) && reserved.insert(&candidate) {
            return candidate;
        }
        counter = counter.saturating_add(1);
    }
}

/// The longest file name file systems accept (APFS, ext4, NTFS and exFAT all allow 255
/// bytes or characters). A name in UTF-8 that fits is short enough for each.
pub(crate) const MAX_FILE_NAME_BYTES: usize = 255;

/// `stem` cut to at most `limit` UTF-8 bytes and `limit` NFD UTF-16 units (HFS+), on a
/// character boundary.
pub(crate) fn fit_stem(stem: &str, limit: usize) -> &str {
    use unicode_normalization::UnicodeNormalization;

    let mut end = limit.min(stem.len());
    while !stem.is_char_boundary(end) {
        end -= 1;
    }
    let byte_trimmed = &stem[..end];
    let mut nfd_units = 0usize;
    for (index, ch) in byte_trimmed.char_indices() {
        nfd_units += ch.nfd().map(char::len_utf16).sum::<usize>();
        if nfd_units > limit {
            return &byte_trimmed[..index];
        }
    }
    byte_trimmed
}

/// `stem` cut to at most `limit` UTF-16 units, on a character boundary.
pub(crate) fn fit_stem_units(stem: &str, limit: usize) -> &str {
    let mut units = 0;
    for (index, character) in stem.char_indices() {
        units += character.len_utf16();
        if units > limit {
            return &stem[..index];
        }
    }
    stem
}

/// How long a full path may be where long paths are off: Windows' MAX_PATH, which counts
/// the terminating NUL. The engine and the tools it starts do not all use the extended
/// form that lifts it.
const WINDOWS_PATH_LIMIT: usize = 260;

pub(crate) fn platform_path_limit() -> Option<usize> {
    cfg!(windows).then_some(WINDOWS_PATH_LIMIT)
}

/// What the engine makes below the output folder: its scratch folder
/// (`.localsr-job-` and a 36-character id), a separator and its longest temporary name
/// (`.localsr-external-` and 8 characters and `.tmp`).
const ENGINE_PATH_BELOW_FOLDER: usize = 49 + 1 + 30;

/// The fewest characters of the source's name worth keeping in the result's.
pub(crate) const MIN_STEM_UNITS: usize = 16;

/// The length of `directory` the way another tool sees it: the extended-length prefix
/// (`\\?\`, `\\?\UNC\`) that `canonicalize` adds on Windows is not part of it.
fn path_units_without_prefix(directory: &Path) -> usize {
    let text = directory.to_string_lossy();
    let units = text.encode_utf16().count();
    if text.starts_with("\\\\?\\UNC\\") {
        units - "\\\\?\\UNC\\".len() + 2
    } else if text.starts_with("\\\\?\\") {
        units - "\\\\?\\".len()
    } else {
        units
    }
}

/// How many UTF-16 units a file name in `directory` may have so that the whole path
/// stays under `limit`: the terminating NUL, the folder and a separator come off.
pub(crate) fn path_room(directory: &Path, limit: usize) -> usize {
    limit.saturating_sub(path_units_without_prefix(directory) + 2)
}

/// Length of the `_<8-char job id>` tag appended to video section outputs.
const VIDEO_SECTION_JOB_TAG_LEN: usize = 9;

/// Refuse a folder whose path leaves no room for a sensible result name and for what the
/// engine makes below it, instead of failing after the work is done.
#[cfg_attr(not(test), allow(dead_code))]
fn check_output_room(
    directory: &Path,
    input: &StartBatchInput,
    path_limit: Option<usize>,
) -> AppResult<()> {
    let (suffix, extension) = output_ending(input);
    let section_tag = if input.video_range.is_some() {
        VIDEO_SECTION_JOB_TAG_LEN
    } else {
        0
    };
    check_room_for_ending(
        directory,
        suffix.len() + section_tag + 1 + extension.len(),
        path_limit,
    )
}

fn check_output_room_with_pattern(
    directory: &Path,
    input: &StartBatchInput,
    pattern: &str,
    date: &str,
    path_limit: Option<usize>,
) -> AppResult<()> {
    if pattern.is_empty() {
        return check_output_room(directory, input, path_limit);
    }
    let (_, extension) = output_ending(input);
    let tag_and_extension = if input.video_range.is_some() {
        // Reserve room for `_section` plus the 9-character `_<8-char job id>` tag.
        format!("_section_00000000.{extension}")
    } else {
        format!(".{extension}")
    };
    let owned_values = batch_pattern_owned_values(input, date);
    let values = owned_values.as_ref();
    let has_name = crate::name_pattern::parse_pattern(pattern).is_ok_and(|segments| {
        crate::name_pattern::has_part(&segments, crate::name_pattern::PatternPart::Name)
    });
    let ending = crate::name_pattern::room_check_ending_units(
        pattern,
        &values,
        &input.model_id,
        input.name_by_model,
        &input.task,
        &tag_and_extension,
    );
    if has_name {
        check_room_for_ending(directory, ending, path_limit)
    } else {
        let Some(limit) = path_limit else {
            return Ok(());
        };
        let name = ending + 4;
        if path_room(directory, limit) < name.max(ENGINE_PATH_BELOW_FOLDER) {
            return Err(AppError::Validation(format!(
                "The folder {} has too long a path for LocalSR to save results in it: Windows limits a full path to {} characters. Choose a shorter output folder.",
                directory.display(),
                limit - 1
            )));
        }
        Ok(())
    }
}

fn check_edit_room_with_pattern(
    directory: &Path,
    pattern: &str,
    values: &crate::name_pattern::PatternValues<'_>,
    path_limit: Option<usize>,
) -> AppResult<()> {
    if pattern.is_empty() {
        return check_room_for_ending(directory, EDIT_NAME_ENDING.len() + 8, path_limit);
    }
    let has_name = crate::name_pattern::parse_pattern(pattern).is_ok_and(|segments| {
        crate::name_pattern::has_part(&segments, crate::name_pattern::PatternPart::Name)
    });
    let ending =
        crate::name_pattern::room_check_ending_units(pattern, values, "", false, "edit", ".png");
    if has_name {
        check_room_for_ending(directory, ending, path_limit)
    } else {
        let Some(limit) = path_limit else {
            return Ok(());
        };
        let name = ending + 4;
        if path_room(directory, limit) < name.max(ENGINE_PATH_BELOW_FOLDER) {
            return Err(AppError::Validation(format!(
                "The folder {} has too long a path for LocalSR to save results in it: Windows limits a full path to {} characters. Choose a shorter output folder.",
                directory.display(),
                limit - 1
            )));
        }
        Ok(())
    }
}

/// `check_output_room` for a result name that ends in `ending` characters after the stem.
fn check_room_for_ending(
    directory: &Path,
    ending: usize,
    path_limit: Option<usize>,
) -> AppResult<()> {
    let Some(limit) = path_limit else {
        return Ok(());
    };
    // The ending, a counter such as `_12`, and a stem worth reading.
    let name = MIN_STEM_UNITS + ending + 4;
    if path_room(directory, limit) < name.max(ENGINE_PATH_BELOW_FOLDER) {
        return Err(AppError::Validation(format!(
            "The folder {} has too long a path for LocalSR to save results in it: Windows limits a full path to {} characters. Choose a shorter output folder.",
            directory.display(),
            limit - 1
        )));
    }
    Ok(())
}

pub(crate) fn model_slug(id: &str) -> String {
    let mut slug = String::new();
    for character in id.chars() {
        if character.is_ascii_alphanumeric() {
            slug.push(character.to_ascii_lowercase());
        } else if !slug.is_empty() && !slug.ends_with('-') {
            slug.push('-');
        }
        if slug.len() == 24 {
            break;
        }
    }
    let slug = slug.trim_end_matches('-');
    if slug.is_empty() {
        "model".into()
    } else {
        slug.into()
    }
}

pub(crate) fn media_kind(path: &Path) -> Option<&'static str> {
    let extension = extension(path)?;
    if IMAGE_EXTENSIONS.contains(&extension.as_str())
        || FITS_EXTENSIONS.contains(&extension.as_str())
        || SYSTEM_IMAGE_EXTENSIONS.contains(&extension.as_str())
    {
        Some("image")
    } else if VIDEO_EXTENSIONS.contains(&extension.as_str()) {
        Some("video")
    } else {
        None
    }
}

const MACOS_SYSTEM_IMAGE_EXTENSIONS: &[&str] = &["heic", "heif", "hif", "jxl"];

fn media_kind_for_os(path: &Path, os: &str) -> Option<&'static str> {
    let extension = extension(path)?;
    if IMAGE_EXTENSIONS.contains(&extension.as_str())
        || FITS_EXTENSIONS.contains(&extension.as_str())
        || (os == "macos" && MACOS_SYSTEM_IMAGE_EXTENSIONS.contains(&extension.as_str()))
    {
        Some("image")
    } else if VIDEO_EXTENSIONS.contains(&extension.as_str()) {
        Some("video")
    } else {
        None
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum UnsupportedMediaReason {
    Heic,
    JpegXl,
    Other,
}

fn unsupported_media_reason(path: &Path, os: &str) -> UnsupportedMediaReason {
    if os != "macos" {
        match extension(path).as_deref() {
            Some("heic" | "heif" | "hif") => return UnsupportedMediaReason::Heic,
            Some("jxl") => return UnsupportedMediaReason::JpegXl,
            _ => {}
        }
    }
    UnsupportedMediaReason::Other
}

fn os_display_name(os: &str) -> &'static str {
    match os {
        "linux" => "Linux",
        "windows" => "Windows",
        "macos" => "macOS",
        _ => "this system",
    }
}

fn file_display_name(path: &Path) -> String {
    path.file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .filter(|name| !name.is_empty())
        .unwrap_or_else(|| path.to_string_lossy().into_owned())
}

fn format_file_name_list(paths: &[PathBuf]) -> String {
    format_file_names(paths, 3)
}

/// The names of `paths`, the first `max_listed` of them and "and N more" for the rest.
fn format_file_names(paths: &[PathBuf], max_listed: usize) -> String {
    let names: Vec<String> = paths
        .iter()
        .take(max_listed)
        .map(|path| file_display_name(path))
        .collect();
    let remaining = paths.len().saturating_sub(max_listed);
    if remaining > 0 {
        return format!("{}, and {remaining} more", names.join(", "));
    }
    match names.as_slice() {
        [] => "This file".into(),
        [only] => only.clone(),
        [first, second] => format!("{first} and {second}"),
        many => {
            let (last, head) = many.split_last().expect("at least 3 items");
            format!("{}, and {last}", head.join(", "))
        }
    }
}

fn unsupported_media_message(paths: &[PathBuf], os: &str) -> String {
    unsupported_media_sentence(paths, os, format_file_name_list(paths))
}

/// The same sentence with every file named, for the Details of the message.
fn unsupported_media_detail(paths: &[PathBuf], os: &str) -> String {
    unsupported_media_sentence(paths, os, format_file_names(paths, usize::MAX))
}

fn unsupported_media_sentence(paths: &[PathBuf], os: &str, names: String) -> String {
    let os_label = os_display_name(os);
    if let [only] = paths {
        return match unsupported_media_reason(only, os) {
            UnsupportedMediaReason::Heic => {
                format!("{names} is a HEIC photo, which LocalSR cannot read on {os_label}.")
            }
            UnsupportedMediaReason::JpegXl => {
                format!("{names} is a JPEG XL photo, which LocalSR cannot read on {os_label}.")
            }
            UnsupportedMediaReason::Other => {
                format!("{names} is not a photo or video format LocalSR can read.")
            }
        };
    }
    let reasons: Vec<UnsupportedMediaReason> = paths
        .iter()
        .map(|path| unsupported_media_reason(path, os))
        .collect();
    if reasons
        .iter()
        .all(|&reason| reason == UnsupportedMediaReason::Heic)
    {
        format!("{names} are HEIC photos, which LocalSR cannot read on {os_label}.")
    } else if reasons
        .iter()
        .all(|&reason| reason == UnsupportedMediaReason::JpegXl)
    {
        format!("{names} are JPEG XL photos, which LocalSR cannot read on {os_label}.")
    } else if reasons
        .iter()
        .any(|&reason| reason != UnsupportedMediaReason::Other)
    {
        // Only HEIC and JPEG XL depend on the system; the rest are read on none (A2-18).
        let heic = reasons.contains(&UnsupportedMediaReason::Heic);
        let jxl = reasons.contains(&UnsupportedMediaReason::JpegXl);
        let kinds = match (heic, jxl) {
            (true, true) => "HEIC and JPEG XL photos",
            (true, false) => "HEIC photos",
            _ => "JPEG XL photos",
        };
        format!(
            "{names} are not photo or video formats LocalSR can read. It cannot read {kinds} on {os_label}."
        )
    } else {
        format!("{names} are not photo or video formats LocalSR can read.")
    }
}

fn normalize_media_paths_checked(
    paths: Vec<String>,
    grants: &crate::grants::GrantRegistry,
) -> AppResult<Vec<(PathBuf, &'static str)>> {
    normalize_media_paths_for_os(paths, grants, std::env::consts::OS)
}

fn normalize_media_paths_for_os(
    paths: Vec<String>,
    grants: &crate::grants::GrantRegistry,
    os: &str,
) -> AppResult<Vec<(PathBuf, &'static str)>> {
    let selection = normalize_media_selection_for_os(paths, grants, os)?;
    if !selection.skipped.is_empty() {
        return Err(AppError::Validation(unsupported_media_message(
            &selection.skipped,
            os,
        )));
    }
    Ok(selection.media)
}

/// The media of a selection and the files in it LocalSR cannot read (by the names they were
/// chosen under), in order.
pub(crate) struct MediaSelection {
    pub media: Vec<(PathBuf, &'static str)>,
    pub skipped: Vec<PathBuf>,
}

/// The refusal of a selection with nothing LocalSR can read: the short sentence for the
/// screen and every file named in its details.
fn unsupported_media_error(skipped: &[PathBuf], os: &str) -> AppError {
    AppError::Coded(serde_json::json!({
        "message": unsupported_media_message(skipped, os),
        "detail": unsupported_media_detail(skipped, os),
    }))
}

fn normalize_media_selection_for_os(
    paths: Vec<String>,
    grants: &crate::grants::GrantRegistry,
    os: &str,
) -> AppResult<MediaSelection> {
    let mut normalized = Vec::new();
    let mut seen = HashSet::new();
    let mut unsupported: Vec<PathBuf> = Vec::new();
    let mut seen_unsupported = HashSet::new();
    for requested in paths {
        let requested_path = Path::new(&requested);
        grants.check_media_input(requested_path)?;
        let canonical = fs::canonicalize(&requested)
            .map_err(|_| AppError::Validation(format!("media path is unavailable: {requested}")))?;
        if canonical.is_file() {
            grants.check_media_input(&canonical)?;
            if let Some(kind) = media_kind_for_os(&canonical, os) {
                push_normalized_media(&mut normalized, &mut seen, canonical, kind)?;
            } else if seen_unsupported.insert(canonical.clone()) {
                let shown = requested_path
                    .file_name()
                    .map(PathBuf::from)
                    .unwrap_or_else(|| canonical.clone());
                unsupported.push(shown);
            }
            continue;
        }
        if !canonical.is_dir() {
            return Err(AppError::Validation(format!(
                "media selection is not a file or directory: {requested}"
            )));
        }
        grants.check_media_folder(&canonical)?;

        let mut children = fs::read_dir(&canonical)?
            .filter_map(Result::ok)
            .map(|entry| entry.path())
            .filter(|path| {
                path.to_str().is_some() && path.is_file() && media_kind_for_os(path, os).is_some()
            })
            .collect::<Vec<_>>();
        children.sort_by_key(|path| path.to_string_lossy().to_lowercase());
        for child in children {
            let Ok(child) = fs::canonicalize(child) else {
                continue;
            };
            if grants.check_media_input(&child).is_ok() {
                if let Some(kind) = media_kind_for_os(&child, os) {
                    push_normalized_media(&mut normalized, &mut seen, child, kind)?;
                }
            }
        }
    }
    Ok(MediaSelection {
        media: normalized,
        skipped: unsupported,
    })
}

/// The files of a request file, as `normalize_media_paths_checked` but for photos that are
/// regular files only: a folder is never listed, and a video or anything else is refused.
fn normalize_request_paths_checked(
    paths: Vec<String>,
    grants: &crate::grants::GrantRegistry,
) -> AppResult<Vec<(PathBuf, &'static str)>> {
    let mut normalized = Vec::new();
    let mut seen = HashSet::new();
    for requested in paths {
        grants.check_media_input(Path::new(&requested))?;
        let canonical = fs::canonicalize(&requested)
            .map_err(|_| AppError::Validation(format!("media path is unavailable: {requested}")))?;
        grants.check_media_input(&canonical)?;
        if !canonical.is_file() || media_kind(&canonical) != Some("image") {
            return Err(AppError::Validation(format!(
                "A request file can only add photos: {requested} is not one."
            )));
        }
        push_normalized_media(&mut normalized, &mut seen, canonical, "image")?;
    }
    Ok(normalized)
}

fn push_normalized_media(
    normalized: &mut Vec<(PathBuf, &'static str)>,
    seen: &mut HashSet<PathBuf>,
    path: PathBuf,
    kind: &'static str,
) -> AppResult<()> {
    if !seen.insert(path.clone()) {
        return Ok(());
    }
    if normalized.len() >= MAX_MEDIA_ITEMS {
        return Err(AppError::Validation(
            "too many media files were selected".into(),
        ));
    }
    normalized.push((path, kind));
    Ok(())
}

fn extension(path: &Path) -> Option<String> {
    path.extension()
        .and_then(|value| value.to_str())
        .map(|value| value.to_ascii_lowercase())
}

fn canonical_directory(path: &str) -> AppResult<PathBuf> {
    let canonical = fs::canonicalize(path)
        .map_err(|_| AppError::Validation("selected directory is unavailable".into()))?;
    if !canonical.is_dir() {
        return Err(AppError::Validation(
            "selected path is not a directory".into(),
        ));
    }
    Ok(canonical)
}

/// The file types LocalSR writes as results. Open hands the file to the system's
/// default handler, so anything else (an executable, a script, a shortcut) must
/// never be launched through it, whatever the history says.
fn is_openable_output(path: &Path) -> bool {
    const OUTPUT_EXTENSIONS: &[&str] = &[
        "png", "jpg", "jpeg", "tif", "tiff", "webp", "heic", "mp4", "mkv", "mov",
    ];
    extension(path).is_some_and(|extension| OUTPUT_EXTENSIONS.contains(&extension.as_str()))
}

/// Open and Reveal act on the selected item's result, which is often not the
/// most recent output (a finished batch, or a result from an earlier session),
/// so any completed job's output is allowed alongside the last one.
fn authorized_result(state: &AppState, requested: &str) -> AppResult<PathBuf> {
    let recorded = lock(&state.database)?.is_completed_output(requested)?;
    let last_output = lock(&state.runtime)?.last_output_path.clone();
    // Only the recorded string itself: another spelling, such as what the recorded
    // path resolves to once it became a link, names a file the engine never wrote.
    let is_last_output = !last_output.is_empty() && last_output == requested;
    if !recorded && !is_last_output {
        return Err(AppError::Validation(
            "output path was not authorized".into(),
        ));
    }
    fs::symlink_metadata(requested)?;
    crate::results::ensure_not_linked(Path::new(requested))?;
    let requested = fs::canonicalize(requested)?;
    if !requested.is_file() && !crate::results::is_sequence_result(&requested) {
        return Err(AppError::Validation(
            "output path was not authorized".into(),
        ));
    }
    Ok(requested)
}

fn remove_catalog_bundle(state: &AppState, model_id: &str) -> AppResult<bool> {
    let target = {
        let catalog = lock(&state.catalog)?;
        let bundles: Vec<&crate::types::CatalogVideoModel> =
            crate::catalog::bundles(&catalog).collect();
        let Some(model) = bundles.iter().find(|item| item.model_id == model_id) else {
            return Ok(false);
        };
        if !model.installed {
            return Err(AppError::Validation("the model is not installed".into()));
        }
        crate::catalog::safe_model_filename(&model.family)?;
        // A bundle made of exactly the same files (Recover and SeedVR2-3B Q4) is the same
        // install, not one that keeps them: removing either removes both.
        fn names(bundle: &crate::types::CatalogVideoModel) -> Vec<&str> {
            let mut names: Vec<&str> = bundle.files.iter().map(|f| f.filename.as_str()).collect();
            names.sort_unstable();
            names
        }
        let shared: Vec<String> = bundles
            .iter()
            .filter(|other| {
                other.installed
                    && other.family == model.family
                    && other.model_id != model.model_id
                    && names(other) != names(model)
            })
            .flat_map(|other| other.files.iter().map(|file| file.filename.clone()))
            .collect();
        let directory = state.model_root().join(&model.family);
        let files: Vec<PathBuf> = model
            .files
            .iter()
            .filter(|file| !shared.contains(&file.filename))
            .filter_map(|file| {
                crate::catalog::safe_model_filename(&file.filename)
                    .ok()
                    .map(|name| directory.join(name))
            })
            .collect();
        (directory, files)
    };
    let (directory, files) = target;
    let database = lock(&state.database)?;
    if database.unfinished_job_needs_bundle(model_id, &directory, &files)? {
        return Err(AppError::Validation(
            "a queued job still needs this model; finish or cancel it first".into(),
        ));
    }
    drop(database);
    for path in files {
        if model_id == "kandinsky_imagesr_2_q8" && path.extension().is_some_and(|ext| ext == "gguf")
        {
            let cache = path.with_extension("mlx-convrot-q8.safetensors");
            if cache.is_file() {
                fs::remove_file(cache)?;
            }
        }
        if path.is_file() {
            fs::remove_file(&path)?;
        }
    }
    state.refresh_catalog()?;
    Ok(true)
}

fn remove_edit_bundle(state: &AppState, model_id: &str) -> AppResult<bool> {
    let model_root = state.model_root();
    let models = crate::editing::entries_in(&model_root)?;
    let Some(model) = models.iter().find(|item| item.model_id == model_id) else {
        return Ok(false);
    };
    if !model.installed {
        return Err(AppError::Validation("the model is not installed".into()));
    }
    crate::catalog::safe_model_filename(&model.family)?;
    let shared: HashSet<&str> = models
        .iter()
        .filter(|other| {
            other.installed && other.family == model.family && other.model_id != model.model_id
        })
        .flat_map(|other| other.files.iter().map(|file| file.filename.as_str()))
        .collect();
    let directory = model_root.join(&model.family);
    let files: Vec<PathBuf> = model
        .files
        .iter()
        .filter(|file| !shared.contains(file.filename.as_str()))
        .filter_map(|file| {
            crate::catalog::safe_model_filename(&file.filename)
                .ok()
                .map(|name| directory.join(name))
        })
        .collect();
    {
        let database = lock(&state.database)?;
        let addon_busy = model.kind.as_deref() == Some(crate::editing::SPEED_ADDON_KIND)
            && database.unfinished_requests()?.iter().any(|request| {
                request["type"].as_str() == Some("edit_job_request")
                    && request["data"]["speed"].as_str() == model.speed.as_deref()
                    && (request["data"]["bundle_dir"].as_str()
                        == Some(directory.to_string_lossy().as_ref())
                        || models.iter().any(|other| {
                            other.family == model.family
                                && request["data"]["model_id"].as_str()
                                    == Some(other.model_id.as_str())
                        }))
            });
        if addon_busy || database.unfinished_job_needs_bundle(model_id, &directory, &files)? {
            return Err(AppError::Validation(
                "a queued job still needs this model; finish or cancel it first".into(),
            ));
        }
    }
    for path in files {
        if path.is_file() {
            fs::remove_file(&path)?;
        }
    }
    Ok(true)
}

#[tauri::command]
pub fn open_model_license(
    state: State<'_, Arc<AppState>>,
    model_id: String,
    source: Option<bool>,
    part: Option<String>,
) -> AppResult<()> {
    let catalog = lock(&state.catalog)?;
    let (license_url, source_url) = if let Some(model) = catalog
        .models
        .iter()
        .find(|model| model.model_id == model_id)
    {
        (model.license_url.as_str(), model.source_url.as_str())
    } else if let Some(model) =
        crate::catalog::bundles(&catalog).find(|model| model.model_id == model_id)
    {
        // A bundle's parts carry licences of their own (Kandinsky ImageSR: MIT, Apache-2.0).
        let own = part
            .as_deref()
            .and_then(|name| model.licenses.iter().find(|license| license.part == name));
        match own {
            Some(license) => (license.url.as_str(), model.source_url.as_str()),
            None => (model.license_url.as_str(), model.source_url.as_str()),
        }
    } else {
        return Err(AppError::Validation("Unknown model".into()));
    };
    let url = if source.unwrap_or(false) || license_url.is_empty() {
        source_url
    } else {
        license_url
    };
    if !url.starts_with("https://") {
        return Err(AppError::Validation(
            "No HTTPS license link is available".into(),
        ));
    }
    crate::host_open::that(url)?;
    Ok(())
}

/// The page of the source of an example picture, by the id the example manifest names. The
/// ids and pages are those pinned in `scripts/model_examples/sources.json`; the window never
/// sends a URL.
fn example_source_page(source_id: &str) -> AppResult<String> {
    let sources: serde_json::Value =
        serde_json::from_str(include_str!("../../../scripts/model_examples/sources.json"))
            .map_err(|_| AppError::Validation("The example sources are unreadable".into()))?;
    let page = sources["sources"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|source| source["id"] == source_id)
        .and_then(|source| source["page"].as_str())
        .ok_or_else(|| AppError::Validation("Unknown example source".into()))?;
    if !page.starts_with("https://") {
        return Err(AppError::Validation(
            "No HTTPS link is available for this source".into(),
        ));
    }
    Ok(page.to_string())
}

/// Opens the page of an example picture's source.
#[tauri::command]
pub fn open_example_source(source_id: String) -> AppResult<()> {
    crate::host_open::that(example_source_page(&source_id)?)?;
    Ok(())
}

#[cfg(test)]
pub(crate) mod tests;

#[tauri::command]
pub fn list_crash_reports(
    state: State<'_, Arc<AppState>>,
) -> Vec<crate::crash_reports::StoredReport> {
    crate::crash_reports::list(&state.paths)
}
#[tauri::command]
pub fn delete_crash_report(state: State<'_, Arc<AppState>>, id: String) -> AppResult<()> {
    crate::crash_reports::delete(&state.paths, &id)?;
    Ok(())
}
#[tauri::command]
pub fn delete_all_crash_reports(state: State<'_, Arc<AppState>>) -> AppResult<()> {
    crate::crash_reports::delete_all(&state.paths)?;
    Ok(())
}
#[tauri::command]
pub fn record_frontend_error(state: State<'_, Arc<AppState>>, message: String, stack: String) {
    use std::sync::atomic::Ordering;
    eprintln!(
        "LocalSR frontend error: {}",
        crate::crash_reports::redact(&message)
    );
    if !state
        .settings
        .lock()
        .map(|s| s.crash_reports)
        .unwrap_or(false)
    {
        return;
    }
    if state.frontend_error_recorded.swap(true, Ordering::SeqCst) {
        return;
    }
    let mut report = crate::crash_reports::CrashReport::new("frontend", &message).with_job(&state);
    report.stack = Some(stack);
    crate::crash_reports::record(&state, report);
}

#[cfg(test)]
pub(crate) fn test_crash_switch(state: &AppState, value: bool) -> AppResult<()> {
    apply_preference(state, "crash_reports", &Value::Bool(value))
}

#[cfg(test)]
mod release_notes_tests {
    use super::{open_release_notes_page, AppResult, RELEASE_NOTES_URL};

    #[test]
    fn release_notes_command_uses_fixed_beta_anchor_and_takes_no_parameters() {
        assert_eq!(
            RELEASE_NOTES_URL,
            "https://localsr.com/release-notes/#release-v0.8.0-beta"
        );
        let _: fn() -> AppResult<()> = open_release_notes_page;
    }
}
