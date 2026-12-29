use std::{
    fmt::Write as _,
    fs::File,
    io::Read,
    path::{Component, Path},
};

use sha2::{Digest, Sha256};

#[cfg(test)]
use crate::paths::AppPaths;
use crate::{
    error::{AppError, AppResult},
    types::{CatalogManifest, CatalogVideoModel},
};

const CATALOG_JSON: &str = include_str!("../resources/model-catalog.json");

pub fn load_catalog_in(model_root: &Path) -> AppResult<CatalogManifest> {
    let mut catalog = bundled_catalog()?;
    refresh_install_state_in(&mut catalog, model_root);
    Ok(catalog)
}

#[cfg(test)]
pub fn load_catalog(paths: &AppPaths) -> AppResult<CatalogManifest> {
    load_catalog_in(&paths.model_root)
}

/// The catalog shipped with this build, without install state.
pub fn bundled_catalog() -> AppResult<CatalogManifest> {
    static BUNDLED: std::sync::LazyLock<Result<CatalogManifest, String>> =
        std::sync::LazyLock::new(|| {
            serde_json::from_str(CATALOG_JSON).map_err(|error| error.to_string())
        });
    BUNDLED
        .as_ref()
        .cloned()
        .map_err(|message| AppError::Validation(format!("bundled catalog is invalid: {message}")))
}

pub struct RetiredCatalogModel {
    pub model_id: &'static str,
    pub display_name: &'static str,
    pub filename: &'static str,
}

/// Checkpoints earlier LocalSR catalogs placed in `model_root` that 0.7.0 retired.
/// Kept as metadata only (for history labels, removal and moving the model folder);
/// never deserialized or accepted by checkpoint trust checks.
pub const RETIRED_CATALOG_MODELS: &[RetiredCatalogModel] = &[
    RetiredCatalogModel {
        model_id: "hat_s_x4_face",
        display_name: "HAT-S ×4 Face",
        filename: "base_95k_interp_a0p1.pth",
    },
    RetiredCatalogModel {
        model_id: "hat_l_x4_face",
        display_name: "HAT-L ×4 Face",
        filename: "hat_l_x4_face_task4.pth",
    },
];

pub fn retired_model(model_id: &str) -> Option<&'static RetiredCatalogModel> {
    RETIRED_CATALOG_MODELS
        .iter()
        .find(|model| model.model_id == model_id)
}

/// Every model that installs as a directory of files: video engines, frame interpolation,
/// audio cleanup and photo bundles (Kandinsky ImageSR).
pub fn bundles(catalog: &CatalogManifest) -> impl Iterator<Item = &CatalogVideoModel> {
    catalog
        .video_models
        .iter()
        .chain(&catalog.interpolation_models)
        .chain(&catalog.audio_models)
        .chain(&catalog.photo_models)
}

/// `bundles`, to change their install state.
pub fn bundles_mut(catalog: &mut CatalogManifest) -> impl Iterator<Item = &mut CatalogVideoModel> {
    catalog
        .video_models
        .iter_mut()
        .chain(catalog.interpolation_models.iter_mut())
        .chain(catalog.audio_models.iter_mut())
        .chain(catalog.photo_models.iter_mut())
}

pub const VOSR_MODEL_ID: &str = "vosr_2";
/// Steppe 2.1 Recursive (Labs): AyVAE-2D one-step latent upscalers (`core/steppe_sr.py`).
pub const STEPPE_ENGINE_KIND: &str = "steppe";
pub const STEPPE_FEATURE: &str = "image_steppe";
#[cfg(test)]
pub const STEPPE_FAMILY: &str = "steppe_2_1";

pub fn is_steppe_id(model_id: &str) -> bool {
    model_id.starts_with("steppe_2_1_recursive_")
}
/// Recover (Labs): SeedVR2-3B Q4 on single photos (`core/seedvr2_photo.py`).
pub const RECOVER_MODEL_ID: &str = "seedvr2_recover_3b_q4";
pub const RECOVER_ENGINE_KIND: &str = "seedvr2_photo";
/// The engine runs Recover (it has the SeedVR2 engine).
pub const RECOVER_FEATURE: &str = "image_seedvr2_recover";
/// What the window sees instead while the Labs switch is off: the switch can be offered.
pub const RECOVER_LABS_FEATURE: &str = "image_seedvr2_recover_labs";

/// Kandinsky ImageSR 2.0 Flash (Labs): the 2B one-step photo model, its own family.
pub const FLASH_FAMILY: &str = "kandinsky_imagesr_2_flash";
/// The engine runs Flash (`core/kandinsky_sr.FLASH_FEATURE`).
pub const FLASH_FEATURE: &str = "image_kandinsky_sr_flash";
/// What the window sees instead while the Labs switch is off: the switch can be offered.
pub const FLASH_LABS_FEATURE: &str = "image_kandinsky_sr_flash_labs";

/// Whether `model` is a Kandinsky ImageSR 2.0 Flash photo bundle.
pub fn is_flash(model: &CatalogVideoModel) -> bool {
    model.family == FLASH_FAMILY
}

/// Live ×2 (Labs): the video engine kind that streams whole frames through the Neural Engine
/// (`core/live_video.py`). The engine lists it on Apple silicon Macs with Core ML.
pub const LIVE_ENGINE_KIND: &str = "live_ane";
/// What the window sees while the engine runs Live ×2: its Labs switch can be offered.
pub const LIVE_LABS_FEATURE: &str = "video_live_ane_labs";

/// The catalog as the window sees it: Live ×2 (Labs) only on an engine that runs it while the
/// user's switch is on, or once it is installed (so it can still be read about and removed).
pub fn catalog_for_window(
    mut catalog: CatalogManifest,
    settings: &crate::types::UiSettings,
    engine: Option<&crate::types::EngineInfo>,
) -> CatalogManifest {
    let live_supported = engine.is_some_and(|engine| {
        engine
            .video_engines
            .iter()
            .any(|kind| kind == LIVE_ENGINE_KIND)
    });
    if !settings.live_video || !live_supported {
        catalog
            .video_models
            .retain(|model| model.engine_kind != LIVE_ENGINE_KIND || model.installed);
    }
    catalog
}

/// The engine as the window sees it: Recover's and Flash's features and Live ×2's engine only
/// while the user's Labs switch for each is on, and a marker that the switch can be offered
/// whenever the engine runs it.
pub fn engine_for_window(
    mut engine: crate::types::EngineInfo,
    settings: &crate::types::UiSettings,
) -> crate::types::EngineInfo {
    if engine.features.iter().any(|f| f == RECOVER_FEATURE) {
        if !settings.photo_recover {
            engine.features.retain(|f| f != RECOVER_FEATURE);
        }
        if !engine.features.iter().any(|f| f == RECOVER_LABS_FEATURE) {
            engine.features.push(RECOVER_LABS_FEATURE.into());
        }
    }
    if engine.features.iter().any(|f| f == FLASH_FEATURE) {
        if !settings.photo_flash {
            engine.features.retain(|f| f != FLASH_FEATURE);
        }
        if !engine.features.iter().any(|f| f == FLASH_LABS_FEATURE) {
            engine.features.push(FLASH_LABS_FEATURE.into());
        }
    }
    if engine
        .video_engines
        .iter()
        .any(|kind| kind == LIVE_ENGINE_KIND)
    {
        if !settings.live_video {
            engine.video_engines.retain(|kind| kind != LIVE_ENGINE_KIND);
        }
        if !engine.features.iter().any(|f| f == LIVE_LABS_FEATURE) {
            engine.features.push(LIVE_LABS_FEATURE.into());
        }
    }
    engine
}

/// The photo bundle named `model_id`.
pub fn photo_model<'a>(
    catalog: &'a CatalogManifest,
    model_id: &str,
) -> Option<&'a CatalogVideoModel> {
    catalog
        .photo_models
        .iter()
        .find(|model| model.model_id == model_id)
}

/// The native factors of the photo bundle `model_id` in the catalog shipped with this build
/// (Kandinsky ImageSR: 1, 2, 4), or None for any other model.
pub fn photo_bundle_scales(model_id: &str) -> Option<&'static [u32]> {
    static BUNDLED: std::sync::OnceLock<Vec<(String, Vec<u32>)>> = std::sync::OnceLock::new();
    BUNDLED
        .get_or_init(|| {
            bundled_catalog()
                .map(|catalog| {
                    catalog
                        .photo_models
                        .into_iter()
                        .map(|model| (model.model_id, model.scales))
                        .collect()
                })
                .unwrap_or_default()
        })
        .iter()
        .find(|(id, _)| id == model_id)
        .map(|(_, scales)| scales.as_slice())
}

/// Whether `model_id` is a photo bundle that runs at the same size itself (Kandinsky
/// ImageSR's x1), so Upscale at 1× still runs it.
pub fn photo_model_runs_at_1x(model_id: &str) -> bool {
    photo_bundle_scales(model_id).is_some_and(|scales| scales.contains(&1))
}

#[cfg(test)]
pub fn refresh_install_state(catalog: &mut CatalogManifest, paths: &AppPaths) {
    refresh_install_state_in(catalog, &paths.model_root);
}

fn refresh_single_file_models(
    models: &mut [crate::types::CatalogModel],
    model_root: &Path,
    root_present: bool,
) {
    for model in models {
        if model.is_coming_soon() {
            model.installed = false;
            model.installed_path = None;
            continue;
        }
        let path = model_root.join(&model.filename);
        // Discovery must stay metadata-only. Download installation performs
        // the full SHA-256 check and the isolated worker re-verifies risky
        // image checkpoints before deserializing them. Hashing every model in
        // this synchronous path would read multi-gigabyte video bundles on the
        // native UI thread.
        model.installed = root_present && installed_file(&path, model.size_bytes);
        model.installed_path = model.installed.then(|| path.to_string_lossy().into_owned());
    }
}

fn bundle_missing_bytes(
    bundle_dir: &Path,
    files: &[crate::types::ModelFile],
    root_present: bool,
) -> u64 {
    let mut seen = std::collections::HashSet::with_capacity(files.len());
    let mut missing = 0u64;
    for file in files {
        if !seen.insert(file.filename.as_str()) {
            continue;
        }
        if !root_present || !installed_file(&bundle_dir.join(&file.filename), file.size_bytes) {
            missing = missing.saturating_add(file.size_bytes);
        }
    }
    missing
}

pub fn refresh_install_state_in(catalog: &mut CatalogManifest, model_root: &Path) {
    let root_present = model_root.is_dir();
    refresh_single_file_models(&mut catalog.models, model_root, root_present);
    refresh_single_file_models(&mut catalog.step_downloads, model_root, root_present);
    for model in bundles_mut(catalog) {
        model.total_size_bytes = model.files.iter().map(|file| file.size_bytes).sum();
        if model.is_coming_soon() || model.files.is_empty() {
            model.missing_size_bytes = None;
            model.installed = false;
            model.installed_path = None;
            continue;
        }
        let bundle = model_root.join(&model.family);
        let missing = bundle_missing_bytes(&bundle, &model.files, root_present);
        model.missing_size_bytes = Some(missing);
        model.installed = root_present && missing == 0;
        model.installed_path = model
            .installed
            .then(|| bundle.to_string_lossy().into_owned());
    }
}

pub fn reconcile_live_install_state_in(catalog: &mut CatalogManifest, model_root: &Path) {
    let root_present = model_root.is_dir();
    reconcile_single_file_models(&mut catalog.models, model_root, root_present);
    reconcile_single_file_models(&mut catalog.step_downloads, model_root, root_present);
    for model in bundles_mut(catalog) {
        model.total_size_bytes = model.files.iter().map(|file| file.size_bytes).sum();
        if model.is_coming_soon() || model.files.is_empty() {
            model.missing_size_bytes = None;
            model.installed = false;
            model.installed_path = None;
            continue;
        }
        let bundle = model_root.join(&model.family);
        let expected = bundle.to_string_lossy();
        if !model.installed || model.installed_path.as_deref() == Some(expected.as_ref()) {
            let missing = bundle_missing_bytes(&bundle, &model.files, root_present);
            model.missing_size_bytes = Some(missing);
            model.installed = root_present && missing == 0;
            model.installed_path = model.installed.then(|| expected.into_owned());
        } else {
            model.missing_size_bytes = Some(0);
        }
    }
}

fn reconcile_single_file_models(
    models: &mut [crate::types::CatalogModel],
    model_root: &Path,
    root_present: bool,
) {
    for model in models {
        if model.is_coming_soon() {
            model.installed = false;
            model.installed_path = None;
            continue;
        }
        let path = model_root.join(&model.filename);
        let expected = path.to_string_lossy();
        if !model.installed || model.installed_path.as_deref() == Some(expected.as_ref()) {
            model.installed = root_present && installed_file(&path, model.size_bytes);
            model.installed_path = model.installed.then(|| expected.into_owned());
        }
    }
}

/// Remove leftover `.tmp` and `.replaced` files and abandoned `.part` downloads older than 7 days
/// inside LocalSR's own managed `paths.model_root` and its known bundle subdirectories.
/// Never follows symlinks and never enters arbitrary user subdirectories.
pub fn sweep_stale_partials_in_managed_root(managed_root: &Path, now: std::time::SystemTime) {
    const STALE_PART_AGE: std::time::Duration = std::time::Duration::from_secs(7 * 86_400);

    let Ok(root_meta) = std::fs::symlink_metadata(managed_root) else {
        return;
    };
    if root_meta.file_type().is_symlink() || !root_meta.is_dir() {
        return;
    }

    sweep_regular_files_in_dir(managed_root, now, STALE_PART_AGE);

    let mut families = std::collections::HashSet::new();
    if let Ok(catalog) = bundled_catalog() {
        for bundle in bundles(&catalog) {
            families.insert(bundle.family.clone());
        }
    }
    if let Ok(edit_entries) = crate::editing::bundled_entries() {
        for entry in edit_entries {
            families.insert(entry.family.clone());
        }
    }
    for family in families {
        if safe_model_filename(&family).is_ok() {
            sweep_regular_files_in_dir(&managed_root.join(&family), now, STALE_PART_AGE);
        }
    }
}

fn sweep_regular_files_in_dir(
    dir: &Path,
    now: std::time::SystemTime,
    stale_part_age: std::time::Duration,
) {
    let Ok(dir_meta) = std::fs::symlink_metadata(dir) else {
        return;
    };
    if dir_meta.file_type().is_symlink() || !dir_meta.is_dir() {
        return;
    }
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(meta) = std::fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() || !meta.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if name.ends_with(".tmp") || name.ends_with(".replaced") {
            let _ = std::fs::remove_file(&path);
        } else if name.ends_with(".part") {
            if let Ok(modified) = meta.modified() {
                if now.duration_since(modified).unwrap_or_default() > stale_part_age {
                    let _ = std::fs::remove_file(&path);
                }
            }
        }
    }
}

fn installed_file(path: &Path, expected_size: u64) -> bool {
    path.metadata()
        .map(|metadata| metadata.is_file() && metadata.len() == expected_size)
        .unwrap_or(false)
}

pub fn verified_file(path: &Path, expected_size: u64, expected_sha256: &str) -> bool {
    let Ok(metadata) = path.metadata() else {
        return false;
    };
    if !metadata.is_file() || metadata.len() != expected_size {
        return false;
    }
    sha256_file(path)
        .map(|digest| digest.eq_ignore_ascii_case(expected_sha256))
        .unwrap_or(false)
}

pub fn sha256_file(path: &Path) -> AppResult<String> {
    let mut file = File::open(path)?;
    let mut digest = Sha256::new();
    let mut buffer = vec![0_u8; 1024 * 1024];
    loop {
        let count = file.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
    }
    let digest = digest.finalize();
    let mut encoded = String::with_capacity(digest.len() * 2);
    for byte in digest {
        write!(&mut encoded, "{byte:02x}").expect("writing to a String cannot fail");
    }
    Ok(encoded)
}

pub fn safe_model_filename(filename: &str) -> AppResult<&str> {
    let candidate = Path::new(filename);
    let mut components = candidate.components();
    let safe = matches!(components.next(), Some(Component::Normal(_)))
        && components.next().is_none()
        && candidate.file_name().and_then(|name| name.to_str()) == Some(filename);
    if !safe {
        return Err(AppError::Validation(
            "model catalog contains an unsafe filename".into(),
        ));
    }
    Ok(filename)
}

#[cfg(test)]
mod tests {
    use crate::test_sparse::SparseLen;
    use std::io::Write;

    use super::*;

    #[test]
    fn catalog_parses_and_has_unique_ids() {
        let catalog: CatalogManifest = serde_json::from_str(CATALOG_JSON).unwrap();
        let mut ids = std::collections::HashSet::new();
        for id in catalog
            .models
            .iter()
            .map(|model| &model.model_id)
            .chain(catalog.video_models.iter().map(|model| &model.model_id))
            .chain(
                catalog
                    .interpolation_models
                    .iter()
                    .map(|model| &model.model_id),
            )
            .chain(catalog.audio_models.iter().map(|model| &model.model_id))
            .chain(catalog.photo_models.iter().map(|model| &model.model_id))
            .chain(catalog.step_downloads.iter().map(|model| &model.model_id))
        {
            assert!(ids.insert(id), "duplicate catalog id: {id}");
        }
        let mut audio_families = std::collections::HashSet::new();
        for model in &catalog.audio_models {
            assert!(
                audio_families.insert(&model.family),
                "duplicate audio family: {}",
                model.family
            );
            assert!(
                !model.summary.is_empty(),
                "missing audio summary: {}",
                model.model_id
            );
        }
    }

    #[test]
    fn a_catalog_without_the_family_fields_loads_with_their_defaults() {
        let mut manifest: serde_json::Value = serde_json::from_str(CATALOG_JSON).unwrap();
        for model in manifest["models"].as_array_mut().unwrap() {
            let fields = model.as_object_mut().unwrap();
            for name in ["family", "variant", "relative_time"] {
                fields.remove(name);
            }
        }
        let catalog: CatalogManifest = serde_json::from_value(manifest).unwrap();
        assert!(catalog
            .models
            .iter()
            .all(|model| model.family.is_empty() && model.variant.is_empty()));
        assert!(catalog
            .models
            .iter()
            .all(|model| model.relative_time == 0.0));
        // The shipped catalog carries the fields: HAT's two sizes are a family.
        let shipped: CatalogManifest = serde_json::from_str(CATALOG_JSON).unwrap();
        let small = shipped.models.iter().find(|m| m.model_id == "hat_s_x4");
        assert_eq!(
            small.map(|m| (m.family.as_str(), m.variant.as_str())),
            Some(("hat", "Small"))
        );
    }

    #[test]
    fn an_interpolation_bundle_counts_as_installed_only_with_its_exact_size() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let mut catalog: CatalogManifest = serde_json::from_str(CATALOG_JSON).unwrap();
        let rife = catalog
            .interpolation_models
            .iter()
            .find(|model| model.model_id == "rife_4_26")
            .unwrap()
            .clone();
        let bundle = paths.model_root.join(&rife.family);
        std::fs::create_dir_all(&bundle).unwrap();
        let checkpoint = bundle.join(&rife.files[0].filename);
        File::create(&checkpoint)
            .unwrap()
            .write_all(b"short")
            .unwrap();
        refresh_install_state(&mut catalog, &paths);
        assert!(!catalog.interpolation_models[0].installed);
        File::create(&checkpoint)
            .unwrap()
            .set_sparse_len(rife.files[0].size_bytes)
            .unwrap();
        refresh_install_state(&mut catalog, &paths);
        let refreshed = &catalog.interpolation_models[0];
        assert!(refreshed.installed);
        assert_eq!(refreshed.total_size_bytes, rife.files[0].size_bytes);
        assert_eq!(
            refreshed.installed_path.as_deref(),
            Some(bundle.to_string_lossy().as_ref())
        );
    }

    #[test]
    fn checksum_and_size_are_both_required() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("model.safetensors");
        File::create(&path).unwrap().write_all(b"trusted").unwrap();
        assert!(verified_file(
            &path,
            7,
            "a9a089195c68d2adeee23beaa2c3a93b1d4cdf09046e7a9e520b3b166dff3e6a"
        ));
        assert!(!verified_file(
            &path,
            8,
            "a9a089195c68d2adeee23beaa2c3a93b1d4cdf09046e7a9e520b3b166dff3e6a"
        ));
    }

    #[test]
    fn catalog_presence_check_is_metadata_only_and_size_bounded() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("model.safetensors");
        File::create(&path).unwrap().write_all(b"trusted").unwrap();

        assert!(installed_file(&path, 7));
        assert!(!installed_file(&path, 8));
        assert!(!installed_file(&directory.path().join("missing"), 0));
    }

    #[test]
    fn rejects_catalog_path_traversal() {
        assert!(safe_model_filename("../model.pth").is_err());
        assert!(safe_model_filename("..").is_err());
        assert!(safe_model_filename(".").is_err());
        assert!(safe_model_filename("").is_err());
        assert_eq!(safe_model_filename("model.pth").unwrap(), "model.pth");
    }

    #[test]
    fn reconcile_live_install_state_detects_deleted_or_truncated_files_and_preserves_out_of_root_mocks(
    ) {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        std::fs::create_dir_all(&paths.model_root).unwrap();
        let mut catalog = load_catalog(&paths).unwrap();

        let quick = catalog
            .models
            .iter()
            .find(|m| m.model_id == "localsr_quick_x4_v1")
            .unwrap()
            .clone();
        let detector = catalog.step_downloads[0].clone();
        let rife = catalog
            .interpolation_models
            .iter()
            .find(|m| m.model_id == "rife_4_26")
            .unwrap()
            .clone();

        let quick_path = paths.model_root.join(&quick.filename);
        let detector_path = paths.model_root.join(&detector.filename);
        let rife_dir = paths.model_root.join(&rife.family);
        std::fs::create_dir_all(&rife_dir).unwrap();
        File::create(&quick_path)
            .unwrap()
            .set_sparse_len(quick.size_bytes)
            .unwrap();
        File::create(&detector_path)
            .unwrap()
            .set_sparse_len(detector.size_bytes)
            .unwrap();
        for file in &rife.files {
            File::create(rife_dir.join(&file.filename))
                .unwrap()
                .set_sparse_len(file.size_bytes)
                .unwrap();
        }
        refresh_install_state_in(&mut catalog, &paths.model_root);

        // Synthetic test fixtures outside `model_root` (or with `None`) must stay untouched.
        for model in &mut catalog.models {
            if model.model_id == "hat_s_x4" {
                model.installed = true;
                model.installed_path = Some("/models/4x_HAT-S.pth".into());
            } else if model.model_id == "hat_l_x4_imagenet" {
                model.installed = true;
                model.installed_path = None;
            }
        }

        // Delete quick, truncate rife, keep detector.
        std::fs::remove_file(&quick_path).unwrap();
        File::create(rife_dir.join(&rife.files[0].filename))
            .unwrap()
            .set_len(12)
            .unwrap();

        reconcile_live_install_state_in(&mut catalog, &paths.model_root);

        let quick_after = catalog
            .models
            .iter()
            .find(|m| m.model_id == "localsr_quick_x4_v1")
            .unwrap();
        assert!(!quick_after.installed);
        assert_eq!(quick_after.installed_path, None);

        let rife_after = catalog
            .interpolation_models
            .iter()
            .find(|m| m.model_id == "rife_4_26")
            .unwrap();
        assert!(!rife_after.installed);
        assert_eq!(rife_after.installed_path, None);

        assert!(catalog.step_downloads[0].installed);
        assert!(
            catalog
                .models
                .iter()
                .find(|m| m.model_id == "hat_s_x4")
                .unwrap()
                .installed
        );
        assert!(
            catalog
                .models
                .iter()
                .find(|m| m.model_id == "hat_l_x4_imagenet")
                .unwrap()
                .installed
        );

        // Restoring the exact-size file flips `installed` back to true.
        File::create(&quick_path)
            .unwrap()
            .set_sparse_len(quick.size_bytes)
            .unwrap();
        reconcile_live_install_state_in(&mut catalog, &paths.model_root);
        let quick_restored = catalog
            .models
            .iter()
            .find(|m| m.model_id == "localsr_quick_x4_v1")
            .unwrap();
        assert!(quick_restored.installed);
        assert_eq!(
            quick_restored.installed_path.as_deref(),
            Some(quick_path.to_string_lossy().as_ref())
        );
    }

    #[test]
    fn sweeps_stale_parts_and_temps_only_inside_managed_model_root() {
        use std::time::{Duration, SystemTime};

        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        std::fs::create_dir_all(&paths.model_root).unwrap();
        let family_dir = paths.model_root.join("qwen-image-edit-2511");
        std::fs::create_dir_all(&family_dir).unwrap();
        let user_subdir = paths.model_root.join("my_notes");
        std::fs::create_dir_all(&user_subdir).unwrap();
        let custom_dir = directory.path().join("custom-models");
        std::fs::create_dir_all(&custom_dir).unwrap();

        let now = SystemTime::now();
        let ancient = now - Duration::from_secs(8 * 86_400);
        let recent = now - Duration::from_secs(120);

        let write_aged = |path: &Path, modified: SystemTime| {
            let mut file = File::create(path).unwrap();
            file.write_all(b"partial").unwrap();
            file.set_modified(modified).unwrap();
        };

        write_aged(&paths.model_root.join(".move-123.tmp"), recent);
        write_aged(&paths.model_root.join("model.safetensors.replaced"), recent);
        write_aged(&paths.model_root.join("ancient.pth.part"), ancient);
        write_aged(&paths.model_root.join("fresh.pth.part"), recent);
        write_aged(&paths.model_root.join("weights.safetensors"), ancient);

        write_aged(&family_dir.join("edit.gguf.tmp"), recent);
        write_aged(&family_dir.join("ancient.gguf.part"), ancient);
        write_aged(&family_dir.join("fresh.gguf.part"), recent);

        // Arbitrary user folder and symlinked external folder must never be swept.
        write_aged(&user_subdir.join("keep.tmp"), ancient);
        write_aged(&custom_dir.join("external.tmp"), ancient);
        write_aged(&custom_dir.join("external.part"), ancient);
        #[cfg(unix)]
        std::os::unix::fs::symlink(&custom_dir, paths.model_root.join("seedvr2")).unwrap();

        sweep_stale_partials_in_managed_root(&paths.model_root, now);

        assert!(!paths.model_root.join(".move-123.tmp").exists());
        assert!(!paths.model_root.join("model.safetensors.replaced").exists());
        assert!(!paths.model_root.join("ancient.pth.part").exists());
        assert!(paths.model_root.join("fresh.pth.part").exists());
        assert!(paths.model_root.join("weights.safetensors").exists());

        assert!(!family_dir.join("edit.gguf.tmp").exists());
        assert!(!family_dir.join("ancient.gguf.part").exists());
        assert!(family_dir.join("fresh.gguf.part").exists());

        assert!(user_subdir.join("keep.tmp").exists());
        assert!(custom_dir.join("external.tmp").exists());
        assert!(custom_dir.join("external.part").exists());

        // AppState startup sweeps managed `paths.model_root` and never custom `model_directory`.
        write_aged(&paths.model_root.join("startup.tmp"), recent);
        crate::settings::save(
            &paths,
            &crate::types::UiSettings {
                model_directory: custom_dir.to_string_lossy().into_owned(),
                ..crate::types::UiSettings::default()
            },
            &[],
        )
        .unwrap();
        let _state = crate::state::AppState::from_paths(paths.clone()).unwrap();
        assert!(!paths.model_root.join("startup.tmp").exists());
        assert!(custom_dir.join("external.tmp").exists());
        assert!(custom_dir.join("external.part").exists());
    }

    #[test]
    fn coming_soon_models_and_empty_file_video_bundles_are_never_installed() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        std::fs::create_dir_all(&paths.model_root).unwrap();

        let mut catalog = bundled_catalog().unwrap();
        // Even if the family directory exists on disk, a coming-soon video entry with empty
        // `files` (where `[].iter().all(..)` is true in Rust) must stay uninstalled.
        for video in catalog.video_models.iter().filter(|m| m.is_coming_soon()) {
            assert!(video.files.is_empty(), "{}", video.model_id);
            std::fs::create_dir_all(paths.model_root.join(&video.family)).unwrap();
        }

        refresh_install_state(&mut catalog, &paths);
        for model in catalog.models.iter().filter(|m| m.is_coming_soon()) {
            assert!(!model.installed, "{}", model.model_id);
            assert_eq!(model.installed_path, None, "{}", model.model_id);
        }
        for video in bundles(&catalog).filter(|m| m.is_coming_soon()) {
            assert!(!video.installed, "{}", video.model_id);
            assert_eq!(video.installed_path, None, "{}", video.model_id);
        }

        reconcile_live_install_state_in(&mut catalog, &paths.model_root);
        for model in catalog.models.iter().filter(|m| m.is_coming_soon()) {
            assert!(!model.installed, "{}", model.model_id);
            assert_eq!(model.installed_path, None, "{}", model.model_id);
        }
        for video in bundles(&catalog).filter(|m| m.is_coming_soon()) {
            assert!(!video.installed, "{}", video.model_id);
            assert_eq!(video.installed_path, None, "{}", video.model_id);
        }
    }

    #[test]
    fn bundle_missing_bytes_reflects_fresh_and_partial_shared_family_files() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        std::fs::create_dir_all(&paths.model_root).unwrap();

        let mut catalog = bundled_catalog().unwrap();
        refresh_install_state(&mut catalog, &paths);

        let find = |cat: &CatalogManifest, id: &str| {
            cat.video_models
                .iter()
                .find(|model| model.model_id == id)
                .unwrap()
                .clone()
        };
        let q4_3b = find(&catalog, "seedvr2_3b_q4");
        let q4_7b = find(&catalog, "seedvr2_7b_q4");
        let sharp_7b = find(&catalog, "seedvr2_7b_sharp_q4");

        // Fresh install totals include the shared 501,324,814 B VAE.
        assert_eq!(q4_3b.total_size_bytes, 1_995_344_224 + 501_324_814);
        assert_eq!(q4_3b.missing_size_bytes, Some(1_995_344_224 + 501_324_814));
        assert_eq!(q4_7b.total_size_bytes, 4_758_306_592 + 501_324_814);
        assert_eq!(q4_7b.missing_size_bytes, Some(4_758_306_592 + 501_324_814));
        assert_eq!(
            sharp_7b.missing_size_bytes,
            Some(4_758_306_592 + 501_324_814)
        );

        // Place a verified-size shared VAE in seedvr2_3b only (sparse file via set_len).
        let dir_3b = paths.model_root.join("seedvr2_3b");
        std::fs::create_dir_all(&dir_3b).unwrap();
        std::fs::File::create(dir_3b.join("ema_vae_fp16.safetensors"))
            .unwrap()
            .set_sparse_len(501_324_814)
            .unwrap();
        refresh_install_state(&mut catalog, &paths);
        // 3B Q4 now needs only its DiT; 7B keeps its separate family folder so still needs both.
        assert_eq!(
            find(&catalog, "seedvr2_3b_q4").missing_size_bytes,
            Some(1_995_344_224)
        );
        assert!(!find(&catalog, "seedvr2_3b_q4").installed);
        assert_eq!(
            find(&catalog, "seedvr2_7b_q4").missing_size_bytes,
            Some(4_758_306_592 + 501_324_814)
        );

        // Place the shared VAE inside seedvr2_7b: both 7B variants now need only their DiT.
        let dir_7b = paths.model_root.join("seedvr2_7b");
        std::fs::create_dir_all(&dir_7b).unwrap();
        std::fs::File::create(dir_7b.join("ema_vae_fp16.safetensors"))
            .unwrap()
            .set_sparse_len(501_324_814)
            .unwrap();
        refresh_install_state(&mut catalog, &paths);
        assert_eq!(
            find(&catalog, "seedvr2_7b_q4").missing_size_bytes,
            Some(4_758_306_592)
        );
        assert_eq!(
            find(&catalog, "seedvr2_7b_sharp_q4").missing_size_bytes,
            Some(4_758_306_592)
        );

        // Complete 3B Q4: missing drops to 0 and installed becomes true.
        std::fs::File::create(dir_3b.join("seedvr2_ema_3b-Q4_K_M.gguf"))
            .unwrap()
            .set_sparse_len(1_995_344_224)
            .unwrap();
        refresh_install_state(&mut catalog, &paths);
        assert_eq!(find(&catalog, "seedvr2_3b_q4").missing_size_bytes, Some(0));
        assert!(find(&catalog, "seedvr2_3b_q4").installed);
    }

    #[test]
    fn bench_v4_catalog_model_preserves_bench_profile_fields_and_defaults() {
        let mut manifest: serde_json::Value = serde_json::from_str(CATALOG_JSON).unwrap();
        let digest = "a".repeat(64);
        let models = manifest["models"].as_array_mut().unwrap();
        models[0]["bench_profile"] = serde_json::json!("span_48x6_x4");
        models[0]["bench_profile_digest"] = serde_json::json!(digest);
        models[1].as_object_mut().unwrap().remove("bench_profile");
        models[1]
            .as_object_mut()
            .unwrap()
            .remove("bench_profile_digest");
        let parsed: CatalogManifest = serde_json::from_value(manifest).unwrap();
        let roundtrip = serde_json::to_value(&parsed).unwrap();
        assert_eq!(roundtrip["models"][0]["bench_profile"], "span_48x6_x4");
        assert_eq!(roundtrip["models"][0]["bench_profile_digest"], digest);
        assert_eq!(roundtrip["models"][1]["bench_profile"], "");
        assert_eq!(roundtrip["models"][1]["bench_profile_digest"], "");
    }
}
