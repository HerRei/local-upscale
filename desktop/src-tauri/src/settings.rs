use std::{
    fs,
    io::Write,
    path::{Component, Path, PathBuf},
};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{
    error::{AppError, AppResult},
    paths::AppPaths,
    types::{
        is_valid_recipe_list_id, BenchmarkResult, CatalogManifest, Recipe, UiSettings,
        MAX_RECIPE_PINS, MAX_RECIPE_RECENT,
    },
};

#[derive(Clone, Debug, Deserialize, Serialize)]
struct SettingsDocument {
    schema_version: u32,
    ui: UiSettings,
    recipes: Vec<Recipe>,
}

/// The copy a Windows save keeps while it replaces the file (see `replace_settings_file`).
fn previous_copy(paths: &AppPaths) -> std::path::PathBuf {
    paths.settings.with_extension("json.previous")
}

/// The file the settings come from: the settings file, or, when a save stopped between
/// its renames and left none, the previous copy. Whatever this names is protected: it is
/// never replaced while it cannot be read.
fn effective_document_path(paths: &AppPaths) -> Option<std::path::PathBuf> {
    [paths.settings.clone(), previous_copy(paths)]
        .into_iter()
        .find(|path| path.exists())
}

pub fn has_existing_settings(paths: &AppPaths) -> bool {
    effective_document_path(paths).is_some() || paths.legacy_settings.exists()
}

pub fn load(paths: &AppPaths) -> (UiSettings, Vec<Recipe>) {
    let (settings, recipes, _) = load_at_start(paths);
    (settings, recipes)
}

pub fn load_at_start(paths: &AppPaths) -> (UiSettings, Vec<Recipe>, Option<String>) {
    // A save that stopped between its two renames leaves no settings file but the
    // previous copy, which holds the last complete settings.
    let loaded = effective_document_path(paths).and_then(|path| read_document_with_notice(&path));
    if let Some((mut document, faces_notice)) = loaded {
        adopt_automatic_video_format(&mut document.ui);
        adopt_v081_labs_defaults(&mut document.ui);
        adopt_legacy_photo_bit_depth(&mut document.ui);
        let catalog = crate::catalog::bundled_catalog().unwrap_or_else(|_| CatalogManifest {
            schema_version: 0,
            catalog_revision: String::new(),
            models: Vec::new(),
            video_models: Vec::new(),
            interpolation_models: Vec::new(),
            audio_models: Vec::new(),
            photo_models: Vec::new(),
            step_downloads: Vec::new(),
        });
        keep_runnable_step_stages(&mut document.ui, &catalog);
        drop_coming_soon_models(&mut document.ui, &catalog);
        keep_valid_recipe_lists(&mut document.ui);
        keep_valid_target_sizes(&mut document.ui, &mut document.recipes);
        if !document.ui.output_name_pattern.is_empty()
            && crate::name_pattern::validate_for_settings(&document.ui.output_name_pattern).is_err()
        {
            document.ui.output_name_pattern.clear();
        }
        for_portable_folders(paths, &mut document.ui, crate::portable_copy::resolved_path);
        return (document.ui, document.recipes, faces_notice);
    }

    let mut settings = UiSettings {
        output_directory: paths.default_output.to_string_lossy().into_owned(),
        ..UiSettings::default()
    };
    if paths.legacy_settings.exists() || effective_document_path(paths).is_some() {
        settings.privacy_choice_made = true;
        settings.automatic_device = false;
    }
    if effective_document_path(paths).is_some() {
        // The settings file exists but cannot be read (or a newer LocalSR wrote it). Its user
        // made the privacy choices and the setup is skipped, so the count and crash reports
        // stay off rather than coming back on with the defaults (bug hunt F10).
        settings.anonymous_update_count = false;
        settings.crash_reports = false;
    }
    if !is_future_schema(paths) {
        if let Ok(contents) = fs::read_to_string(&paths.legacy_settings) {
            if let Ok(value) = serde_json::from_str::<Value>(&contents) {
                import_legacy_settings(&mut settings, &value);
            }
        }
    }
    (settings, Vec::new(), None)
}

/// AV1 was the default before "auto" picked the fastest encoder (the Mac's
/// hardware HEVC). Move that default once; a later explicit AV1 choice stays.
fn adopt_automatic_video_format(settings: &mut UiSettings) {
    if !settings.automatic_video_format {
        if settings.video_codec == "av1" {
            settings.video_codec = "auto".into();
        }
        settings.automatic_video_format = true;
    }
}

/// Expand, Recover, Kandinsky ImageSR 2.0 Flash, Live ×2 and Suggestions became on by
/// default in 0.8.1 while automatic Suggest on open and hardware video decoding/encoding stay
/// opt-in. Adopt those five once for pre-0.8.1 settings files; a later explicit off choice stays.
fn adopt_v081_labs_defaults(settings: &mut UiSettings) {
    if !settings.labs_v081_defaults_adopted {
        settings.suggestions = true;
        settings.photo_recover = true;
        settings.photo_flash = true;
        settings.live_video = true;
        settings.expand = true;
        settings.labs_v081_defaults_adopted = true;
    }
}

/// A 0.7 settings file has only `output_bit_depth`, and it loads with `photo_bit_depth`
/// Automatic. `job_plan::resolve_photo_bit_depth` saves such a PNG or TIFF at 16 bits whatever
/// the photo, while the Bit depth row reads Automatic and promises 8 for an 8-bit photo
/// (bug hunt F2). Naming the 16 bits the file already saves at keeps every output the same and
/// makes the row say so.
fn adopt_legacy_photo_bit_depth(settings: &mut UiSettings) {
    if settings.photo_bit_depth == "auto"
        && settings.output_bit_depth == 16
        && matches!(settings.output_format.as_str(), "png" | "tif")
    {
        settings.photo_bit_depth = "16".into();
    }
}

fn is_coming_soon_model_id(catalog: &CatalogManifest, id: &str) -> bool {
    if id.is_empty() {
        return false;
    }
    catalog
        .models
        .iter()
        .chain(&catalog.step_downloads)
        .any(|model| model.is_coming_soon() && model.model_id == id)
        || crate::catalog::bundles(catalog)
            .any(|model| model.is_coming_soon() && model.model_id == id)
        || crate::editing::bundled_entries().is_ok_and(|entries| {
            entries
                .iter()
                .any(|model| model.is_coming_soon() && model.model_id == id)
        })
}

/// A stored setting that names a coming-soon stand-in is treated as missing.
fn drop_coming_soon_models(settings: &mut UiSettings, catalog: &CatalogManifest) {
    if is_coming_soon_model_id(catalog, &settings.selected_model_id) {
        settings.selected_model_id.clear();
    }
    if is_coming_soon_model_id(catalog, &settings.selected_video_model_id) {
        settings.selected_video_model_id = "frame_by_frame".into();
    }
    if is_coming_soon_model_id(catalog, &settings.edit_model_id) {
        settings.edit_model_id.clear();
    }
    if is_coming_soon_model_id(catalog, &settings.video_audio_model) {
        settings.video_audio_model.clear();
    }
    for stage in &mut settings.fix_stages {
        if is_coming_soon_model_id(catalog, &stage.model_id) {
            stage.model_id.clear();
        }
    }
    settings
        .preset_pins
        .retain(|_, model_id| !is_coming_soon_model_id(catalog, model_id));
}

/// A newer LocalSR may have saved steps, parameter values or step models this version does
/// not know; keeping them would make every later save of these settings fail its validation,
/// or leave a step waiting for a model this catalog cannot offer.
fn keep_runnable_step_stages(settings: &mut UiSettings, catalog: &CatalogManifest) {
    let steps = crate::steps::registry();
    let mut seen = std::collections::HashSet::new();
    settings.step_stages.retain(|stage| {
        let Ok(step) = steps.validate_step_stage(
            &stage.step,
            stage.params.as_ref(),
            stage.mask_path.as_deref(),
        ) else {
            return false;
        };
        let model_known = match stage.chosen_model() {
            None => true,
            Some(_) if !step.needs_model => false,
            Some(id) if step.native_bundle => {
                crate::editing::is_step_model(step.model_task.as_deref().unwrap_or_default(), id)
            }
            Some(_) => crate::job_plan::step_stage_model(catalog, step, stage).is_some(),
        };
        model_known && seen.insert(stage.step.clone())
    });
}

/// A target size this version cannot make (a newer LocalSR may allow other kinds or larger
/// sizes) is left out: keeping it would make every later save of these settings fail its
/// validation. The factor next to it stays.
fn keep_valid_target_sizes(settings: &mut UiSettings, recipes: &mut [Recipe]) {
    let valid = |target: &Option<crate::target_size::TargetSizeSetting>| {
        target
            .as_ref()
            .is_none_or(|target| target.validate().is_ok())
    };
    if !valid(&settings.target_size) {
        settings.target_size = None;
    }
    for recipe in recipes {
        if !valid(&recipe.target_size) {
            recipe.target_size = None;
        }
    }
}

/// A newer LocalSR may allow longer lists or other ids; keeping them would make every later
/// save of these settings fail its validation.
fn keep_valid_recipe_lists(settings: &mut UiSettings) {
    for (list, limit) in [
        (&mut settings.recipe_pins, MAX_RECIPE_PINS),
        (&mut settings.recipe_recent, MAX_RECIPE_RECENT),
    ] {
        let mut seen = std::collections::HashSet::new();
        list.retain(|id| is_valid_recipe_list_id(id) && seen.insert(id.clone()));
        list.truncate(limit);
    }
}

fn read_document(path: &Path) -> Option<SettingsDocument> {
    read_document_with_notice(path).map(|(doc, _)| doc)
}

fn read_document_with_notice(path: &Path) -> Option<(SettingsDocument, Option<String>)> {
    let contents = fs::read_to_string(path).ok()?;
    parse_document_with_notice(&contents)
}

fn parse_document_with_notice(contents: &str) -> Option<(SettingsDocument, Option<String>)> {
    let mut value: Value = serde_json::from_str(contents).ok()?;
    match value.get("schema_version")?.as_u64()? {
        1 => migrate_v1(&mut value)?,
        SCHEMA_VERSION => {}
        // A newer LocalSR wrote this; never read or overwrite it with defaults.
        _ => return None,
    }
    pin_the_first_recipes_of_an_older_file(&mut value);
    read_automatic_precision(&mut value);
    read_domain_content(&mut value);
    read_v070_format_and_edit_shims(&mut value);
    let faces_notice = drop_the_old_faces_step(&mut value);
    let preserved_appearance = value
        .get("ui")
        .and_then(Value::as_object)
        .and_then(|ui| ui.get("appearance"))
        .and_then(Value::as_str)
        .filter(|appearance| !crate::types::is_known_appearance(appearance))
        .map(str::to_owned);
    let mut doc: SettingsDocument = serde_json::from_value(value).ok()?;
    doc.ui.preserved_appearance = preserved_appearance;
    Some((doc, faces_notice))
}

/// The old fused Faces step (a face companion of the upscaler, `enable_face_model`) is gone: the
/// settings and each recipe lose its switch, its fidelity, its chip and its stage, and run
/// without it. The Faces step of 0.7.0 (`step_stages`) is a different thing and stays.
fn drop_the_old_faces_step(value: &mut Value) -> Option<String> {
    let had_active_old_faces = |holder: &serde_json::Map<String, Value>| {
        holder.get("enable_face_model").and_then(Value::as_bool) == Some(true)
            || holder
                .get("fixes")
                .and_then(Value::as_array)
                .is_some_and(|list| list.iter().any(|entry| entry.as_str() == Some("faces")))
            || holder
                .get("stages")
                .and_then(Value::as_array)
                .is_some_and(|list| {
                    list.iter()
                        .any(|entry| entry["kind"].as_str() == Some("face_restore"))
                })
    };
    let ui_had_old_faces = value
        .get("ui")
        .and_then(Value::as_object)
        .is_some_and(|ui| {
            had_active_old_faces(ui)
                && !ui
                    .get("step_stages")
                    .and_then(Value::as_array)
                    .is_some_and(|list| list.iter().any(|s| s["step"].as_str() == Some("faces")))
        });
    let affected_recipes: Vec<String> = value
        .get("recipes")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .filter(|recipe| had_active_old_faces(recipe))
        .filter_map(|recipe| recipe.get("name").and_then(Value::as_str))
        .filter(|name| !name.is_empty())
        .map(str::to_owned)
        .collect();

    let drop_from = |holder: &mut serde_json::Map<String, Value>| {
        holder.remove("enable_face_model");
        holder.remove("face_fidelity");
        for (key, kind) in [("fixes", None), ("stages", Some("face_restore"))] {
            if let Some(list) = holder.get_mut(key).and_then(Value::as_array_mut) {
                list.retain(|entry| match kind {
                    None => entry.as_str() != Some("faces"),
                    Some(kind) => entry["kind"].as_str() != Some(kind),
                });
            }
        }
    };
    for holder in precision_holders(value) {
        drop_from(holder);
    }

    match affected_recipes.as_slice() {
        [one] => Some(format!(
            "Faces changed in 0.7.0 and was removed from your preset \"{one}\". Turn on Faces under Finish when you want it."
        )),
        many if !many.is_empty() => {
            let names = many
                .iter()
                .map(|name| format!("\"{name}\""))
                .collect::<Vec<_>>()
                .join(", ");
            Some(format!(
                "Faces changed in 0.7.0 and was removed from your presets {names}. Turn on Faces under Finish when you want it."
            ))
        }
        _ if ui_had_old_faces => Some(
            "Faces changed in 0.7.0 and was turned off in your saved settings. Turn on Faces under Finish when you want it."
                .into(),
        ),
        _ => None,
    }
}

/// The file field that says the precision is Automatic. LocalSR 0.6 accepts only fp32, fp16
/// and bf16 and refuses every save and Start with "auto", so the file keeps 0.6's default
/// (fp32) in `precision` and the choice here. 0.6 ignores the field and drops it when it
/// saves, so the precision then chosen there is the one this version reads back.
const AUTOMATIC_PRECISION: &str = "precision_automatic";
/// What a file written for 0.6 holds in `precision` while the choice is Automatic.
const PRECISION_FOR_OLDER_VERSIONS: &str = "fp32";

/// The settings and each recipe, where `precision` is stored.
fn precision_holders(value: &mut Value) -> Vec<&mut serde_json::Map<String, Value>> {
    let mut holders = Vec::new();
    for (key, entry) in value.as_object_mut().into_iter().flatten() {
        match key.as_str() {
            "ui" => holders.extend(entry.as_object_mut()),
            "recipes" => holders.extend(
                entry
                    .as_array_mut()
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_object_mut),
            ),
            _ => {}
        }
    }
    holders
}

fn write_automatic_precision(value: &mut Value) {
    for holder in precision_holders(value) {
        if holder.get("precision").and_then(Value::as_str) == Some("auto") {
            holder.insert("precision".into(), PRECISION_FOR_OLDER_VERSIONS.into());
            holder.insert(AUTOMATIC_PRECISION.into(), Value::Bool(true));
        }
    }
}

fn read_automatic_precision(value: &mut Value) {
    for holder in precision_holders(value) {
        if holder.remove(AUTOMATIC_PRECISION) == Some(Value::Bool(true)) {
            holder.insert("precision".into(), "auto".into());
        }
    }
}

/// LocalSR 0.6 accepts only `""`, `"photo"` and `"illustration"` in `content`. Domain slots
/// added in 0.7 (`"film"`, `"old_video"`) are stored in `content_domain` while `content` keeps
/// `"photo"` on disk, so a downgrade to 0.6 still loads and saves cleanly.
const DOMAIN_CONTENT: &str = "content_domain";

fn write_domain_content(value: &mut Value) {
    for holder in precision_holders(value) {
        if let Some(domain @ ("film" | "old_video" | "astro" | "scan")) = holder
            .get("content")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .as_deref()
        {
            holder.insert(DOMAIN_CONTENT.into(), Value::String(domain.to_owned()));
            holder.insert("content".into(), "photo".into());
        }
    }
}

fn read_domain_content(value: &mut Value) {
    for holder in precision_holders(value) {
        if let Some(Value::String(domain)) = holder.remove(DOMAIN_CONTENT) {
            if matches!(domain.as_str(), "film" | "old_video" | "astro" | "scan") {
                holder.insert("content".into(), Value::String(domain));
            }
        }
    }
}

const OUTPUT_FORMAT_070: &str = "output_format_070";
const VIDEO_CONTAINER_070: &str = "video_container_070";
const VIDEO_CODEC_070: &str = "video_codec_070";
const CUSTOM_EDIT_FAMILY_070: &str = "family_070";
const INTERFACE_SCALE_080: &str = "interface_scale_080";
const EDIT_MAX_DIMENSION_080: &str = "edit_max_dimension_080";

fn v064_accepts_video_pair(container: &str, codec: &str) -> bool {
    let mac = cfg!(target_os = "macos");
    let valid_container = matches!(container, "" | "mp4" | "mkv") || (container == "mov" && mac);
    let valid_codec = matches!(
        codec,
        "" | "auto" | "av1" | "vp9" | "ffv1" | "h264" | "hevc"
    ) || (codec == "prores" && mac);
    valid_container
        && valid_codec
        && (codec != "ffv1" || container == "mkv")
        && (container != "mov" || matches!(codec, "hevc" | "prores"))
        && (codec != "prores" || container == "mov")
}

fn write_v070_format_and_edit_shims(value: &mut Value) {
    for holder in precision_holders(value) {
        if let Some(fmt @ ("dng" | "fits")) = holder
            .get("output_format")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .as_deref()
        {
            holder.insert(OUTPUT_FORMAT_070.into(), fmt.into());
            holder.insert("output_format".into(), "tif".into());
        }
        let container = holder
            .get("video_container")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let codec = holder
            .get("video_codec")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        if (!container.is_empty() || !codec.is_empty())
            && !v064_accepts_video_pair(&container, &codec)
        {
            holder.insert(VIDEO_CONTAINER_070.into(), container.into());
            holder.insert(VIDEO_CODEC_070.into(), codec.into());
            holder.insert("video_container".into(), "mp4".into());
            holder.insert("video_codec".into(), "auto".into());
        }
    }
    if let Some(ui) = value.get_mut("ui").and_then(Value::as_object_mut) {
        if ui.get("interface_scale").and_then(Value::as_u64) == Some(150) {
            ui.insert(INTERFACE_SCALE_080.into(), 150u64.into());
            ui.insert("interface_scale".into(), 125u64.into());
        }
    }
    // Automatic (0) is new in 0.8.0; 0.7.x refuses it in settings and in Edit recipes.
    for holder in precision_holders(value) {
        if holder.get("edit_max_dimension").and_then(Value::as_u64) == Some(0) {
            holder.insert(EDIT_MAX_DIMENSION_080.into(), 0u64.into());
            holder.insert("edit_max_dimension".into(), 512u64.into());
        }
    }
    if let Some(custom) = value
        .get_mut("ui")
        .and_then(|ui| ui.get_mut("custom_edit_model"))
        .and_then(Value::as_object_mut)
    {
        if let Some(family) = custom
            .get("family")
            .and_then(Value::as_str)
            .filter(|f| {
                !matches!(
                    *f,
                    "" | "qwen-image-edit-2511"
                        | "qwen-image-2.1"
                        | "flux2-klein"
                        | "mage-flow-edit-turbo"
                )
            })
            .map(str::to_owned)
        {
            custom.insert(CUSTOM_EDIT_FAMILY_070.into(), family.into());
            custom.insert("family".into(), "".into());
        }
    }
}

fn read_v070_format_and_edit_shims(value: &mut Value) {
    for holder in precision_holders(value) {
        if let Some(Value::String(fmt)) = holder.remove(OUTPUT_FORMAT_070) {
            if matches!(fmt.as_str(), "dng" | "fits") {
                holder.insert("output_format".into(), fmt.into());
            }
        }
        let saved_container = holder.remove(VIDEO_CONTAINER_070);
        let saved_codec = holder.remove(VIDEO_CODEC_070);
        if let (Some(Value::String(container)), Some(Value::String(codec))) =
            (saved_container, saved_codec)
        {
            if matches!(container.as_str(), "" | "mp4" | "mkv" | "mov" | "sequence")
                && matches!(
                    codec.as_str(),
                    "" | "auto"
                        | "av1"
                        | "vp9"
                        | "ffv1"
                        | "h264"
                        | "hevc"
                        | "prores"
                        | "prores_hq"
                        | "png16"
                        | "tiff16"
                )
            {
                holder.insert("video_container".into(), container.into());
                holder.insert("video_codec".into(), codec.into());
            }
        }
    }
    if let Some(ui) = value.get_mut("ui").and_then(Value::as_object_mut) {
        if ui.remove(INTERFACE_SCALE_080).and_then(|v| v.as_u64()) == Some(150) {
            ui.insert("interface_scale".into(), 150u64.into());
        }
    }
    for holder in precision_holders(value) {
        if holder
            .remove(EDIT_MAX_DIMENSION_080)
            .and_then(|v| v.as_u64())
            == Some(0)
        {
            holder.insert("edit_max_dimension".into(), 0u64.into());
        }
    }
    if let Some(custom) = value
        .get_mut("ui")
        .and_then(|ui| ui.get_mut("custom_edit_model"))
        .and_then(Value::as_object_mut)
    {
        if let Some(Value::String(family)) = custom.remove(CUSTOM_EDIT_FAMILY_070) {
            if crate::editing::find_family_spec(&family).is_some() {
                custom.insert("family".into(), family.into());
            }
        }
    }
}

/// Before pins, the Presets menu gave its shortcuts to the first recipes in storage order.
/// A file from then pins those, so Cmd+3 to Cmd+9 keep their targets. An empty list that
/// was saved stays empty.
fn pin_the_first_recipes_of_an_older_file(value: &mut Value) {
    let first: Vec<Value> = value
        .get("recipes")
        .and_then(Value::as_array)
        .map(|recipes| {
            recipes
                .iter()
                .take(crate::native_menu::SHORTCUT_PINS)
                .filter_map(|recipe| recipe.get("id")?.as_str())
                .map(|id| Value::String(id.to_owned()))
                .collect()
        })
        .unwrap_or_default();
    if let Some(ui) = value.get_mut("ui").and_then(Value::as_object_mut) {
        ui.entry("recipe_pins").or_insert(Value::Array(first));
    }
}

/// Schema 2 replaced the single `preprocess_model_id` with the ordered `fix_stages`.
const SCHEMA_VERSION: u64 = 2;

/// Version 1 ran at most one fix: the resolved `preprocess_model_id` before an upscale, or
/// in Restore the selected model when a chip was on. Only that becomes a fix stage; the old
/// chip list is not an execution list, so nothing else is made up from it. Edit left the
/// image task's setup in place, so it migrates as the task it came from.
fn migrate_v1(value: &mut Value) -> Option<()> {
    let ui = value.get_mut("ui")?.as_object_mut()?;
    if !ui.contains_key("fix_stages") {
        let text = |key: &str| ui.get(key).and_then(Value::as_str).unwrap_or("").to_owned();
        let chips: Vec<String> = ui
            .get("fixes")
            .and_then(Value::as_array)
            .map(|fixes| {
                fixes
                    .iter()
                    .filter_map(Value::as_str)
                    .filter(|fix| crate::steps::registry().is_valid_fix_stage(fix))
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default();
        let catalog = crate::catalog::bundled_catalog().ok()?;
        let model_fixes = |id: &str| -> Vec<String> {
            catalog
                .models
                .iter()
                .find(|model| {
                    !model.is_coming_soon() && model.model_id == id && model.native_scale == 1
                })
                .map(|model| model.fixes.clone())
                .unwrap_or_default()
        };
        // Restore's model was the fix itself when a chip it fixes was on.
        let restore = || {
            let id = text("selected_model_id");
            let fixes = model_fixes(&id);
            chips
                .iter()
                .find(|chip| fixes.contains(chip))
                .map(|fix| (fix.clone(), id))
        };
        let upscale = || {
            let id = text("preprocess_model_id");
            let fixes = model_fixes(&id);
            // The chip names the problem; a model that fixes it, or a model the catalog
            // no longer lists, keeps that name. Otherwise the model's own problem does.
            let fix = chips
                .iter()
                .find(|chip| fixes.is_empty() || fixes.contains(chip))
                .or_else(|| fixes.first())
                .cloned();
            fix.filter(|_| !id.is_empty()).map(|fix| (fix, id))
        };
        let stage = match text("task").as_str() {
            "video" => None,
            "denoise" => restore(),
            "upscale" => upscale(),
            // Edit kept the image task's model and chips for the way back. Only Restore
            // selects a 1x model, so that model says which task Edit came from.
            _ if !model_fixes(&text("selected_model_id")).is_empty() => restore(),
            _ => upscale(),
        };
        let stages = stage
            .map(|(fix, model_id)| serde_json::json!([{"fix": fix, "model_id": model_id}]))
            .unwrap_or_else(|| serde_json::json!([]));
        ui.insert("fix_stages".into(), stages);
    }
    // The chips now show the fixes that run, plus Faces.
    let mut fixes: Vec<Value> = ui
        .get("fix_stages")?
        .as_array()?
        .iter()
        .map(|stage| stage.get("fix").cloned().unwrap_or(Value::Null))
        .collect();
    if ui
        .get("fixes")
        .and_then(Value::as_array)
        .is_some_and(|old| old.iter().any(|fix| fix == "faces"))
    {
        fixes.push(Value::String("faces".into()));
    }
    ui.insert("fixes".into(), Value::Array(fixes));
    ui.remove("preprocess_model_id");
    value["schema_version"] = Value::from(SCHEMA_VERSION);
    Some(())
}

fn import_legacy_settings(settings: &mut UiSettings, value: &Value) {
    let Some(object) = value.as_object() else {
        return;
    };
    if let Some(value) = object.get("selected_model_id").and_then(Value::as_str) {
        settings.selected_model_id = value.into();
    }
    if let Some(value) = object.get("custom_model_path").and_then(Value::as_str) {
        settings.custom_model_path = value.into();
    }
    if let Some(value) = object.get("output_directory").and_then(Value::as_str) {
        settings.output_directory = value.into();
    }
    for (key, target) in [
        ("output_scale", &mut settings.output_scale),
        ("jpeg_quality", &mut settings.jpeg_quality),
        ("tile_size", &mut settings.tile_size),
        ("halo", &mut settings.halo),
    ] {
        if let Some(value) = object.get(key).and_then(Value::as_u64) {
            *target = value as u32;
        }
    }
    for (key, target) in [
        ("preserve_metadata", &mut settings.preserve_metadata),
        ("safe_memory", &mut settings.safe_memory),
    ] {
        if let Some(value) = object.get(key).and_then(Value::as_bool) {
            *target = value;
        }
    }
    if let Some(value) = object.get("device_id").and_then(Value::as_str) {
        settings.device_id = value.into();
    }
    if let Some(value) = object.get("precision").and_then(Value::as_str) {
        settings.precision = value.into();
    }
    if let Some(index) = object.get("format_index").and_then(Value::as_u64) {
        settings.output_format = ["png", "jpg", "tif", "webp"]
            .get(index as usize)
            .copied()
            .unwrap_or("png")
            .into();
    }
}

fn lexical_clean_path(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

fn resolve_with_missing_tail(path: &Path) -> PathBuf {
    let cleaned = lexical_clean_path(path);
    if let Ok(canonical) = fs::canonicalize(&cleaned) {
        return lexical_clean_path(&canonical);
    }
    let mut tail: Vec<std::ffi::OsString> = Vec::new();
    let mut probe = cleaned.as_path();
    while let Some(name) = probe.file_name() {
        tail.push(name.to_os_string());
        let Some(parent) = probe.parent() else {
            break;
        };
        if let Ok(canonical) = fs::canonicalize(parent) {
            let mut resolved = lexical_clean_path(&canonical);
            for part in tail.into_iter().rev() {
                resolved.push(part);
            }
            return resolved;
        }
        probe = parent;
    }
    cleaned
}

fn strip_windows_verbatim(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let text = path.to_string_lossy();
        if let Some(unc) = text
            .strip_prefix(r"\\?\UNC\")
            .or_else(|| text.strip_prefix(r"\\?\unc\"))
        {
            return PathBuf::from(format!(r"\\{unc}"));
        }
        if let Some(rest) = text.strip_prefix(r"\\?\") {
            return PathBuf::from(rest);
        }
    }
    path.to_path_buf()
}

fn path_is_within(candidate: &Path, root: &Path) -> bool {
    let cand = lexical_clean_path(&strip_windows_verbatim(candidate));
    let base = lexical_clean_path(&strip_windows_verbatim(root));
    if cand.as_os_str().is_empty() || base.as_os_str().is_empty() {
        return false;
    }
    #[cfg(windows)]
    {
        let c: Vec<String> = cand
            .components()
            .map(|part| part.as_os_str().to_string_lossy().to_lowercase())
            .collect();
        let b: Vec<String> = base
            .components()
            .map(|part| part.as_os_str().to_string_lossy().to_lowercase())
            .collect();
        !b.is_empty() && c.len() >= b.len() && c[..b.len()] == b[..]
    }
    #[cfg(not(windows))]
    {
        cand.starts_with(&base)
    }
}

/// True when `candidate` equals or lies inside `engine_dir` (lexically or after resolving
/// symlinks/junctions along existing ancestors).
pub(crate) fn is_inside_engine_dir(candidate: &Path, engine_dir: &Path) -> bool {
    if path_is_within(candidate, engine_dir) {
        return true;
    }
    let resolved_candidate = resolve_with_missing_tail(candidate);
    let resolved_engine = resolve_with_missing_tail(engine_dir);
    path_is_within(&resolved_candidate, &resolved_engine)
}

/// The install `engine/` directories that uninstall/update own and may overwrite or clean.
pub(crate) fn install_engine_roots(bundled_engine_exe: Option<&Path>) -> Vec<PathBuf> {
    let mut roots = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            roots.push(parent.join("engine"));
        }
    }
    if let Some(dir) = bundled_engine_exe.and_then(Path::parent) {
        if !roots.iter().any(|existing| existing == dir) {
            roots.push(dir.to_path_buf());
        }
    }
    roots
}

pub(crate) fn state_engine_roots(state: &crate::state::AppState) -> Vec<PathBuf> {
    let bundled = crate::state::lock(&state.bundled_engine_path)
        .ok()
        .and_then(|guard| guard.clone());
    install_engine_roots(bundled.as_deref())
}

pub(crate) fn reject_engine_folder(
    path: &Path,
    label: &str,
    engine_roots: &[PathBuf],
) -> AppResult<()> {
    if path.as_os_str().is_empty() {
        return Ok(());
    }
    if engine_roots
        .iter()
        .any(|root| is_inside_engine_dir(path, root))
    {
        return Err(AppError::Validation(format!(
            "The {label} cannot be inside LocalSR's engine folder. Choose a folder outside the application directory."
        )));
    }
    Ok(())
}

pub(crate) fn validate_user_folders_against_engine(
    settings: &UiSettings,
    engine_roots: &[PathBuf],
) -> AppResult<()> {
    if !settings.output_directory.trim().is_empty() {
        reject_engine_folder(
            Path::new(&settings.output_directory),
            "output folder",
            engine_roots,
        )?;
    }
    if !settings.model_directory.trim().is_empty() {
        reject_engine_folder(
            Path::new(&settings.model_directory),
            "model folder",
            engine_roots,
        )?;
    }
    Ok(())
}

pub fn save(paths: &AppPaths, settings: &UiSettings, recipes: &[Recipe]) -> AppResult<()> {
    // Never overwrite an unreadable or future-version document with defaults. A version-1
    // file is kept by the profile backup taken when this version first started.
    if is_future_schema(paths) {
        return Ok(());
    }
    if needs_recovery(paths) {
        return Err(AppError::Config("Settings need recovery. The original file has been preserved; open Check for Updates… and press Recover settings before saving changes.".into()));
    }
    validate_user_folders_against_engine(settings, &install_engine_roots(None))?;
    fs::create_dir_all(&paths.next_root)?;
    let mut ui = settings.clone();
    for_portable_folders(paths, &mut ui, crate::portable_copy::stored_path);
    let document = SettingsDocument {
        schema_version: SCHEMA_VERSION as u32,
        ui,
        recipes: recipes.to_vec(),
    };
    let mut value = serde_json::to_value(&document)?;
    if let (Some(raw), Some(ui_obj)) = (
        settings
            .preserved_appearance
            .as_deref()
            .filter(|_| settings.appearance == "system"),
        value.get_mut("ui").and_then(Value::as_object_mut),
    ) {
        ui_obj.insert("appearance".into(), Value::String(raw.to_owned()));
    }
    if let Some(existing_top) = effective_document_path(paths)
        .and_then(|path| fs::read_to_string(path).ok())
        .and_then(|contents| serde_json::from_str::<Value>(&contents).ok())
        .and_then(|existing| existing.as_object().cloned())
    {
        if let Some(target_top) = value.as_object_mut() {
            for (key, entry) in existing_top {
                if !matches!(key.as_str(), "schema_version" | "ui" | "recipes") {
                    target_top.entry(key).or_insert(entry);
                }
            }
        }
    }
    write_automatic_precision(&mut value);
    write_domain_content(&mut value);
    write_v070_format_and_edit_shims(&mut value);
    let bytes = serde_json::to_vec_pretty(&value)?;
    let temporary = paths.settings.with_extension("json.tmp");
    write_and_replace_settings_file(&temporary, &paths.settings, &bytes)?;
    Ok(())
}

/// The settings in memory name folders in full. In a portable copy the file keeps the Save
/// to folder and the model folder relative to the data folder when they are inside the
/// portable folder, so they move with it (`portable_copy::stored_path`); `convert` turns one
/// way or the other.
fn for_portable_folders(
    paths: &AppPaths,
    settings: &mut UiSettings,
    convert: fn(&crate::portable_copy::PortableCopy, &str) -> String,
) {
    let Some(copy) = paths.portable_copy.as_ref() else {
        return;
    };
    for folder in [
        &mut settings.output_directory,
        &mut settings.model_directory,
    ] {
        *folder = convert(copy, folder);
    }
}

pub fn is_future_schema(paths: &AppPaths) -> bool {
    effective_document_path(paths)
        .and_then(|path| fs::read_to_string(path).ok())
        .and_then(|contents| serde_json::from_str::<Value>(&contents).ok())
        .and_then(|value| value.get("schema_version")?.as_u64())
        .is_some_and(|version| version > SCHEMA_VERSION)
}

pub fn needs_recovery(paths: &AppPaths) -> bool {
    !is_future_schema(paths)
        && effective_document_path(paths).is_some_and(|path| read_document(&path).is_none())
}

pub fn recover_defaults(paths: &AppPaths) -> AppResult<()> {
    let Some(unreadable) = effective_document_path(paths).filter(|_| needs_recovery(paths)) else {
        return Ok(());
    };
    let backup = paths
        .next_root
        .join(format!("settings.recovery-{}.json", uuid::Uuid::new_v4()));
    fs::rename(unreadable, backup)?;
    Ok(())
}

pub fn load_benchmark(paths: &AppPaths) -> Option<BenchmarkResult> {
    let contents = fs::read_to_string(&paths.benchmark).ok()?;
    serde_json::from_str(&contents).ok()
}

pub fn save_benchmark(paths: &AppPaths, result: &BenchmarkResult) -> AppResult<()> {
    fs::create_dir_all(&paths.next_root)?;
    let temporary = paths.benchmark.with_extension("json.tmp");
    let bytes = serde_json::to_vec_pretty(result)?;
    write_and_replace_settings_file(&temporary, &paths.benchmark, &bytes)?;
    Ok(())
}

fn write_and_replace_settings_file(
    temporary: &Path,
    destination: &Path,
    bytes: &[u8],
) -> AppResult<()> {
    {
        let mut file = fs::File::create(temporary)?;
        file.write_all(bytes)?;
        file.flush()?;
    }
    crate::update_storage::sync_file(temporary)?;
    replace_settings_file(temporary, destination)?;
    if let Some(parent) = destination.parent() {
        crate::update_storage::sync_dir(parent)?;
    }
    Ok(())
}

#[cfg(not(windows))]
fn replace_settings_file(temporary: &Path, destination: &Path) -> std::io::Result<()> {
    fs::rename(temporary, destination)
}

#[cfg(windows)]
fn replace_settings_file(temporary: &Path, destination: &Path) -> std::io::Result<()> {
    // Windows does not replace an existing destination with rename(). Keep a
    // recoverable previous copy until the new document is in place.
    let backup = destination.with_extension("json.previous");
    let had_destination = destination.is_file();
    if had_destination {
        if backup.exists() {
            fs::remove_file(&backup)?;
        }
        fs::rename(destination, &backup)?;
    }
    if let Err(error) = fs::rename(temporary, destination) {
        if had_destination {
            let _ = fs::rename(&backup, destination);
        }
        return Err(error);
    }
    if had_destination {
        let _ = fs::remove_file(backup);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn privacy_choice_is_pending_only_for_a_fresh_install() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        assert!(!load(&paths).0.privacy_choice_made);
        fs::create_dir_all(paths.settings.parent().unwrap()).unwrap();
        fs::write(
            &paths.settings,
            r#"{"schema_version":2,"ui":{},"recipes":[]}"#,
        )
        .unwrap();
        assert!(load(&paths).0.privacy_choice_made);
    }

    #[test]
    fn settings_and_recipes_saved_with_the_old_faces_step_load_without_it() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(
            &paths.settings,
            serde_json::json!({
                "schema_version": 2,
                "ui": {
                    "task": "upscale", "enable_face_model": true, "face_fidelity": 40,
                    "fixes": ["noise", "faces"],
                    "step_stages": [{"step": "faces", "model_id": "localsr_faces_x1"}]
                },
                "recipes": [{
                    "id": "portrait", "name": "Portrait", "task": "upscale", "model_id": "span_photo_x4",
                    "output_scale": 4, "tile_size": 256, "halo": 32, "precision": "fp32",
                    "safe_memory": true,
                    "enable_face_model": true, "face_fidelity": 70, "fixes": ["faces"],
                    "stages": [
                        {"kind": "upscale", "model_id": "span_photo_x4"},
                        {"kind": "face_restore", "model_id": "a_face_model", "fidelity": 0.7}
                    ]
                }]
            })
            .to_string(),
        )
        .unwrap();
        let (settings, recipes) = load(&paths);
        assert!(!settings.fixes.iter().any(|fix| fix == "faces"));
        // The Faces step of 0.7.0 is a different thing and stays.
        assert!(settings
            .step_stages
            .iter()
            .any(|stage| stage.step == "faces"));
        assert!(recipes[0].fixes.is_empty());
        assert_eq!(
            recipes[0]
                .stages
                .iter()
                .map(|stage| stage.kind.as_str())
                .collect::<Vec<_>>(),
            ["upscale"]
        );
        // Saved again, the old fields are gone from the file.
        save(&paths, &settings, &recipes).unwrap();
        let saved = fs::read_to_string(&paths.settings).unwrap();
        assert!(!saved.contains("enable_face_model") && !saved.contains("face_fidelity"));
        assert!(!saved.contains("face_restore"));
    }

    #[test]
    fn completion_sound_defaults_off_and_round_trips_in_schema_two() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(
            &paths.settings,
            r#"{"schema_version":2,"ui":{},"recipes":[]}"#,
        )
        .unwrap();
        let (mut settings, recipes) = load(&paths);
        assert!(!settings.completion_sound);
        settings.completion_sound = true;
        save(&paths, &settings, &recipes).unwrap();
        assert!(load(&paths).0.completion_sound);
    }

    #[test]
    fn menu_bar_and_finish_notifications_default_on_and_round_trip() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        assert!(load(&paths).0.show_in_menu_bar);
        assert!(load(&paths).0.notify_on_finish);

        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(
            &paths.settings,
            r#"{"schema_version":2,"ui":{},"recipes":[]}"#,
        )
        .unwrap();
        let (mut settings, recipes) = load(&paths);
        assert!(settings.show_in_menu_bar);
        assert!(settings.notify_on_finish);
        assert!(settings.menu_bar_icon_monochrome);
        assert!(settings.auto_cache_cleanup);

        settings.show_in_menu_bar = false;
        settings.notify_on_finish = false;
        settings.menu_bar_icon_monochrome = false;
        settings.auto_cache_cleanup = false;
        save(&paths, &settings, &recipes).unwrap();
        let (reloaded, _) = load(&paths);
        assert!(!reloaded.show_in_menu_bar);
        assert!(!reloaded.notify_on_finish);
        assert!(!reloaded.menu_bar_icon_monochrome);
        assert!(!reloaded.auto_cache_cleanup);
    }

    #[test]
    fn appearance_defaults_round_trips_and_rejects_unknown_values() {
        let defaults: UiSettings = serde_json::from_str("{}").unwrap();
        assert_eq!(defaults.appearance, "dark");
        assert!(!defaults.colour_blind_palette);
        let settings = UiSettings {
            appearance: "system".into(),
            colour_blind_palette: true,
            ..defaults
        };
        let restored: UiSettings =
            serde_json::from_str(&serde_json::to_string(&settings).unwrap()).unwrap();
        assert_eq!(restored.appearance, "system");
        assert!(restored.colour_blind_palette);
        let unknown: UiSettings = serde_json::from_str(r#"{"appearance":"sepia"}"#).unwrap();
        assert_eq!(unknown.appearance, "system");
    }

    #[test]
    fn custom_themes_from_090_load_as_system_and_survive_round_trip_saves() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        fs::create_dir_all(&paths.next_root).unwrap();

        let theme_id = "11111111-2222-4333-8444-555555555555";
        let custom_themes = serde_json::json!([
            {
                "id": theme_id,
                "format": "localsr-theme",
                "version": 1,
                "name": "Harbour night",
                "based_on": "dark",
                "colours": {
                    "background": "#0d1420",
                    "panels": "#131c2b",
                    "text": "#e6ecf5",
                    "accent": "#e0a030"
                },
                "contrast": "standard",
                "shape": { "corners": "default", "edges": "flat", "density": "default" },
                "font_hint": "plex"
            }
        ]);
        let doc_090 = serde_json::json!({
            "schema_version": SCHEMA_VERSION,
            "future_top_level": { "flag": true },
            "ui": {
                "appearance": "custom",
                "custom_theme_id": theme_id,
                "custom_themes": custom_themes,
                "tile_size": 256
            },
            "recipes": []
        });
        fs::write(
            &paths.settings,
            serde_json::to_vec_pretty(&doc_090).unwrap(),
        )
        .unwrap();

        let (mut loaded, recipes) = load(&paths);
        assert_eq!(loaded.appearance, "system");
        assert_eq!(loaded.preserved_appearance.as_deref(), Some("custom"));
        assert_eq!(loaded.extra["custom_theme_id"], theme_id);
        assert_eq!(loaded.extra["custom_themes"], custom_themes);

        // Saving an unrelated setting keeps appearance="custom", custom_themes and top-level keys.
        loaded.tile_size = 512;
        save(&paths, &loaded, &recipes).unwrap();
        let raw_after: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        assert_eq!(
            raw_after["future_top_level"],
            serde_json::json!({ "flag": true })
        );
        assert_eq!(raw_after["ui"]["appearance"], "custom");
        assert_eq!(raw_after["ui"]["custom_theme_id"], theme_id);
        assert_eq!(raw_after["ui"]["custom_themes"], custom_themes);
        assert_eq!(raw_after["ui"]["tile_size"], 512);

        // A second load still treats the unknown appearance as Match system.
        let (reloaded, _) = load(&paths);
        assert_eq!(reloaded.appearance, "system");
        assert_eq!(reloaded.preserved_appearance.as_deref(), Some("custom"));
        assert_eq!(reloaded.extra["custom_themes"], custom_themes);
    }

    #[test]
    fn contrast_and_viewer_background_default_round_trip_and_reject_unknown_values() {
        let defaults: UiSettings = serde_json::from_str("{}").unwrap();
        assert_eq!(defaults.contrast, "system");
        assert_eq!(defaults.viewer_background, "checker");
        let settings = UiSettings {
            contrast: "high".into(),
            viewer_background: "grey".into(),
            ..defaults
        };
        let restored: UiSettings =
            serde_json::from_str(&serde_json::to_string(&settings).unwrap()).unwrap();
        assert_eq!(restored.contrast, "high");
        assert_eq!(restored.viewer_background, "grey");
        let unknown: UiSettings =
            serde_json::from_str(r#"{"contrast":"max","viewer_background":"pink"}"#).unwrap();
        assert_eq!(unknown.contrast, "system");
        assert_eq!(unknown.viewer_background, "checker");
    }

    #[test]
    fn language_defaults_round_trips_and_rejects_unknown_values() {
        let defaults: UiSettings = serde_json::from_str("{}").unwrap();
        assert_eq!(defaults.language, "system");
        let settings = UiSettings {
            language: "de".into(),
            ..defaults
        };
        let restored: UiSettings =
            serde_json::from_str(&serde_json::to_string(&settings).unwrap()).unwrap();
        assert_eq!(restored.language, "de");
        let ja_settings = UiSettings {
            language: "ja".into(),
            ..restored
        };
        let restored_ja: UiSettings =
            serde_json::from_str(&serde_json::to_string(&ja_settings).unwrap()).unwrap();
        assert_eq!(restored_ja.language, "ja");
        let unknown: UiSettings = serde_json::from_str(r#"{"language":"klingon"}"#).unwrap();
        assert_eq!(unknown.language, "system");
    }

    #[test]
    fn accent_defaults_round_trips_and_rejects_unknown_values() {
        let defaults: UiSettings = serde_json::from_str("{}").unwrap();
        assert_eq!(defaults.accent, "system");
        let settings = UiSettings {
            accent: "localsr".into(),
            ..defaults
        };
        let restored: UiSettings =
            serde_json::from_str(&serde_json::to_string(&settings).unwrap()).unwrap();
        assert_eq!(restored.accent, "localsr");
        let unknown: UiSettings = serde_json::from_str(r#"{"accent":"pink"}"#).unwrap();
        assert_eq!(unknown.accent, "system");
    }

    #[test]
    fn custom_accent_migrates_old_files_round_trips_and_falls_back_safely() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        fs::create_dir_all(&paths.next_root).unwrap();

        // 1. Old settings file without accent_custom loads unchanged.
        let old_doc = serde_json::json!({
            "schema_version": SCHEMA_VERSION,
            "ui": {
                "appearance": "dark",
                "accent": "localsr"
            },
            "recipes": []
        });
        fs::write(
            &paths.settings,
            serde_json::to_vec_pretty(&old_doc).unwrap(),
        )
        .unwrap();
        let (loaded_old, _) = load(&paths);
        assert_eq!(loaded_old.accent, "localsr");
        let loaded_old_json = serde_json::to_value(&loaded_old).unwrap();
        assert_eq!(loaded_old_json["accent_custom"], "#2968de");

        // 2. Settings file with custom accent and uppercase hex round-trips cleanly.
        let custom_doc = serde_json::json!({
            "schema_version": SCHEMA_VERSION,
            "ui": {
                "appearance": "black",
                "accent": "custom",
                "accent_custom": "#E04890"
            },
            "recipes": []
        });
        fs::write(
            &paths.settings,
            serde_json::to_vec_pretty(&custom_doc).unwrap(),
        )
        .unwrap();
        let (loaded_custom, recipes) = load(&paths);
        assert_eq!(loaded_custom.accent, "custom");
        assert_eq!(
            serde_json::to_value(&loaded_custom).unwrap()["accent_custom"],
            "#e04890"
        );
        save(&paths, &loaded_custom, &recipes).unwrap();
        let (reloaded, _) = load(&paths);
        assert_eq!(reloaded.accent, "custom");
        assert_eq!(
            serde_json::to_value(&reloaded).unwrap()["accent_custom"],
            "#e04890"
        );

        // 3. Unknown future accent and invalid hex fall back safely.
        let future_unknown: UiSettings =
            serde_json::from_str(r#"{"accent":"gradient","accent_custom":"not-a-hex"}"#).unwrap();
        assert_eq!(future_unknown.accent, "system");
        assert_eq!(
            serde_json::to_value(&future_unknown).unwrap()["accent_custom"],
            "#2968de"
        );
        let short_hex: UiSettings =
            serde_json::from_str(r##"{"accent":"custom","accent_custom":"#fff"}"##).unwrap();
        assert_eq!(short_hex.accent, "custom");
        assert_eq!(short_hex.accent_custom, "#2968de");
        let null_hex: UiSettings =
            serde_json::from_str(r#"{"accent":"custom","accent_custom":null}"#).unwrap();
        assert_eq!(null_hex.accent, "custom");
        assert_eq!(null_hex.accent_custom, "#2968de");
    }

    #[test]
    fn interface_font_defaults_round_trips_lexend_and_falls_back_to_plex() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        fs::create_dir_all(&paths.next_root).unwrap();

        let defaults: UiSettings = serde_json::from_str("{}").unwrap();
        assert_eq!(defaults.interface_font, "plex");

        for font in ["plex", "legible", "lexend"] {
            let settings = UiSettings {
                interface_font: font.into(),
                ..defaults.clone()
            };
            save(&paths, &settings, &[]).unwrap();
            let (reloaded, _) = load(&paths);
            assert_eq!(reloaded.interface_font, font);
        }

        let unknown: UiSettings =
            serde_json::from_str(r#"{"interface_font":"comic-sans"}"#).unwrap();
        assert_eq!(unknown.interface_font, "plex");
    }

    #[test]
    fn preview_patch_settings_default_for_older_files_and_refuse_unknown_values() {
        let older: UiSettings = serde_json::from_str("{}").unwrap();
        assert_eq!(older.preview_patch, "auto");
        assert!(!older.preview_patch_shown);
        let unknown: UiSettings = serde_json::from_str(r#"{"preview_patch":"sometimes"}"#).unwrap();
        assert_eq!(unknown.preview_patch, "auto");
        let chosen: UiSettings =
            serde_json::from_str(r#"{"preview_patch":"off","preview_patch_shown":true}"#).unwrap();
        assert_eq!(chosen.preview_patch, "off");
        assert!(chosen.preview_patch_shown);
    }

    #[test]
    fn edit_expert_settings_default_load_from_older_files_and_round_trip() {
        let defaults: UiSettings = serde_json::from_str("{}").unwrap();
        assert_eq!(defaults.edit_text_encoder, "auto");
        assert_eq!(defaults.edit_vae, "auto");
        assert_eq!(defaults.edit_vram_limit_mb, 0);
        assert!(!defaults.edit_allow_any_size);
        assert!(!defaults.edit_allow_over_minimum);

        let settings = UiSettings {
            edit_text_encoder: "cpu".into(),
            edit_vae: "gpu".into(),
            edit_vram_limit_mb: 8192,
            edit_allow_any_size: true,
            edit_allow_over_minimum: true,
            ..defaults
        };
        let restored: UiSettings =
            serde_json::from_str(&serde_json::to_string(&settings).unwrap()).unwrap();
        assert_eq!(restored.edit_text_encoder, "cpu");
        assert_eq!(restored.edit_vae, "gpu");
        assert_eq!(restored.edit_vram_limit_mb, 8192);
        assert!(restored.edit_allow_any_size);
        assert!(restored.edit_allow_over_minimum);
    }

    #[test]
    fn new_installs_start_with_the_count_and_crash_reports_on_and_saved_choices_stay() {
        assert!(UiSettings::default().anonymous_update_count);
        assert!(UiSettings::default().crash_reports);
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        assert!(load(&paths).0.anonymous_update_count);
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(
            &paths.settings,
            r#"{"schema_version":2,"ui":{"anonymous_update_count":false},"recipes":[]}"#,
        )
        .unwrap();
        let (saved, _) = load(&paths);
        assert!(!saved.anonymous_update_count);
        // A settings file from before crash reports existed: its user never saw the choice.
        assert!(!saved.crash_reports);
    }

    #[test]
    fn an_unreadable_settings_file_keeps_the_count_and_crash_reports_off() {
        for contents in [
            "{ not json".to_owned(),
            r#"{"schema_version":99,"ui":{},"recipes":[]}"#.to_owned(),
        ] {
            let directory = tempfile::tempdir().unwrap();
            let paths = AppPaths::under(directory.path());
            fs::create_dir_all(&paths.next_root).unwrap();
            fs::write(&paths.settings, &contents).unwrap();
            let (settings, _) = load(&paths);
            assert!(settings.privacy_choice_made, "{contents}");
            assert!(!settings.anonymous_update_count, "{contents}");
            assert!(!settings.crash_reports, "{contents}");
            // The file itself is left as it was.
            assert_eq!(fs::read_to_string(&paths.settings).unwrap(), contents);
        }
    }

    #[test]
    fn settings_are_read_from_the_previous_copy_when_a_save_stopped_between_its_renames() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let saved = UiSettings {
            tile_size: 192,
            ..UiSettings::default()
        };
        save(&paths, &saved, &[]).unwrap();
        fs::rename(&paths.settings, previous_copy(&paths)).unwrap();
        assert_eq!(load(&paths).0.tile_size, 192);
        // A settings file that exists but cannot be read is never replaced by the old copy.
        fs::write(&paths.settings, b"{ cut off").unwrap();
        assert_ne!(load(&paths).0.tile_size, 192);
        assert!(needs_recovery(&paths));
    }

    #[test]
    fn v1_fix_migration_preserves_choices_and_explicit_empty_lists() {
        for (id, fix) in [
            ("fbcnn_color", "jpeg"),
            ("nafnet_gopro_deblur", "blur"),
            ("scunet_color_real_psnr", "noise"),
        ] {
            for explicit_empty in [false, true] {
                let directory = tempfile::tempdir().unwrap();
                let paths = AppPaths::under(directory.path());
                fs::create_dir_all(&paths.next_root).unwrap();
                let mut ui =
                    serde_json::json!({"preprocess_model_id": id, "fixes": ["noise", "blur"]});
                if explicit_empty {
                    ui["fix_stages"] = serde_json::json!([]);
                }
                let original =
                    serde_json::json!({"schema_version": 1, "ui": ui, "recipes": []}).to_string();
                fs::write(&paths.settings, &original).unwrap();
                let (settings, recipes) = load(&paths);
                let value = serde_json::to_value(&settings).unwrap();
                assert_eq!(
                    value["fix_stages"],
                    if explicit_empty {
                        serde_json::json!([])
                    } else {
                        serde_json::json!([{"fix": fix, "model_id": id}])
                    }
                );
                assert!(value.get("preprocess_model_id").is_none());
                save(&paths, &settings, &recipes).unwrap();
                let written: Value =
                    serde_json::from_slice(&fs::read(&paths.settings).unwrap()).unwrap();
                assert_eq!(written["schema_version"], 2);
                assert_eq!(
                    serde_json::to_value(load(&paths).0).unwrap()["fix_stages"],
                    value["fix_stages"]
                );
            }
        }
    }

    fn migrated_ui(ui: Value) -> Value {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(
            &paths.settings,
            serde_json::json!({"schema_version": 1, "ui": ui, "recipes": []}).to_string(),
        )
        .unwrap();
        serde_json::to_value(load(&paths).0).unwrap()
    }

    #[test]
    fn v1_migration_runs_only_what_ran_before() {
        // 0.3.5 sent its fix only to Upscale: a stale ID next to Restore or Video never ran.
        let restore = migrated_ui(serde_json::json!({
            "task": "denoise", "selected_model_id": "scunet_color_real_psnr",
            "fixes": ["noise"], "preprocess_model_id": "fbcnn_color"
        }));
        assert_eq!(
            restore["fix_stages"],
            serde_json::json!([{"fix": "noise", "model_id": "scunet_color_real_psnr"}])
        );
        let video = migrated_ui(serde_json::json!({
            "task": "video", "selected_model_id": "span_photo_x4",
            "fixes": ["jpeg", "faces"], "preprocess_model_id": "fbcnn_color"
        }));
        assert_eq!(video["fix_stages"], serde_json::json!([]));
        // The old Faces chip no longer runs anything, so it is not kept.
        assert_eq!(video["fixes"], serde_json::json!([]));
        // Restore without a chip has no fix; its model is a plain restore choice.
        let plain = migrated_ui(serde_json::json!({
            "task": "denoise", "selected_model_id": "scunet_color_real_psnr", "fixes": []
        }));
        assert_eq!(plain["fix_stages"], serde_json::json!([]));
        // Edit leaves the Upscale setup alone for the way back.
        let edit = migrated_ui(serde_json::json!({
            "task": "edit", "selected_model_id": "span_photo_x4",
            "fixes": ["jpeg", "faces"], "preprocess_model_id": "fbcnn_color"
        }));
        assert_eq!(
            edit["fix_stages"],
            serde_json::json!([{"fix": "jpeg", "model_id": "fbcnn_color"}])
        );
        assert_eq!(edit["fixes"], serde_json::json!(["jpeg"]));
        // Edit after Restore: 0.3.5 kept Restore's model and chip for the way back. Only
        // Restore selects a 1x model, so that is where Edit came from.
        let restore_then_edit = migrated_ui(serde_json::json!({
            "task": "edit", "selected_model_id": "fbcnn_color",
            "fixes": ["jpeg"], "preprocess_model_id": ""
        }));
        assert_eq!(
            restore_then_edit["fix_stages"],
            serde_json::json!([{"fix": "jpeg", "model_id": "fbcnn_color"}])
        );
        assert_eq!(restore_then_edit["fixes"], serde_json::json!(["jpeg"]));
        // A model the catalog no longer lists cannot say what it fixed; the chip still can.
        let unknown = migrated_ui(serde_json::json!({
            "task": "upscale", "fixes": ["blur"], "preprocess_model_id": "retired_model"
        }));
        assert_eq!(
            unknown["fix_stages"],
            serde_json::json!([{"fix": "blur", "model_id": "retired_model"}])
        );
    }

    #[test]
    fn the_first_start_of_this_version_keeps_the_v1_file_before_saving_v2() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::create_dir_all(&paths.model_root).unwrap();
        let original = serde_json::json!({"schema_version": 1, "ui": {
            "task": "upscale", "fixes": ["noise"], "preprocess_model_id": "scunet_color_real_psnr"
        }, "recipes": []})
        .to_string();
        fs::write(&paths.settings, &original).unwrap();
        let state = crate::state::AppState::from_paths(paths.clone()).unwrap();
        let settings = state.settings.lock().unwrap().clone();
        save(&paths, &settings, &[]).unwrap();
        let written: Value = serde_json::from_slice(&fs::read(&paths.settings).unwrap()).unwrap();
        assert_eq!(written["schema_version"], 2);
        let kept: Vec<_> = fs::read_dir(paths.next_root.join("backups"))
            .unwrap()
            .map(|entry| fs::read_to_string(entry.unwrap().path().join("settings.json")).unwrap())
            .collect();
        assert_eq!(kept, [original]);
    }

    #[test]
    fn v1_restore_keeps_its_resolved_fix_and_does_not_invent_extra_stages() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(&paths.settings, serde_json::json!({"schema_version":1,"ui":{
            "task":"denoise","selected_model_id":"fbcnn_color","fixes":["jpeg"],"preprocess_model_id":""
        },"recipes":[]}).to_string()).unwrap();
        let value = serde_json::to_value(load(&paths).0).unwrap();
        assert_eq!(
            value["fix_stages"],
            serde_json::json!([{"fix":"jpeg","model_id":"fbcnn_color"}])
        );
        assert_eq!(value["fixes"], serde_json::json!(["jpeg"]));
    }

    #[test]
    fn step_stages_this_version_cannot_run_are_dropped_on_load_and_empty_ones_are_not_written() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(
            &paths.settings,
            r#"{"schema_version":2,"ui":{},"recipes":[]}"#,
        )
        .unwrap();
        let (settings, recipes) = load(&paths);
        assert!(settings.step_stages.is_empty());
        save(&paths, &settings, &recipes).unwrap();
        let written: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        assert!(written["ui"].get("step_stages").is_none());

        fs::write(
            &paths.settings,
            r#"{"schema_version":2,"ui":{"step_stages":[
                {"step":"tool_from_a_newer_version"},
                {"step":"grain","params":{"strength":40,"seed":7},"mask_path":"/in/mask.png"},
                {"step":"grain","params":{"strength":20}},
                {"step":"grain","params":{"strength":250}},
                {"step":"upscale"}
            ]},"recipes":[]}"#,
        )
        .unwrap();
        let (settings, recipes) = load(&paths);
        assert_eq!(
            serde_json::to_value(&settings.step_stages).unwrap(),
            serde_json::json!([
                {"step": "grain", "params": {"strength": 40, "seed": 7}, "mask_path": "/in/mask.png"}
            ])
        );
        save(&paths, &settings, &recipes).unwrap();
        assert_eq!(load(&paths).0.step_stages, settings.step_stages);
    }

    #[test]
    fn step_entries_keep_only_models_this_catalog_offers_for_the_step() {
        use crate::types::StepStageSelection;

        crate::steps::testing::with_steps(vec![crate::steps::testing::cutout()], || {
            let stage = |step: &str, model_id: Option<&str>| StepStageSelection {
                step: step.into(),
                model_id: model_id.map(str::to_owned),
                ..StepStageSelection::default()
            };
            let mut catalog = crate::catalog::bundled_catalog().unwrap();
            let mut cutout_model = catalog.models[0].clone();
            cutout_model.model_id = "cutout_model".into();
            cutout_model.purposes = vec!["test_cutout".into()];
            catalog.models.push(cutout_model);

            for (entry, kept) in [
                (stage("test_cutout", Some("cutout_model")), true),
                // Waits for a choice, as a fix without a model does.
                (stage("test_cutout", None), true),
                (stage("test_cutout", Some("from_a_newer_catalog")), false),
                (stage("test_cutout", Some("span_photo_x4")), false),
                (stage("grain", Some("cutout_model")), false),
                (stage("grain", None), true),
            ] {
                let mut settings = UiSettings {
                    step_stages: vec![entry.clone()],
                    ..UiSettings::default()
                };
                keep_runnable_step_stages(&mut settings, &catalog);
                assert_eq!(settings.step_stages.len(), usize::from(kept), "{entry:?}");
            }

            // Loading uses this version's catalog, which has no cut-out model.
            let directory = tempfile::tempdir().unwrap();
            let paths = AppPaths::under(directory.path());
            fs::create_dir_all(&paths.next_root).unwrap();
            fs::write(
                &paths.settings,
                r#"{"schema_version":2,"ui":{"step_stages":[
                    {"step":"test_cutout","model_id":"cutout_model"},
                    {"step":"grain","params":{"strength":40}}
                ]},"recipes":[]}"#,
            )
            .unwrap();
            assert_eq!(
                serde_json::to_value(load(&paths).0.step_stages).unwrap(),
                serde_json::json!([{"step": "grain", "params": {"strength": 40}}])
            );
        });
    }

    #[test]
    fn a_reflections_entry_keeps_a_size_of_the_editing_catalog() {
        use crate::types::StepStageSelection;

        let catalog = crate::catalog::bundled_catalog().unwrap();
        for (model_id, kept) in [
            ("windowseat_q3", true),
            // Low light's model, a Qwen edit bundle and the Lightning add-on are not its sizes.
            ("cidnet_lowlight", false),
            ("qwen_edit_2511_q2_k", false),
            ("qwen_edit_2511_lightning_4step", false),
        ] {
            let mut settings = UiSettings {
                step_stages: vec![StepStageSelection {
                    step: "dereflect".into(),
                    model_id: Some(model_id.into()),
                    ..StepStageSelection::default()
                }],
                ..UiSettings::default()
            };
            keep_runnable_step_stages(&mut settings, &catalog);
            assert_eq!(settings.step_stages.len(), usize::from(kept), "{model_id}");
        }
    }

    #[test]
    fn future_settings_are_never_overwritten() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        let original = r#"{"schema_version":3,"ui":{},"recipes":[]}"#;
        fs::write(&paths.settings, original).unwrap();
        assert!(!needs_recovery(&paths));
        let (settings, recipes) = load(&paths);
        assert!(save(&paths, &settings, &recipes).is_ok());
        recover_defaults(&paths).unwrap();
        assert_eq!(fs::read_to_string(&paths.settings).unwrap(), original);
    }

    #[test]
    fn future_previous_copy_is_preserved_without_recovery() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        let original = r#"{"schema_version":3,"ui":{},"recipes":[]}"#;
        fs::write(previous_copy(&paths), original).unwrap();
        assert!(!needs_recovery(&paths));
        let (settings, recipes) = load(&paths);
        save(&paths, &settings, &recipes).unwrap();
        recover_defaults(&paths).unwrap();
        assert_eq!(fs::read_to_string(previous_copy(&paths)).unwrap(), original);
        assert!(!paths.settings.exists());
    }

    #[test]
    fn legacy_import_does_not_mutate_legacy_file() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(paths.legacy_settings.parent().unwrap()).unwrap();
        let legacy = r#"{"selected_model_id":"hat_s_x4","format_index":1,"tile_size":128}"#;
        fs::write(&paths.legacy_settings, legacy).unwrap();
        let (settings, recipes) = load(&paths);
        assert_eq!(settings.selected_model_id, "hat_s_x4");
        assert_eq!(settings.output_format, "jpg");
        save(&paths, &settings, &recipes).unwrap();
        assert_eq!(fs::read_to_string(&paths.legacy_settings).unwrap(), legacy);

        let mut changed = settings.clone();
        changed.output_scale = 2;
        save(&paths, &changed, &recipes).unwrap();
        let (loaded, _) = load(&paths);
        assert_eq!(loaded.output_scale, 2);
    }

    #[test]
    fn kandinsky_at_one_times_stays_an_upscale_with_its_creativity() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let settings = UiSettings {
            task: "upscale".into(),
            selected_model_id: "kandinsky_imagesr_2_q8".into(),
            output_scale: 1,
            primary_params: Some(serde_json::Map::from_iter([(
                "creativity".into(),
                serde_json::json!(0),
            )])),
            ..UiSettings::default()
        };
        save(&paths, &settings, &[]).unwrap();
        let (loaded, _) = load(&paths);
        assert_eq!(loaded.task, "upscale");
        assert_eq!(loaded.output_scale, 1);
        assert_eq!(loaded.selected_model_id, "kandinsky_imagesr_2_q8");
        assert_eq!(loaded.primary_params, settings.primary_params);
    }

    fn target_recipe(id: &str) -> Recipe {
        serde_json::from_value(serde_json::json!({
            "id": id, "name": id, "task": "upscale", "model_id": "m", "output_scale": 2,
            "tile_size": 256, "halo": 16, "precision": "fp32", "safe_memory": false,
            "selected_model_id": "m", "selected_video_model_id": "frame_by_frame",
            "fix_stages": [], "custom_model_path": "", "custom_models": [],
            "trusted_checkpoint_sha256": []
        }))
        .unwrap()
    }

    #[test]
    fn a_target_size_is_saved_and_one_this_version_cannot_make_is_left_out() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let print = crate::target_size::TargetSizeSetting {
            kind: "print".into(),
            width: 30.0,
            height: 20.0,
            unit: "cm".into(),
            ppi: Some(300),
            ..Default::default()
        };
        let mut settings = UiSettings {
            task: "upscale".into(),
            output_scale: 3,
            target_size: Some(print.clone()),
            ..UiSettings::default()
        };
        let mut recipe = target_recipe("r");
        recipe.target_size = Some(print.clone());
        save(&paths, &settings, &[recipe]).unwrap();
        let (loaded, recipes) = load(&paths);
        assert_eq!(loaded.target_size, Some(print));
        assert_eq!(loaded.output_scale, 3, "the factor stays beside it");
        assert_eq!(recipes[0].target_size, loaded.target_size);

        // A newer version's kind: dropped on load, the rest of the settings kept.
        settings.target_size = Some(crate::target_size::TargetSizeSetting {
            kind: "megapixels".into(),
            pixels: 12,
            ..Default::default()
        });
        let mut bad = target_recipe("b");
        bad.target_size = settings.target_size.clone();
        save(&paths, &settings, &[bad]).unwrap();
        let (loaded, recipes) = load(&paths);
        assert_eq!(loaded.target_size, None);
        assert_eq!(loaded.output_scale, 3);
        assert_eq!(recipes[0].target_size, None);
    }

    #[test]
    fn the_old_av1_default_becomes_automatic_once() {
        let mut older: UiSettings = serde_json::from_value(serde_json::json!({
            "video_codec": "av1"
        }))
        .unwrap();
        assert!(!older.automatic_video_format);
        adopt_automatic_video_format(&mut older);
        assert_eq!(older.video_codec, "auto");
        older.video_codec = "av1".into();
        adopt_automatic_video_format(&mut older);
        assert_eq!(older.video_codec, "av1");
        let mut vp9: UiSettings =
            serde_json::from_value(serde_json::json!({ "video_codec": "vp9" })).unwrap();
        adopt_automatic_video_format(&mut vp9);
        assert_eq!(vp9.video_codec, "vp9");
        assert_eq!(UiSettings::default().video_codec, "auto");
    }

    #[test]
    fn pre_081_labs_defaults_become_on_once_and_later_off_choices_stay() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(paths.settings.parent().unwrap()).unwrap();
        fs::write(
            &paths.settings,
            serde_json::to_string_pretty(&serde_json::json!({
                "schema_version": SCHEMA_VERSION,
                "ui": {
                    "suggestions": false,
                    "photo_recover": false,
                    "photo_flash": false,
                    "live_video": false,
                    "expand": false,
                    "auto_recipe_on_open": false,
                    "hardware_video_encode": false,
                    "hardware_video_decode": false
                },
                "recipes": []
            }))
            .unwrap(),
        )
        .unwrap();

        let (mut upgraded, recipes) = load(&paths);
        assert!(upgraded.suggestions);
        assert!(upgraded.photo_recover);
        assert!(upgraded.photo_flash);
        assert!(upgraded.live_video);
        assert!(upgraded.expand);
        assert!(upgraded.labs_v081_defaults_adopted);
        assert!(!upgraded.auto_recipe_on_open);
        assert!(!upgraded.hardware_video_encode);
        assert!(!upgraded.hardware_video_decode);

        upgraded.suggestions = false;
        upgraded.photo_recover = false;
        upgraded.photo_flash = false;
        upgraded.live_video = false;
        upgraded.expand = false;
        save(&paths, &upgraded, &recipes).unwrap();

        let (reloaded, _) = load(&paths);
        assert!(!reloaded.suggestions);
        assert!(!reloaded.photo_recover);
        assert!(!reloaded.photo_flash);
        assert!(!reloaded.live_video);
        assert!(!reloaded.expand);
        assert!(reloaded.labs_v081_defaults_adopted);
    }

    #[test]
    fn a_legacy_16_bit_png_or_tiff_reads_16_bit_not_automatic() {
        let mut legacy: UiSettings = serde_json::from_value(serde_json::json!({
            "output_format": "png",
            "output_bit_depth": 16
        }))
        .unwrap();
        assert_eq!(legacy.photo_bit_depth, "auto");
        let before = crate::job_plan::resolve_photo_bit_depth("png", Some("auto"), 16, Some(8));
        adopt_legacy_photo_bit_depth(&mut legacy);
        assert_eq!(legacy.photo_bit_depth, "16");
        assert_eq!(
            crate::job_plan::resolve_photo_bit_depth("png", Some("16"), 16, Some(8)),
            before
        );

        for (format, depth, photo) in [
            ("tif", 8, "auto"),
            ("jpg", 8, "auto"),
            ("png", 16, "8"),
            ("dng", 16, "auto"),
        ] {
            let mut settings: UiSettings = serde_json::from_value(serde_json::json!({
                "output_format": format,
                "output_bit_depth": depth,
                "photo_bit_depth": photo
            }))
            .unwrap();
            adopt_legacy_photo_bit_depth(&mut settings);
            assert_eq!(settings.photo_bit_depth, photo, "{format} {depth} {photo}");
        }

        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        fs::create_dir_all(paths.settings.parent().unwrap()).unwrap();
        fs::write(
            &paths.settings,
            r#"{"schema_version":2,"ui":{"output_format":"tif","output_bit_depth":16},"recipes":[]}"#,
        )
        .unwrap();
        assert_eq!(load(&paths).0.photo_bit_depth, "16");
    }

    #[test]
    fn recipes_from_older_previews_gain_safe_optional_defaults() {
        let recipe: Recipe = serde_json::from_value(serde_json::json!({
            "id": "old-recipe",
            "name": "Old recipe",
            "task": "upscale",
            "model_id": "span_photo_x4",
            "output_scale": 4,
            "tile_size": 128,
            "halo": 16,
            "precision": "fp32",
            "safe_memory": true
        }))
        .unwrap();

        assert!(recipe.video_model_id.is_empty());
        assert!(recipe.custom_model_path.is_empty());
        assert_eq!(recipe.preserve_metadata, None);
        assert_eq!(recipe.video_crf, None);
    }
}

#[cfg(test)]
mod recovery_tests {
    use super::*;
    #[test]
    fn unreadable_settings_are_preserved_until_explicit_recovery() {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(&paths.settings, b"{broken recipes").unwrap();
        let (settings, recipes) = load(&paths);
        assert!(save(&paths, &settings, &recipes).is_err());
        assert_eq!(fs::read(&paths.settings).unwrap(), b"{broken recipes");
        recover_defaults(&paths).unwrap();
        save(&paths, &settings, &recipes).unwrap();
        let copies: Vec<_> = fs::read_dir(&paths.next_root)
            .unwrap()
            .flatten()
            .filter(|p| {
                p.file_name()
                    .to_string_lossy()
                    .starts_with("settings.recovery-")
            })
            .collect();
        assert_eq!(copies.len(), 1);
        assert_eq!(fs::read(copies[0].path()).unwrap(), b"{broken recipes");
    }

    #[test]
    fn an_unreadable_previous_copy_is_protected_like_an_unreadable_settings_file() {
        for original in [&br#"{broken"#[..], &br#"{}"#[..]] {
            let root = tempfile::tempdir().unwrap();
            let paths = AppPaths::under(root.path());
            fs::create_dir_all(&paths.next_root).unwrap();
            // A save stopped between its renames and the only copy cannot be read.
            fs::write(previous_copy(&paths), original).unwrap();
            assert!(!paths.settings.exists());
            assert!(needs_recovery(&paths));
            let (settings, recipes) = load(&paths);
            assert!(save(&paths, &settings, &recipes).is_err());
            assert_eq!(fs::read(previous_copy(&paths)).unwrap(), original);
            assert!(!paths.settings.exists());
            // Recovery sets it aside instead of deleting it, and saving works again.
            recover_defaults(&paths).unwrap();
            assert!(!previous_copy(&paths).exists());
            assert!(!needs_recovery(&paths));
            save(&paths, &settings, &recipes).unwrap();
            let copies: Vec<_> = fs::read_dir(&paths.next_root)
                .unwrap()
                .flatten()
                .filter(|p| {
                    p.file_name()
                        .to_string_lossy()
                        .starts_with("settings.recovery-")
                })
                .collect();
            assert_eq!(copies.len(), 1);
            assert_eq!(fs::read(copies[0].path()).unwrap(), original);
        }
    }

    #[test]
    fn save_syncs_temp_file_and_parent_directory() {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let (settings, recipes) = load(&paths);

        crate::update_storage::fault::arm(None);
        save(&paths, &settings, &recipes).unwrap();

        let synced: Vec<PathBuf> = crate::update_storage::fault::synced()
            .into_iter()
            .map(|(_, path)| path)
            .collect();
        assert_eq!(
            synced,
            vec![
                paths.settings.with_extension("json.tmp"),
                paths.next_root.clone(),
            ]
        );
        assert!(paths.settings.is_file());
        assert!(!paths.settings.with_extension("json.tmp").exists());
        assert!(!needs_recovery(&paths));
    }
}

#[cfg(test)]
mod precision_tests {
    use super::*;

    #[test]
    fn new_install_defaults_to_auto_precision_and_saved_fp32_is_not_migrated() {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let (fresh, _) = load(&paths);
        assert_eq!(fresh.precision, "auto");
        assert_eq!(UiSettings::default().precision, "auto");

        fs::create_dir_all(&paths.next_root).unwrap();
        let saved_fp32 = serde_json::json!({
            "schema_version": 2,
            "ui": { "precision": "fp32" },
            "recipes": []
        });
        fs::write(&paths.settings, saved_fp32.to_string()).unwrap();
        let (loaded, _) = load(&paths);
        assert_eq!(loaded.precision, "fp32");
    }

    /// What LocalSR 0.6.4's `validate_settings` (v0.6.4-beta, commands.rs:3613-3712) refuses
    /// in the stored settings. 0.6.x runs it on every save and every Start, and a recipe's
    /// values become the settings when it is applied there. A field 0.6.4 does not find
    /// takes its own default, which passes.
    fn refused_by_v064(ui: &Value) -> Vec<String> {
        let text = |key: &str| ui.get(key).and_then(Value::as_str);
        let number = |key: &str| ui.get(key).and_then(Value::as_u64);
        let one_of = |key: &str, allowed: &[&str]| text(key).is_none_or(|v| allowed.contains(&v));
        let within = |key: &str, range: std::ops::RangeInclusive<u64>| {
            number(key).is_none_or(|v| range.contains(&v))
        };
        let mut refused = Vec::new();
        let mut check = |ok: bool, what: &str| {
            if !ok {
                refused.push(what.to_owned());
            }
        };
        let stages = ui["fix_stages"].as_array().cloned().unwrap_or_default();
        let mut fixes = std::collections::HashSet::new();
        check(
            stages.len() <= 4
                && stages.iter().all(|stage| {
                    let fix = stage["fix"].as_str().unwrap_or_default();
                    ["blur", "jpeg", "noise", "colour"].contains(&fix)
                        && fixes.insert(fix.to_owned())
                        && stage["model_id"].as_str().unwrap_or_default().len() <= 64
                }),
            "fix_stages",
        );
        check(
            number("interface_scale").is_none_or(|v| [100, 110, 125].contains(&v)),
            "interface_scale",
        );
        check(
            one_of("task", &["", "upscale", "denoise", "edit", "video"]),
            "task",
        );
        check(
            one_of("video_task", &["", "upscale", "denoise"]),
            "video_task",
        );
        check(
            number("edit_max_dimension").is_none_or(|v| [512, 768, 1024].contains(&v))
                && within("edit_steps", 0..=60)
                && within("edit_seed", 0..=i32::MAX as u64)
                && text("edit_model_id").is_none_or(|v| v.len() <= 64),
            "edit",
        );
        let custom = &ui["custom_edit_model"];
        check(
            custom["family"].as_str().is_none_or(|v| {
                [
                    "",
                    "qwen-image-edit-2511",
                    "qwen-image-2.1",
                    "flux2-klein",
                    "mage-flow-edit-turbo",
                ]
                .contains(&v)
            }) && [
                "diffusion_path",
                "text_encoder_path",
                "vision_path",
                "vae_path",
            ]
            .iter()
            .all(|key| custom[key].as_str().is_none_or(|v| v.len() <= 4096)),
            "custom_edit_model",
        );
        let chips = ui["fixes"].as_array().cloned().unwrap_or_default();
        check(
            one_of("quality", &["", "quick", "best", "custom"])
                && one_of("content", &["", "photo", "illustration"])
                && chips.len() <= 5
                && chips.iter().all(|fix| {
                    ["noise", "jpeg", "blur", "colour", "faces"]
                        .contains(&fix.as_str().unwrap_or_default())
                })
                && ui["preset_pins"]
                    .as_object()
                    .is_none_or(|pins| pins.len() <= 64),
            "quality, content, fixes or preset_pins",
        );
        let mac = cfg!(target_os = "macos");
        let format = text("output_format").unwrap_or("png");
        let container = text("video_container").unwrap_or("mp4");
        let codec = text("video_codec").unwrap_or("auto");
        check(
            ["png", "jpg", "tif", "webp"].contains(&format) || (format == "heic" && mac),
            "output_format",
        );
        check(
            ["mp4", "mkv"].contains(&container) || (container == "mov" && mac),
            "video_container",
        );
        check(
            ["auto", "av1", "vp9", "ffv1", "h264", "hevc"].contains(&codec)
                || (codec == "prores" && mac),
            "video_codec",
        );
        check(
            one_of("video_hdr_mode", &["tone_map", "preserve"]),
            "video_hdr_mode",
        );
        check(one_of("precision", &["fp32", "fp16", "bf16"]), "precision");
        check(
            one_of(
                "video_interpolation",
                &["off", "x2", "x4", "fps60", "fps120"],
            ) && one_of(
                "video_interpolation_order",
                &["after_upscale", "before_upscale"],
            ),
            "video_interpolation",
        );
        check(codec != "ffv1" || container == "mkv", "ffv1 needs mkv");
        check(
            container != "mov" || ["hevc", "prores"].contains(&codec),
            "mov holds hevc or prores",
        );
        check(codec != "prores" || container == "mov", "prores needs mov");
        check(
            text("external_ffmpeg_path").is_none_or(|v| v.len() <= 4096),
            "external_ffmpeg_path",
        );
        check(
            within("output_scale", 1..=8)
                && within("tile_size", 32..=2048)
                && within("halo", 0..=256)
                && within("deflicker_window", 1..=9)
                && within("video_crf", 0..=51)
                && within("jpeg_quality", 1..=100)
                && number("video_target_resolution")
                    .is_none_or(|v| [0, 256, 512, 720, 1080, 1440, 2160].contains(&v)),
            "numeric ranges",
        );
        refused
    }

    fn recipe(id: &str, precision: &str) -> Recipe {
        serde_json::from_value(serde_json::json!({
            "id": id, "name": id, "task": "upscale", "model_id": "m", "output_scale": 2,
            "tile_size": 256, "halo": 16, "precision": precision, "safe_memory": false
        }))
        .unwrap()
    }

    /// B14: going back to 0.6.x after 0.7.0 must not break every save and Start. Automatic
    /// is stored as 0.6's fp32 plus a field only this version reads, for the settings and
    /// for each recipe, and comes back as Automatic here.
    #[test]
    fn a_file_saved_with_automatic_precision_passes_the_v064_settings_rules() {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let (settings, _) = load(&paths);
        assert_eq!(settings.precision, "auto");
        let recipes = [recipe("a", "auto"), recipe("h", "fp16")];
        save(&paths, &settings, &recipes).unwrap();

        let written: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        assert_eq!(refused_by_v064(&written["ui"]), Vec::<String>::new());
        for recipe in written["recipes"].as_array().unwrap() {
            // Applying a recipe in 0.6.x copies its precision into the settings.
            let mut applied = written["ui"].clone();
            applied["precision"] = recipe["precision"].clone();
            assert_eq!(refused_by_v064(&applied), Vec::<String>::new());
        }

        let (loaded, loaded_recipes) = load(&paths);
        assert_eq!(loaded.precision, "auto");
        assert_eq!(loaded_recipes[0].precision, "auto");
        assert_eq!(loaded_recipes[1].precision, "fp16");
    }

    /// A file 0.6.x saved again has no Automatic field: the precision chosen there stays.
    #[test]
    fn a_precision_chosen_in_v06_after_a_downgrade_is_kept() {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let (settings, _) = load(&paths);
        save(&paths, &settings, &[]).unwrap();
        let mut written: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        // 0.6.x drops fields it does not know when it saves.
        written["ui"]
            .as_object_mut()
            .unwrap()
            .remove("precision_automatic");
        written["ui"]["precision"] = "fp16".into();
        fs::write(&paths.settings, written.to_string()).unwrap();
        assert_eq!(load(&paths).0.precision, "fp16");
    }

    #[test]
    fn new_070_formats_and_edit_families_pass_v064_settings_rules_on_disk_and_round_trip() {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        for (fmt, container, codec, family) in [
            ("dng", "mov", "prores_hq", "flux3-klein"),
            ("png", "sequence", "png16", ""),
            ("jpg", "sequence", "tiff16", "flux2-klein"),
        ] {
            let mut ui = UiSettings {
                output_format: fmt.into(),
                video_container: container.into(),
                video_codec: codec.into(),
                ..UiSettings::default()
            };
            ui.custom_edit_model.family = family.into();
            ui.custom_edit_model.diffusion_path = "/models/own.gguf".into();
            let mut r = recipe("r1", "auto");
            r.output_format = fmt.into();
            r.video_container = container.into();
            r.video_codec = codec.into();
            save(&paths, &ui, std::slice::from_ref(&r)).unwrap();

            let written: Value =
                serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
            assert_eq!(
                refused_by_v064(&written["ui"]),
                Vec::<String>::new(),
                "ui refused for ({fmt}, {container}, {codec}, {family})"
            );
            let mut applied = written["ui"].clone();
            applied["output_format"] = written["recipes"][0]["output_format"].clone();
            applied["video_container"] = written["recipes"][0]["video_container"].clone();
            applied["video_codec"] = written["recipes"][0]["video_codec"].clone();
            assert_eq!(
                refused_by_v064(&applied),
                Vec::<String>::new(),
                "recipe refused for ({fmt}, {container}, {codec})"
            );

            let (loaded, loaded_recipes) = load(&paths);
            assert_eq!(loaded.output_format, fmt);
            assert_eq!(loaded.video_container, container);
            assert_eq!(loaded.video_codec, codec);
            assert_eq!(loaded.custom_edit_model.family, family);
            assert_eq!(loaded_recipes[0].output_format, fmt);
            assert_eq!(loaded_recipes[0].video_container, container);
            assert_eq!(loaded_recipes[0].video_codec, codec);
        }

        // If 0.6.4 re-saves without the 0.7.0 shim fields, 0.7.0 keeps what 0.6.4 saved.
        let mut resaved: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        for key in [OUTPUT_FORMAT_070, VIDEO_CONTAINER_070, VIDEO_CODEC_070] {
            resaved["ui"].as_object_mut().unwrap().remove(key);
        }
        resaved["ui"]["custom_edit_model"]
            .as_object_mut()
            .unwrap()
            .remove(CUSTOM_EDIT_FAMILY_070);
        resaved["ui"]["output_format"] = "webp".into();
        fs::write(&paths.settings, resaved.to_string()).unwrap();
        let (reloaded, _) = load(&paths);
        assert_eq!(reloaded.output_format, "webp");
        assert_eq!(reloaded.video_container, "mp4");
        assert_eq!(reloaded.video_codec, "auto");
    }

    #[test]
    fn automatic_edit_size_passes_older_settings_rules_on_disk_and_round_trips() {
        let root = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(root.path());
        let (settings, _) = load(&paths);
        assert_eq!(settings.edit_max_dimension, 0);
        save(&paths, &settings, &[]).unwrap();

        let written: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        assert_eq!(refused_by_v064(&written["ui"]), Vec::<String>::new());
        assert_eq!(written["ui"]["edit_max_dimension"], 512);
        assert_eq!(written["ui"][EDIT_MAX_DIMENSION_080], 0);

        // Round trip in 0.8.0 keeps Automatic (0).
        let (loaded, _) = load(&paths);
        assert_eq!(loaded.edit_max_dimension, 0);

        // If 0.7.4 / 0.6.x re-saves without the unknown 080 key, 0.8.0 keeps what it saved.
        let mut resaved = written;
        resaved["ui"]
            .as_object_mut()
            .unwrap()
            .remove(EDIT_MAX_DIMENSION_080);
        resaved["ui"]["edit_max_dimension"] = 512.into();
        fs::write(&paths.settings, resaved.to_string()).unwrap();
        assert_eq!(load(&paths).0.edit_max_dimension, 512);

        // An explicit 768 stays 768 on disk, writes no 080 key, and round-trips as 768.
        let explicit = UiSettings {
            edit_max_dimension: 768,
            ..UiSettings::default()
        };
        save(&paths, &explicit, &[]).unwrap();
        let written_explicit: Value =
            serde_json::from_str(&fs::read_to_string(&paths.settings).unwrap()).unwrap();
        assert_eq!(
            refused_by_v064(&written_explicit["ui"]),
            Vec::<String>::new()
        );
        assert_eq!(written_explicit["ui"]["edit_max_dimension"], 768);
        assert!(written_explicit["ui"].get(EDIT_MAX_DIMENSION_080).is_none());
        assert_eq!(load(&paths).0.edit_max_dimension, 768);
    }
}

#[cfg(test)]
mod recipe_list_tests {
    use super::*;

    fn recipe(id: &str) -> Value {
        serde_json::json!({
            "id": id, "name": id, "task": "upscale", "model_id": "m", "output_scale": 2,
            "tile_size": 256, "halo": 16, "precision": "fp32", "safe_memory": false
        })
    }

    fn write(paths: &AppPaths, document: Value) {
        fs::create_dir_all(&paths.next_root).unwrap();
        fs::write(&paths.settings, document.to_string()).unwrap();
    }

    #[test]
    fn a_file_from_before_pins_pins_its_first_seven_recipes_and_an_empty_list_stays_empty() {
        let ids: Vec<String> = (1..=9).map(|index| format!("r{index}")).collect();
        let recipes: Vec<Value> = ids.iter().map(|id| recipe(id)).collect();
        for schema_version in [1, 2] {
            let directory = tempfile::tempdir().unwrap();
            let paths = AppPaths::under(directory.path());
            write(
                &paths,
                serde_json::json!({
                    "schema_version": schema_version, "ui": {}, "recipes": recipes
                }),
            );
            let (settings, loaded) = load(&paths);
            assert_eq!(settings.recipe_pins, ids[..7]);
            assert!(settings.recipe_recent.is_empty());

            // Unpinning everything is a choice the next start keeps.
            let unpinned = UiSettings {
                recipe_pins: Vec::new(),
                ..settings
            };
            save(&paths, &unpinned, &loaded).unwrap();
            let written: Value =
                serde_json::from_slice(&fs::read(&paths.settings).unwrap()).unwrap();
            assert_eq!(written["ui"]["recipe_pins"], serde_json::json!([]));
            assert!(load(&paths).0.recipe_pins.is_empty());
        }

        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        write(
            &paths,
            serde_json::json!({
                "schema_version": 2, "ui": {"recipe_pins": []}, "recipes": recipes
            }),
        );
        assert!(load(&paths).0.recipe_pins.is_empty());

        // Fewer than seven recipes, or none: each is pinned, and nothing is made up.
        for count in [0, 3] {
            let directory = tempfile::tempdir().unwrap();
            let paths = AppPaths::under(directory.path());
            write(
                &paths,
                serde_json::json!({
                    "schema_version": 2, "ui": {}, "recipes": recipes[..count]
                }),
            );
            assert_eq!(load(&paths).0.recipe_pins, ids[..count]);
        }
    }

    #[test]
    fn pin_and_recent_lists_this_version_cannot_save_are_cut_to_what_it_can() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let mut pins: Vec<String> = vec!["a".into(), "a".into(), String::new(), "x".repeat(65)];
        pins.extend((0..25).map(|index| format!("p{index}")));
        let recent: Vec<String> = (0..15).map(|index| format!("r{index}")).collect();
        write(
            &paths,
            serde_json::json!({
                "schema_version": 2,
                "ui": {"recipe_pins": pins, "recipe_recent": recent},
                "recipes": []
            }),
        );
        let (settings, _) = load(&paths);
        let mut expected = vec!["a".to_owned()];
        expected.extend((0..19).map(|index| format!("p{index}")));
        assert_eq!(settings.recipe_pins, expected);
        assert_eq!(settings.recipe_recent, recent[..12]);
    }

    #[test]
    fn stored_settings_naming_a_coming_soon_model_are_treated_as_missing() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        write(
            &paths,
            serde_json::json!({
                "schema_version": 2,
                "ui": {
                    "selected_model_id": "localsr_scans_s_x4_v1",
                    "selected_video_model_id": "localsr_vsr_x2",
                    "fix_stages": [{"fix": "colour", "model_id": "localsr_colour_v2"}],
                    "step_stages": [{"step": "faces", "model_id": "localsr_face_realistic_x1"}],
                    "preset_pins": {
                        "upscale/photo/best": "localsr_scans_m_x4_v1",
                        "upscale/photo/quick": "span_photo_x4"
                    }
                },
                "recipes": []
            }),
        );
        let (settings, _) = load(&paths);
        assert_eq!(settings.selected_model_id, "");
        assert_eq!(settings.selected_video_model_id, "frame_by_frame");
        assert_eq!(settings.fix_stages[0].model_id, "");
        assert!(settings.step_stages.is_empty());
        assert_eq!(
            settings
                .preset_pins
                .get("upscale/photo/quick")
                .map(String::as_str),
            Some("span_photo_x4")
        );
        assert!(!settings.preset_pins.contains_key("upscale/photo/best"));
    }

    #[test]
    fn settings_save_refuses_output_or_model_folder_inside_install_engine_dir() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let engine_dir = std::env::current_exe()
            .unwrap()
            .parent()
            .unwrap()
            .join("engine");
        let output_in_engine = UiSettings {
            output_directory: engine_dir.join("exports").to_string_lossy().into_owned(),
            ..UiSettings::default()
        };
        assert!(
            save(&paths, &output_in_engine, &[]).is_err(),
            "output_directory inside install engine/ must be refused"
        );
        let model_in_engine = UiSettings {
            model_directory: engine_dir.join("models").to_string_lossy().into_owned(),
            ..UiSettings::default()
        };
        assert!(
            save(&paths, &model_in_engine, &[]).is_err(),
            "model_directory inside install engine/ must be refused"
        );
    }

    #[test]
    fn engine_folder_refusal_blocks_nested_traversal_and_symlinks_but_allows_siblings() {
        let root = tempfile::tempdir().unwrap();
        let engine_dir = root.path().join("install").join("engine");
        let sibling_prefix = root.path().join("install").join("engine-exports");
        let sibling = root.path().join("exports");
        fs::create_dir_all(&engine_dir).unwrap();
        fs::create_dir_all(&sibling_prefix).unwrap();
        fs::create_dir_all(&sibling).unwrap();
        let roots = vec![engine_dir.clone()];

        assert!(reject_engine_folder(&engine_dir, "output folder", &roots).is_err());
        assert!(
            reject_engine_folder(&engine_dir.join("exports"), "output folder", &roots).is_err()
        );
        assert!(reject_engine_folder(
            &root
                .path()
                .join("install")
                .join("other")
                .join("..")
                .join("engine")
                .join("models"),
            "model folder",
            &roots
        )
        .is_err());

        assert!(reject_engine_folder(&sibling_prefix, "output folder", &roots).is_ok());
        assert!(reject_engine_folder(&sibling, "model folder", &roots).is_ok());

        #[cfg(unix)]
        {
            let link = root.path().join("link-to-engine");
            std::os::unix::fs::symlink(&engine_dir, &link).unwrap();
            assert!(reject_engine_folder(&link, "output folder", &roots).is_err());
            assert!(reject_engine_folder(&link.join("nested"), "model folder", &roots).is_err());
        }
    }

    #[test]
    fn loading_old_recipe_and_settings_keeps_stored_blur_jpeg_noise_order() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        let payload = serde_json::json!({
            "schema_version": SCHEMA_VERSION,
            "ui": {
                "task": "upscale",
                "selected_model_id": "realplksr_nomoswebphoto_x4",
                "output_scale": 4,
                "fixes": ["blur", "jpeg", "noise"],
                "fix_stages": [
                    {"fix": "blur", "model_id": "nafnet_gopro_deblur"},
                    {"fix": "jpeg", "model_id": "fbcnn_color"},
                    {"fix": "noise", "model_id": "scunet_color_real_psnr"}
                ]
            },
            "recipes": [
                {
                    "id": "old-order",
                    "name": "Old order",
                    "task": "upscale",
                    "model_id": "realplksr_nomoswebphoto_x4",
                    "output_scale": 4,
                    "tile_size": 256,
                    "halo": 32,
                    "precision": "fp16",
                    "safe_memory": false,
                    "fixes": ["blur", "jpeg", "noise"],
                    "stages": [
                        {"kind": "restore", "model_id": "nafnet_gopro_deblur", "fix": "blur"},
                        {"kind": "deblock", "model_id": "fbcnn_color", "fix": "jpeg"},
                        {"kind": "restore", "model_id": "scunet_color_real_psnr", "fix": "noise"},
                        {"kind": "upscale", "model_id": "realplksr_nomoswebphoto_x4"}
                    ]
                }
            ]
        });
        write(&paths, payload);

        let (loaded_ui, loaded_recipes) = load(&paths);
        let ui_order: Vec<&str> = loaded_ui
            .fix_stages
            .iter()
            .map(|stage| stage.fix.as_str())
            .collect();
        assert_eq!(ui_order, ["blur", "jpeg", "noise"]);
        assert_eq!(loaded_recipes.len(), 1);
        let recipe_order: Vec<Option<&str>> = loaded_recipes[0]
            .stages
            .iter()
            .map(|stage| stage.fix.as_deref())
            .collect();
        assert_eq!(
            recipe_order,
            [Some("blur"), Some("jpeg"), Some("noise"), None]
        );
    }
}
