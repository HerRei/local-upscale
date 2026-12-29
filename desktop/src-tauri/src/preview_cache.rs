use std::{
    collections::HashSet,
    fs,
    io::Write,
    path::{Component, Path, PathBuf},
};

use base64::Engine;
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::{
    database::Database,
    error::{AppError, AppResult},
    state::{lock, AppState},
    types::RuntimeStatus,
};

const PREVIEW_EXTENSION: &str = ".jpg";
/// The preview patch's pictures are lossless, so they are PNG files in the same folder.
const PATCH_EXTENSION: &str = ".png";
pub(crate) const THUMBNAIL_MAX_DIMENSION: u32 = crate::thumbnail::THUMBNAIL_MAX_DIMENSION;
const PNG_SIGNATURE: &[u8] = b"\x89PNG\r\n\x1a\n";
const ASSET_PREFIXES: [&str; 3] = [
    "asset://localhost/",
    "http://asset.localhost/",
    "https://asset.localhost/",
];

pub(crate) fn save_jpeg_base64(preview_root: &Path, encoded: &str) -> AppResult<String> {
    if encoded.is_empty() {
        return Ok(String::new());
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(encoded)
        .map_err(|error| AppError::Validation(format!("Invalid preview image data: {error}")))?;
    save_jpeg_bytes(preview_root, &bytes)
}

/// Whether a base64 PNG has an alpha channel: colour type 4 (grey + alpha) or 6 (RGB +
/// alpha) in its IHDR. The engine writes crops in RGB or RGBA, never with a tRNS chunk.
pub(crate) fn png_base64_has_alpha(encoded: &str) -> bool {
    // 36 base64 characters are the first 27 bytes: signature, IHDR length and type, width,
    // height, bit depth and colour type (byte 25).
    let Some(head) = encoded.get(..36) else {
        return false;
    };
    let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(head) else {
        return false;
    };
    bytes.starts_with(PNG_SIGNATURE)
        && bytes.get(12..16) == Some(b"IHDR".as_slice())
        && matches!(bytes.get(25), Some(4 | 6))
}

pub(crate) fn save_png_base64(preview_root: &Path, encoded: &str) -> AppResult<String> {
    if encoded.is_empty() {
        return Ok(String::new());
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(encoded)
        .map_err(|error| AppError::Validation(format!("Invalid preview image data: {error}")))?;
    save_bytes(preview_root, &bytes, PATCH_EXTENSION)
}

/// Stores an engine preview. The engine sends a PNG when the picture has transparency (a JPEG
/// would lose it) and a JPEG otherwise, in the same field; the file gets the extension of what
/// it holds.
pub(crate) fn save_jpeg_bytes(preview_root: &Path, bytes: &[u8]) -> AppResult<String> {
    let extension = if bytes.starts_with(PNG_SIGNATURE) {
        PATCH_EXTENSION
    } else {
        PREVIEW_EXTENSION
    };
    save_bytes(preview_root, bytes, extension)
}

/// Decodes an image buffer (PNG or baseline JPEG), downscales it to fit within
/// `THUMBNAIL_MAX_DIMENSION` (96 px), and stores the resulting JPEG in `preview_root`.
pub(crate) fn save_thumbnail_bytes(preview_root: &Path, bytes: &[u8]) -> AppResult<String> {
    let thumb = crate::thumbnail::make_thumbnail_jpeg(bytes, THUMBNAIL_MAX_DIMENSION)?;
    save_bytes(preview_root, &thumb, PREVIEW_EXTENSION)
}

/// Base64 variant of `save_thumbnail_bytes` for engine `media_info` preview payloads.
pub(crate) fn save_thumbnail_base64(preview_root: &Path, encoded: &str) -> AppResult<String> {
    if encoded.is_empty() {
        return Ok(String::new());
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(encoded)
        .map_err(|error| AppError::Validation(format!("Invalid preview image data: {error}")))?;
    save_thumbnail_bytes(preview_root, &bytes)
}

/// Reads an image file from disk and writes a <= 96 px JPEG thumbnail into `preview_root`.
#[cfg_attr(not(test), allow(dead_code))]
pub(crate) fn save_thumbnail_from_file(preview_root: &Path, path: &Path) -> AppResult<String> {
    let bytes = fs::read(path)?;
    save_thumbnail_bytes(preview_root, &bytes)
}

fn save_bytes(preview_root: &Path, bytes: &[u8], extension: &str) -> AppResult<String> {
    if bytes.is_empty() {
        return Ok(String::new());
    }
    let root = ensure_real_directory(preview_root)?;
    let digest = Sha256::digest(bytes);
    let mut stem = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(&mut stem, "{byte:02x}");
    }
    let destination = root.join(format!("{stem}{extension}"));
    match fs::symlink_metadata(&destination) {
        Ok(meta) if meta.file_type().is_symlink() || !meta.is_file() => {
            return Err(AppError::Validation(format!(
                "Unsafe preview cache entry: {}",
                destination.display()
            )));
        }
        // A cache file counts only when it holds exactly these bytes (it may be torn).
        Ok(meta)
            if meta.len() == bytes.len() as u64
                && fs::read(&destination).is_ok_and(|saved| saved == bytes) =>
        {
            return asset_url_for_file(&destination);
        }
        Ok(_) => {}
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        // Windows cannot look at a file that is being deleted; the fresh name below takes over.
        Err(_) => {}
    }

    let temporary = root.join(format!(".tmp-{}{extension}", Uuid::new_v4()));
    let write_result = (|| -> AppResult<PathBuf> {
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temporary)?;
        // No sync: this is a cache. A file a power cut lost or tore is found below (its
        // length or bytes differ from the picture) and written again.
        file.write_all(bytes)?;
        drop(file);
        if rename_with_retries(&temporary, &destination).is_ok() {
            return Ok(destination.clone());
        }
        // On Windows the name can stay taken by a file still in use or being deleted (the
        // viewer, an antivirus scan). The same picture under a fresh name serves as well; the
        // sweep removes it once nothing refers to it. Before, the crop was dropped and the
        // zoomed preview stayed soft (#230).
        let fresh = root.join(format!("{stem}-{}{extension}", Uuid::new_v4().simple()));
        fs::rename(&temporary, &fresh)?;
        Ok(fresh)
    })();
    if write_result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    asset_url_for_file(&write_result?)
}

/// Windows refuses a rename for a moment while another process has either file open (an
/// antivirus scan of the file just written, the viewer still reading the one it replaces), so a
/// refused rename is tried again a few times, about a quarter second in all (#230).
fn rename_with_retries(from: &Path, to: &Path) -> std::io::Result<()> {
    let mut attempt = 0;
    loop {
        match fs::rename(from, to) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound && attempt < 4 => {
                attempt += 1;
                std::thread::sleep(std::time::Duration::from_millis(25 * attempt));
            }
            result => return result,
        }
    }
}

/// Names written by `save_bytes`: the content digest, its fresh-name fallback,
/// and the temporary file left by an interrupted write.
pub(crate) fn is_generated_preview_name(path: &Path) -> bool {
    let Some(stem) = path.file_stem().and_then(|stem| stem.to_str()) else {
        return false;
    };
    if !matches!(
        path.extension().and_then(|ext| ext.to_str()),
        Some("jpg" | "png")
    ) {
        return false;
    }
    let hex = |value: &str, length: usize| {
        value.len() == length && value.bytes().all(|byte| byte.is_ascii_hexdigit())
    };
    if let Some(id) = stem.strip_prefix(".tmp-") {
        return Uuid::parse_str(id).is_ok();
    }
    if let Some((digest, id)) = stem.split_once('-') {
        return hex(digest, 64) && hex(id, 32);
    }
    hex(stem, 64)
}

/// Resolves a preview URL to a single `.jpg` or `.png` file directly inside `preview_root`,
/// rejecting `data:` URLs, non-asset schemes, traversal, subdirectories, and symlinks.
pub(crate) fn confined_preview_path(preview_root: &Path, url: &str) -> Option<PathBuf> {
    if url.is_empty() || url.starts_with("data:") || url.contains(['?', '#', '\0']) {
        return None;
    }
    let rest = ASSET_PREFIXES
        .iter()
        .find_map(|prefix| url.strip_prefix(prefix))?;
    let decoded = decode_uri_component(rest)?;
    if decoded.contains('\0') {
        return None;
    }
    let candidate = Path::new(&decoded);
    if !candidate.is_absolute()
        || candidate
            .components()
            .any(|c| matches!(c, Component::ParentDir | Component::CurDir))
    {
        return None;
    }
    let file_name = candidate.file_name()?.to_str()?;
    if file_name.is_empty()
        || file_name.starts_with('.')
        || !(file_name.ends_with(PREVIEW_EXTENSION) || file_name.ends_with(PATCH_EXTENSION))
        || file_name.contains(['/', '\\'])
    {
        return None;
    }
    let root = canonical_preview_root(preview_root)?;
    let root_simplified = simplify_path(&root);
    let parent = candidate.parent()?;
    let parent_matches = simplify_path(parent) == root_simplified
        || fs::canonicalize(parent)
            .ok()
            .is_some_and(|p| simplify_path(&p) == root_simplified);
    if !parent_matches {
        return None;
    }
    let resolved = root.join(file_name);
    if let Ok(meta) = fs::symlink_metadata(&resolved) {
        if meta.file_type().is_symlink() || !meta.is_file() {
            return None;
        }
    }
    Some(resolved)
}

pub(crate) fn runtime_preview_urls(runtime: &RuntimeStatus) -> Vec<&str> {
    let mut urls =
        Vec::with_capacity(8 + runtime.compare.slots.len() * 2 + runtime.job_steps.len());
    if let Some(patches) = &runtime.patches {
        for patch in [&patches.a, &patches.b] {
            urls.extend(patch.steps.iter().map(|step| step.url.as_str()));
        }
    }
    urls.push(runtime.result_preview_data_url.as_str());
    urls.push(runtime.comparison_preview_data_url.as_str());
    urls.push(runtime.comparison_pair.showing.preview_data_url.as_str());
    urls.push(runtime.comparison_pair.against.preview_data_url.as_str());
    if let Some(region) = &runtime.preview_original.region {
        urls.push(region.data_url.as_str());
    }
    if let Some(region) = &runtime.comparison_pair.showing.region {
        urls.push(region.data_url.as_str());
    }
    if let Some(region) = &runtime.comparison_pair.against.region {
        urls.push(region.data_url.as_str());
    }
    for slot in &runtime.compare.slots {
        urls.push(slot.preview_data_url.as_str());
        if let Some(region) = &slot.region {
            urls.push(region.data_url.as_str());
        }
    }
    for step in &runtime.job_steps {
        urls.push(step.preview_url.as_str());
    }
    for saving in &runtime.saving {
        urls.push(saving.preview_url.as_str());
    }
    urls
}

pub(crate) fn referenced_paths_with_extras(
    preview_root: &Path,
    db: &Database,
    runtime: Option<&RuntimeStatus>,
    extra_urls: &[String],
) -> AppResult<HashSet<PathBuf>> {
    let mut referenced = HashSet::new();
    for (_, url) in db.list_media_previews()? {
        if let Some(path) = confined_preview_path(preview_root, &url) {
            referenced.insert(path);
        }
    }
    for (_, url) in db.list_media_thumbnails()? {
        if let Some(path) = confined_preview_path(preview_root, &url) {
            referenced.insert(path);
        }
    }
    if let Some(runtime) = runtime {
        for url in runtime_preview_urls(runtime) {
            if let Some(path) = confined_preview_path(preview_root, url) {
                referenced.insert(path);
            }
        }
    }
    for url in extra_urls {
        if let Some(path) = confined_preview_path(preview_root, url) {
            referenced.insert(path);
        }
    }
    Ok(referenced)
}

pub(crate) fn remove_if_unreferenced_with_extras(
    preview_root: &Path,
    db: &Database,
    runtime: Option<&RuntimeStatus>,
    extra_urls: &[String],
    urls: &[&str],
) -> AppResult<()> {
    if urls.is_empty() {
        return Ok(());
    }
    let referenced = referenced_paths_with_extras(preview_root, db, runtime, extra_urls)?;
    for url in urls {
        if let Some(path) = confined_preview_path(preview_root, url) {
            if !referenced.contains(&path) {
                remove_regular_file(&path)?;
            }
        }
    }
    Ok(())
}

pub(crate) fn remove_if_unreferenced(
    preview_root: &Path,
    db: &Database,
    runtime: Option<&RuntimeStatus>,
    urls: &[&str],
) -> AppResult<()> {
    remove_if_unreferenced_with_extras(preview_root, db, runtime, &[], urls)
}

#[cfg(test)]
pub(crate) fn sweep_unreferenced(
    preview_root: &Path,
    db: &Database,
    runtime: Option<&RuntimeStatus>,
) -> AppResult<usize> {
    sweep_unreferenced_with_extras(preview_root, db, runtime, &[])
}

pub(crate) fn sweep_unreferenced_with_extras(
    preview_root: &Path,
    db: &Database,
    runtime: Option<&RuntimeStatus>,
    extra_urls: &[String],
) -> AppResult<usize> {
    sweep_unreferenced_protected(preview_root, db, runtime, extra_urls, &Default::default())
}

pub(crate) fn sweep_unreferenced_at_start(
    preview_root: &Path,
    db: &Database,
    settings: &crate::types::UiSettings,
) -> AppResult<usize> {
    let protected = crate::paths::ProtectedSet::configured_directories(settings);
    sweep_unreferenced_protected(preview_root, db, None, &[], &protected)
}

fn sweep_unreferenced_protected(
    preview_root: &Path,
    db: &Database,
    runtime: Option<&RuntimeStatus>,
    extra_urls: &[String],
    protected: &crate::paths::ProtectedSet,
) -> AppResult<usize> {
    match fs::symlink_metadata(preview_root) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(0),
        Err(error) => return Err(error.into()),
        Ok(meta) if meta.file_type().is_symlink() || !meta.is_dir() => {
            return Err(AppError::Validation(format!(
                "Unsafe preview folder: {}",
                preview_root.display()
            )));
        }
        Ok(_) => {}
    }
    let root = fs::canonicalize(preview_root)?;
    let referenced = referenced_paths_with_extras(&root, db, runtime, extra_urls)?;
    let mut removed = 0;
    for entry in fs::read_dir(&root)? {
        let entry = entry?;
        let path = root.join(entry.file_name());
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
            Err(error) => return Err(error.into()),
        };
        if meta.file_type().is_symlink() || !meta.is_file() {
            continue;
        }
        if is_generated_preview_name(&path)
            && !protected.overlaps(&path)
            && !referenced.contains(&path)
        {
            remove_regular_file(&path)?;
            removed += 1;
        }
    }
    Ok(removed)
}

pub(crate) fn prune_missing_references(state: &AppState) -> AppResult<()> {
    let preview_root = &state.paths.preview_root;
    let database = lock(&state.database)?;
    let mut runtime = lock(&state.runtime)?;
    for (id, url) in database.list_media_previews()? {
        if let Some(path) = confined_preview_path(preview_root, &url) {
            if !path.is_file() {
                database.clear_media_preview(&id)?;
            }
        }
    }
    for (id, url) in database.list_media_thumbnails()? {
        if let Some(path) = confined_preview_path(preview_root, &url) {
            if !path.is_file() {
                database.clear_media_thumbnail(&id)?;
            }
        }
    }
    let clear_if_missing = |url: &mut String| {
        if let Some(path) = confined_preview_path(preview_root, url) {
            if !path.is_file() {
                url.clear();
                return true;
            }
        }
        false
    };
    clear_if_missing(&mut runtime.result_preview_data_url);
    if let Ok(mut source_url) = state.worker.source_preview_data_url.lock() {
        if clear_if_missing(&mut source_url) {
            state
                .worker
                .source_preview_fresh
                .store(false, std::sync::atomic::Ordering::SeqCst);
        }
    }
    clear_if_missing(&mut runtime.comparison_preview_data_url);
    clear_if_missing(&mut runtime.comparison_pair.showing.preview_data_url);
    clear_if_missing(&mut runtime.comparison_pair.against.preview_data_url);
    for step in &mut runtime.job_steps {
        clear_if_missing(&mut step.preview_url);
    }
    if let Some(patches) = &mut runtime.patches {
        for patch in [&mut patches.a, &mut patches.b] {
            for step in &mut patch.steps {
                clear_if_missing(&mut step.url);
            }
        }
    }
    let clear_region_if_missing = |region: &mut Option<crate::compare::RegionResult>| {
        if region
            .as_ref()
            .and_then(|r| confined_preview_path(preview_root, &r.data_url))
            .is_some_and(|path| !path.is_file())
        {
            *region = None;
        }
    };
    clear_region_if_missing(&mut runtime.preview_original.region);
    clear_region_if_missing(&mut runtime.comparison_pair.showing.region);
    clear_region_if_missing(&mut runtime.comparison_pair.against.region);
    for slot in &mut runtime.compare.slots {
        if clear_if_missing(&mut slot.preview_data_url) {
            slot.status = crate::compare::CompareStatus::Error;
            slot.error = "Preview cache was cleared.".into();
        }
        clear_region_if_missing(&mut slot.region);
    }
    Ok(())
}

fn ensure_real_directory(dir: &Path) -> AppResult<PathBuf> {
    fs::create_dir_all(dir)?;
    let meta = fs::symlink_metadata(dir)?;
    if meta.file_type().is_symlink() || !meta.is_dir() {
        return Err(AppError::Validation(format!(
            "Unsafe preview folder: {}",
            dir.display()
        )));
    }
    Ok(fs::canonicalize(dir)?)
}

fn canonical_preview_root(preview_root: &Path) -> Option<PathBuf> {
    match fs::symlink_metadata(preview_root) {
        Ok(meta) if meta.file_type().is_symlink() || !meta.is_dir() => None,
        Ok(_) => fs::canonicalize(preview_root).ok(),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            Some(preview_root.to_path_buf())
        }
        Err(_) => None,
    }
}

fn remove_regular_file(path: &Path) -> AppResult<()> {
    match fs::symlink_metadata(path) {
        Ok(meta) if !meta.file_type().is_symlink() && meta.is_file() => {
            match fs::remove_file(path) {
                Ok(()) => Ok(()),
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
                Err(error) => Err(error.into()),
            }
        }
        Ok(_) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

fn simplify_path(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        if let Some(s) = path.to_str() {
            if let Some(stripped) = s.strip_prefix(r"\\?\") {
                if !stripped.starts_with(r"UNC\") {
                    return PathBuf::from(stripped);
                }
            }
        }
    }
    path.to_path_buf()
}

fn asset_url_for_file(path: &Path) -> AppResult<String> {
    let simplified = simplify_path(path);
    let raw = simplified
        .to_str()
        .ok_or_else(|| AppError::Validation("preview path is not valid UTF-8".into()))?;
    let origin = if cfg!(windows) || cfg!(target_os = "android") {
        "http://asset.localhost"
    } else {
        "asset://localhost"
    };
    Ok(format!("{origin}/{}", encode_uri_component(raw)))
}

fn is_unreserved_uri_component(byte: u8) -> bool {
    byte.is_ascii_alphanumeric()
        || matches!(
            byte,
            b'-' | b'_' | b'.' | b'!' | b'~' | b'*' | b'\'' | b'(' | b')'
        )
}

fn encode_uri_component(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for byte in input.as_bytes() {
        if is_unreserved_uri_component(*byte) {
            out.push(*byte as char);
        } else {
            use std::fmt::Write as _;
            let _ = write!(&mut out, "%{byte:02X}");
        }
    }
    out
}

fn decode_uri_component(input: &str) -> Option<String> {
    let bytes = input.as_bytes();
    let mut decoded = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            let hi = hex_nibble(*bytes.get(i + 1)?)?;
            let lo = hex_nibble(*bytes.get(i + 2)?)?;
            decoded.push((hi << 4) | lo);
            i += 3;
        } else {
            decoded.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(decoded).ok()
}

fn hex_nibble(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    #[test]
    fn a_crop_whose_name_is_held_open_is_saved_under_a_fresh_name() {
        // #230: Windows refuses to replace a file another process has open (the viewer, an
        // antivirus scan). The crop was dropped and the zoomed preview stayed soft.
        use std::os::windows::fs::OpenOptionsExt;
        let dir = tempfile::tempdir().unwrap();
        let preview_root = fs::canonicalize(dir.path()).unwrap();
        let bytes = b"\x89PNG-crop";
        let mut stem = String::new();
        for byte in Sha256::digest(bytes) {
            use std::fmt::Write as _;
            let _ = write!(&mut stem, "{byte:02x}");
        }
        let held = preview_root.join(format!("{stem}{PATCH_EXTENSION}"));
        fs::write(&held, b"an older, shorter file").unwrap();
        let _open = fs::OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&held)
            .unwrap();
        let encoded = base64::engine::general_purpose::STANDARD.encode(bytes);
        let url = save_png_base64(&preview_root, &encoded).unwrap();
        let saved = confined_preview_path(&preview_root, &url).unwrap();
        assert_ne!(saved, held);
        assert_eq!(fs::read(saved).unwrap(), bytes);
    }

    #[test]
    fn a_missing_or_torn_cache_file_is_written_again() {
        // The cache is written without a sync, so after a power cut a file can be missing, cut
        // short, or have its full length with nothing (zeros) in it. All three are rebuilt.
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");
        let bytes = b"\xff\xd8\xff\xe0jpeg-cache-entry";
        let url = save_jpeg_bytes(&preview_root, bytes).unwrap();
        let path = confined_preview_path(&preview_root, &url).unwrap();
        for torn in [
            None,
            Some(vec![]),
            Some(bytes[..5].to_vec()),
            Some(vec![0; bytes.len()]),
        ] {
            match &torn {
                None => fs::remove_file(&path).unwrap(),
                Some(content) => fs::write(&path, content).unwrap(),
            }
            let again = save_jpeg_bytes(&preview_root, bytes).unwrap();
            assert_eq!(again, url, "{torn:?}");
            assert_eq!(fs::read(&path).unwrap(), bytes, "{torn:?}");
        }
        let files: Vec<_> = fs::read_dir(&preview_root).unwrap().collect();
        assert_eq!(files.len(), 1, "no temporary file stays behind");
    }

    /// `cargo test --lib preview_save_bench -- --ignored --nocapture`: the same run before
    /// and after dropping the sync.
    #[test]
    #[ignore = "micro-benchmark: run by hand"]
    fn preview_save_bench() {
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");
        let mut times = Vec::new();
        for n in 0..60u32 {
            let mut bytes = vec![0xffu8, 0xd8, 0xff, 0xe0];
            bytes.extend(
                (0..300_000u32).map(|i| (i.wrapping_mul(2654435761).wrapping_add(n) >> 7) as u8),
            );
            let start = std::time::Instant::now();
            save_jpeg_bytes(&preview_root, &bytes).unwrap();
            times.push(start.elapsed().as_secs_f64() * 1000.0);
        }
        times.sort_by(|a, b| a.partial_cmp(b).unwrap());
        println!(
            "PREVIEWBENCH save_jpeg_bytes(300 kB, new file) median={:.3}ms",
            times[times.len() / 2]
        );
    }

    #[test]
    fn png_alpha_is_read_from_the_header() {
        // PNG headers as Pillow writes them for a 2 x 2 picture in RGBA, RGB and LA.
        assert!(png_base64_has_alpha(
            "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABy"
        ));
        assert!(png_base64_has_alpha(
            "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAQAAADY"
        ));
        assert!(!png_base64_has_alpha(
            "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD9"
        ));
        assert!(!png_base64_has_alpha(
            "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgH"
        ));
        assert!(!png_base64_has_alpha("iVBORw0KGgo"));
        assert!(!png_base64_has_alpha(""));
    }

    #[test]
    fn png_alpha_handles_25_byte_base64_head_without_panicking() {
        let mut head_25 = Vec::from(PNG_SIGNATURE);
        head_25.extend_from_slice(&13u32.to_be_bytes());
        head_25.extend_from_slice(b"IHDR");
        head_25.extend_from_slice(&2u32.to_be_bytes());
        head_25.extend_from_slice(&2u32.to_be_bytes());
        head_25.push(8); // bit depth; colour type (byte 25) is missing
        assert_eq!(head_25.len(), 25);
        let encoded_25 = base64::engine::general_purpose::STANDARD.encode(&head_25);
        assert_eq!(encoded_25.len(), 36);
        assert!(encoded_25.ends_with("=="));
        assert!(!png_base64_has_alpha(&encoded_25));

        let mut rgb_png = head_25.clone();
        rgb_png.extend_from_slice(&[2, 0, 0, 0]); // colour type 2 (RGB) + CRC placeholder
        rgb_png.extend_from_slice(b"\x00\x00\x00\x00IEND\xae\x42\x60\x82");
        assert!(!png_base64_has_alpha(
            &base64::engine::general_purpose::STANDARD.encode(&rgb_png)
        ));

        let mut rgba_png = head_25;
        rgba_png.extend_from_slice(&[6, 0, 0, 0]); // colour type 6 (RGBA) + CRC placeholder
        rgba_png.extend_from_slice(b"\x00\x00\x00\x00IEND\xae\x42\x60\x82");
        assert!(png_base64_has_alpha(
            &base64::engine::general_purpose::STANDARD.encode(&rgba_png)
        ));
    }

    #[test]
    fn saves_by_content_hash_and_deduplicates_identical_jpegs() {
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");
        let bytes_a = b"\xff\xd8\xff\xe0jpeg-a";
        let bytes_b = b"\xff\xd8\xff\xe0jpeg-b";

        let url_a1 = save_jpeg_bytes(&preview_root, bytes_a).unwrap();
        let url_a2 = save_jpeg_bytes(&preview_root, bytes_a).unwrap();
        let url_b = save_jpeg_bytes(&preview_root, bytes_b).unwrap();

        assert_eq!(url_a1, url_a2);
        assert_ne!(url_a1, url_b);
        let path_a = confined_preview_path(&preview_root, &url_a1).unwrap();
        let path_b = confined_preview_path(&preview_root, &url_b).unwrap();
        assert_eq!(fs::read(&path_a).unwrap(), bytes_a);
        assert_eq!(fs::read(&path_b).unwrap(), bytes_b);
        let files: Vec<_> = fs::read_dir(&preview_root).unwrap().collect();
        assert_eq!(files.len(), 2);
    }

    #[test]
    fn a_preview_with_transparency_is_stored_as_png_and_a_jpeg_as_before() {
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");
        let png = b"\x89PNG\r\n\x1a\nrgba-preview";
        let jpeg = b"\xff\xd8\xff\xe0rgb-preview";

        let png_url = save_jpeg_base64(
            &preview_root,
            &base64::engine::general_purpose::STANDARD.encode(png),
        )
        .unwrap();
        let jpeg_url = save_jpeg_bytes(&preview_root, jpeg).unwrap();

        assert!(png_url.ends_with(".png"), "{png_url}");
        assert!(jpeg_url.ends_with(".jpg"), "{jpeg_url}");
        let png_path = confined_preview_path(&preview_root, &png_url).unwrap();
        assert_eq!(fs::read(&png_path).unwrap(), png);
        // A picture saved by an older version still resolves.
        let old = preview_root.join(format!("{}.jpg", "0".repeat(64)));
        fs::write(&old, jpeg).unwrap();
        assert!(confined_preview_path(&preview_root, &asset_url_for_file(&old).unwrap()).is_some());
        // The same bytes always give the same name; the formats never share one.
        assert_eq!(png_url, save_jpeg_bytes(&preview_root, png).unwrap());
        assert_ne!(
            png_url.trim_end_matches(".png"),
            jpeg_url.trim_end_matches(".jpg")
        );
    }

    #[test]
    fn rejects_urls_outside_preview_folder_and_symlinks() {
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");
        fs::create_dir_all(&preview_root).unwrap();
        let valid_url = save_jpeg_bytes(&preview_root, b"valid-jpeg").unwrap();
        assert!(confined_preview_path(&preview_root, &valid_url).is_some());

        let outside = dir.path().join("secret.jpg");
        fs::write(&outside, b"secret").unwrap();
        let sub = preview_root.join("nested");
        fs::create_dir_all(&sub).unwrap();
        let nested_file = sub.join("a.jpg");
        fs::write(&nested_file, b"nested").unwrap();

        let root_str = fs::canonicalize(&preview_root)
            .unwrap()
            .to_string_lossy()
            .into_owned();
        let traversal = format!(
            "asset://localhost/{}",
            encode_uri_component(&format!("{root_str}/../secret.jpg"))
        );
        let outside_url = asset_url_for_file(&outside).unwrap();
        let nested_url = asset_url_for_file(&nested_file).unwrap();

        for rejected in [
            "",
            "data:image/jpeg;base64,abc",
            "/etc/passwd",
            "file:///etc/passwd",
            "http://evil.localhost/etc/passwd",
            "asset://localhost/%2Fetc%2Fpasswd",
            "http://asset.localhost/%2Fetc%2Fpasswd",
            &outside_url,
            &traversal,
            &nested_url,
            &format!("{valid_url}?foo=1"),
            &format!("{valid_url}#frag"),
            "asset://localhost/%2Ftmp%00bad.jpg",
        ] {
            assert!(
                confined_preview_path(&preview_root, rejected).is_none(),
                "expected URL to be rejected: {rejected}"
            );
        }

        #[cfg(unix)]
        {
            let link = preview_root.join("escape.jpg");
            std::os::unix::fs::symlink(&outside, &link).unwrap();
            let link_url = asset_url_for_file(&link).unwrap();
            assert!(confined_preview_path(&preview_root, &link_url).is_none());
        }
    }

    #[test]
    fn patch_pictures_are_png_files_in_the_same_folder_with_the_same_confinement() {
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");
        let png = base64::engine::general_purpose::STANDARD.encode(b"\x89PNG-bytes");
        let url = save_png_base64(&preview_root, &png).unwrap();
        let path = confined_preview_path(&preview_root, &url).unwrap();
        assert!(path.to_string_lossy().ends_with(".png"));
        assert_eq!(fs::read(&path).unwrap(), b"\x89PNG-bytes");
        // Other extensions, hidden files and a link are refused as before.
        let other = preview_root.join("a.gif");
        fs::write(&other, b"x").unwrap();
        assert!(
            confined_preview_path(&preview_root, &asset_url_for_file(&other).unwrap()).is_none()
        );
        let hidden = preview_root.join(".hidden.png");
        fs::write(&hidden, b"x").unwrap();
        assert!(
            confined_preview_path(&preview_root, &asset_url_for_file(&hidden).unwrap()).is_none()
        );
        assert!(confined_preview_path(&preview_root, &format!("{url}?x=1")).is_none());
        #[cfg(unix)]
        {
            let outside = dir.path().join("secret.png");
            fs::write(&outside, b"secret").unwrap();
            let link = preview_root.join("escape.png");
            std::os::unix::fs::symlink(&outside, &link).unwrap();
            assert!(
                confined_preview_path(&preview_root, &asset_url_for_file(&link).unwrap()).is_none()
            );
        }
        assert!(save_png_base64(&preview_root, "").unwrap().is_empty());
    }

    #[test]
    fn the_running_job_s_step_pictures_are_referenced() {
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");
        let db = Database::open(&dir.path().join("localsr.sqlite3")).unwrap();
        let step_url = save_jpeg_bytes(&preview_root, b"\xff\xd8step").unwrap();
        let other_url = save_jpeg_bytes(&preview_root, b"\xff\xd8other").unwrap();
        let mut runtime = RuntimeStatus::default();
        runtime.job_steps.push(crate::types::JobStep {
            preview_url: step_url.clone(),
            ..Default::default()
        });
        assert_eq!(
            sweep_unreferenced(&preview_root, &db, Some(&runtime)).unwrap(),
            1
        );
        assert!(confined_preview_path(&preview_root, &step_url).is_some_and(|p| p.is_file()));
        assert!(!confined_preview_path(&preview_root, &other_url).is_some_and(|p| p.is_file()));
        // Once the job ends, nothing holds the picture.
        let released = runtime.take_job_steps();
        assert_eq!(released, vec![step_url.clone()]);
        remove_if_unreferenced(&preview_root, &db, Some(&runtime), &[&step_url]).unwrap();
        assert!(!confined_preview_path(&preview_root, &step_url).is_some_and(|p| p.is_file()));
    }

    #[test]
    fn active_region_crops_survive_sweep_and_missing_ones_are_pruned() {
        let dir = tempfile::tempdir().unwrap();
        let dir_root = fs::canonicalize(dir.path()).unwrap();
        let state = AppState::from_paths(crate::paths::AppPaths::under(&dir_root)).unwrap();
        let preview_root = &state.paths.preview_root;
        let photo = dir_root.join("photo.png");
        fs::write(&photo, b"photo").unwrap();
        {
            let db = lock(&state.database).unwrap();
            db.insert_media("m1", photo.to_str().unwrap(), "photo.png", "image")
                .unwrap();
        }
        let orig_url = save_png_base64(
            preview_root,
            &base64::engine::general_purpose::STANDARD.encode(b"\x89PNG-orig"),
        )
        .unwrap();
        let show_url = save_png_base64(
            preview_root,
            &base64::engine::general_purpose::STANDARD.encode(b"\x89PNG-show"),
        )
        .unwrap();
        let orphan_url = save_png_base64(
            preview_root,
            &base64::engine::general_purpose::STANDARD.encode(b"\x89PNG-orphan"),
        )
        .unwrap();

        let bounds = crate::compare::Region {
            x: 0,
            y: 0,
            width: 10,
            height: 10,
            target_width: 20,
            target_height: 20,
        };
        let slot_url = {
            let db = lock(&state.database).unwrap();
            let mut runtime = lock(&state.runtime).unwrap();
            runtime.preview_original.region = Some(crate::compare::RegionResult {
                bounds,
                data_url: orig_url.clone(),
                has_alpha: false,
            });
            runtime.comparison_pair.showing.region = Some(crate::compare::RegionResult {
                bounds,
                data_url: show_url.clone(),
                has_alpha: false,
            });
            let preview_reqs = crate::compare::plan(
                &db,
                &mut runtime.compare,
                &[crate::compare::ComparePick::Original {
                    media_id: "m1".into(),
                }],
            )
            .unwrap();
            let mut preview_ans = preview_reqs[0]["data"].clone();
            preview_ans["jpeg_base64"] = serde_json::json!(
                base64::engine::general_purpose::STANDARD.encode(b"\xff\xd8slot")
            );
            preview_ans["width"] = serde_json::json!(100);
            preview_ans["height"] = serde_json::json!(100);
            crate::compare::apply(&db, &mut runtime.compare, preview_root, &preview_ans, false)
                .unwrap();
            let region_reqs =
                crate::compare::plan_regions(&db, &mut runtime.compare, &[Some(bounds)]).unwrap();
            let mut region_ans = region_reqs[0]["data"].clone();
            region_ans["png_base64"] = serde_json::json!(
                base64::engine::general_purpose::STANDARD.encode(b"\x89PNG-slot")
            );
            crate::compare::apply_region(
                &db,
                &mut runtime.compare,
                preview_root,
                &region_ans,
                false,
            )
            .unwrap();
            runtime.compare.slots[0]
                .region
                .as_ref()
                .unwrap()
                .data_url
                .clone()
        };

        {
            let db = lock(&state.database).unwrap();
            let runtime = lock(&state.runtime).unwrap();
            assert_eq!(
                sweep_unreferenced(preview_root, &db, Some(&runtime)).unwrap(),
                1
            );
        }
        assert!(confined_preview_path(preview_root, &orig_url).is_some_and(|p| p.is_file()));
        assert!(confined_preview_path(preview_root, &show_url).is_some_and(|p| p.is_file()));
        assert!(confined_preview_path(preview_root, &slot_url).is_some_and(|p| p.is_file()));
        assert!(!confined_preview_path(preview_root, &orphan_url).is_some_and(|p| p.is_file()));

        // Deleting one region crop file on disk causes prune_missing_references to clear it.
        fs::remove_file(confined_preview_path(preview_root, &orig_url).unwrap()).unwrap();
        prune_missing_references(&state).unwrap();
        let runtime = lock(&state.runtime).unwrap();
        assert!(runtime.preview_original.region.is_none());
        assert!(runtime.comparison_pair.showing.region.is_some());
        assert!(runtime.compare.slots[0].region.is_some());
    }

    #[test]
    fn thumbnail_generator_produces_at_most_96px_jpeg_and_handles_corrupt_and_missing_safely() {
        let dir = tempfile::tempdir().unwrap();
        let preview_root = dir.path().join("previews");

        // Build a valid 240x120 RGB PNG on disk (width > 96, 2:1 aspect ratio).
        let src_png = dir.path().join("wide.png");
        fs::write(&src_png, test_png_rgb(240, 120)).unwrap();

        let thumb_url = save_thumbnail_from_file(&preview_root, &src_png).unwrap();
        assert!(thumb_url.ends_with(".jpg"), "{thumb_url}");
        let thumb_path = confined_preview_path(&preview_root, &thumb_url).unwrap();
        let thumb_bytes = fs::read(&thumb_path).unwrap();
        assert!(thumb_bytes.starts_with(&[0xFF, 0xD8]), "expected JPEG SOI");
        let (w, h) = crate::thumbnail::jpeg_dimensions(&thumb_bytes).unwrap();
        assert!(
            w <= THUMBNAIL_MAX_DIMENSION && h <= THUMBNAIL_MAX_DIMENSION,
            "{w}x{h}"
        );
        assert_eq!((w, h), (96, 48));

        // Corrupt bytes and missing files fail cleanly without panicking or leaving temp files.
        let corrupt = dir.path().join("corrupt.jpg");
        fs::write(&corrupt, b"\xff\xd8\xff\xc0truncated-garbage").unwrap();
        assert!(save_thumbnail_from_file(&preview_root, &corrupt).is_err());

        let missing = dir.path().join("does-not-exist.png");
        assert!(save_thumbnail_from_file(&preview_root, &missing).is_err());

        let entries: Vec<_> = fs::read_dir(&preview_root).unwrap().collect();
        assert_eq!(entries.len(), 1, "only the valid thumbnail should remain");

        // Saving the same image via base64 deduplicates to the exact same cache entry.
        let encoded = base64::engine::general_purpose::STANDARD.encode(fs::read(&src_png).unwrap());
        let again = save_thumbnail_base64(&preview_root, &encoded).unwrap();
        assert_eq!(again, thumb_url);
        assert!(save_thumbnail_base64(&preview_root, "").unwrap().is_empty());
        assert_eq!(fs::read_dir(&preview_root).unwrap().count(), 1);
    }

    fn test_png_rgb(width: u32, height: u32) -> Vec<u8> {
        use flate2::{write::ZlibEncoder, Compression};
        let mut raw = Vec::with_capacity((width as usize * 3 + 1) * height as usize);
        for y in 0..height {
            raw.push(0); // filter: None
            for x in 0..width {
                raw.push(((x * 255) / width.max(1)) as u8);
                raw.push(((y * 255) / height.max(1)) as u8);
                raw.push(128);
            }
        }
        let mut encoder = ZlibEncoder::new(Vec::new(), Compression::fast());
        encoder.write_all(&raw).unwrap();
        let compressed = encoder.finish().unwrap();

        fn push_chunk(out: &mut Vec<u8>, kind: &[u8; 4], data: &[u8]) {
            out.extend_from_slice(&(data.len() as u32).to_be_bytes());
            out.extend_from_slice(kind);
            out.extend_from_slice(data);
            let mut crc: u32 = 0xFFFF_FFFF;
            for &b in kind.iter().chain(data.iter()) {
                crc ^= u32::from(b);
                for _ in 0..8 {
                    crc = if crc & 1 != 0 {
                        (crc >> 1) ^ 0xEDB8_8320
                    } else {
                        crc >> 1
                    };
                }
            }
            out.extend_from_slice(&(!crc).to_be_bytes());
        }

        let mut png = Vec::from(PNG_SIGNATURE);
        let mut ihdr = Vec::with_capacity(13);
        ihdr.extend_from_slice(&width.to_be_bytes());
        ihdr.extend_from_slice(&height.to_be_bytes());
        ihdr.extend_from_slice(&[8, 2, 0, 0, 0]);
        push_chunk(&mut png, b"IHDR", &ihdr);
        push_chunk(&mut png, b"IDAT", &compressed);
        push_chunk(&mut png, b"IEND", &[]);
        png
    }
}
