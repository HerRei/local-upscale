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
    Ok(serde_json::from_str(CATALOG_JSON)?)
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

/// The photo bundle (Kandinsky ImageSR) named `model_id`.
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

pub fn refresh_install_state_in(catalog: &mut CatalogManifest, model_root: &Path) {
    let root_present = model_root.is_dir();
    refresh_single_file_models(&mut catalog.models, model_root, root_present);
    refresh_single_file_models(&mut catalog.step_downloads, model_root, root_present);
    for model in bundles_mut(catalog) {
        model.total_size_bytes = model.files.iter().map(|file| file.size_bytes).sum();
        let bundle = model_root.join(&model.family);
        model.installed = root_present
            && model
                .files
                .iter()
                .all(|file| installed_file(&bundle.join(&file.filename), file.size_bytes));
        model.installed_path = model
            .installed
            .then(|| bundle.to_string_lossy().into_owned());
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
            .set_len(rife.files[0].size_bytes)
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
}
