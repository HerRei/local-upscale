//! Room on the output's volume, so a job that cannot be written is refused before it queues.
//!
//! The engine decides for itself with `src/localsr/core/disk_space.py`; this is the same
//! estimate and reserve, from what the host knows before the job runs. Both are tested
//! against `tests/fixtures/disk_estimate_cases.json`. The host cannot see an image's
//! transparency or the codec a video job resolves to, so it never asks for more than
//! the engine will: the engine's check is the exact one.

use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::types::MediaItem;

/// The measured swap headroom on non-Windows systems.
const SYSTEM_RESERVE: u64 = 8_000_000_000;
/// The Windows floor leaves room for page-file growth and the OS (see disk_space.py).
const WINDOWS_SYSTEM_RESERVE: u64 = 3_000_000_000;
const OTHER_RESERVE: u64 = 1_000_000_000;
/// A data volume (a USB stick, an SD card, a second drive) keeps a quarter of what a job
/// writes there, at least this and at most `OTHER_RESERVE` (see disk_space.py, A2-12).
const OTHER_MIN_RESERVE: u64 = 16_000_000;
/// Headers, an ICC profile and EXIF around the pixels.
const SLACK: u64 = 1 << 20;
/// The output memmap holds three uint8 or uint16 samples per pixel.
const MEMMAP_CHANNELS: u64 = 3;
const VIDEO_BYTES_PER_PIXEL_FRAME: u64 = 20;

/// What a job the stopped queue did not start says; the status line says the rest.
pub const NOT_STARTED: &str =
    "Not started: the queue stopped because there was not enough free disk space.";

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Volume {
    pub free: u64,
    pub total: u64,
    pub system: bool,
}

#[cfg(test)]
pub fn reserve(volume: &Volume) -> u64 {
    reserve_with_override(
        volume,
        &std::env::var("LOCALSR_DISK_RESERVE_BYTES").unwrap_or_default(),
        cfg!(windows),
    )
}

/// What must stay free beside `need` bytes: on a data volume a quarter of them, between
/// 16 MB and 1 GB; the system volume keeps its full reserve (A2-12).
pub fn reserve_for_need(volume: &Volume, need: u64) -> u64 {
    reserve_with_override_for(
        volume,
        &std::env::var("LOCALSR_DISK_RESERVE_BYTES").unwrap_or_default(),
        cfg!(windows),
        Some(need),
    )
}

#[cfg(test)]
fn reserve_with_override(volume: &Volume, value: &str, windows: bool) -> u64 {
    reserve_with_override_for(volume, value, windows, None)
}

fn reserve_with_override_for(
    volume: &Volume,
    value: &str,
    windows: bool,
    need: Option<u64>,
) -> u64 {
    let mut parsed = Some(0_u64);
    let attributes = value.chars().map(decimal_digit).collect::<Option<Vec<_>>>();
    if let Some(digits) = attributes.filter(|digits| !digits.is_empty()) {
        for digit in digits {
            parsed = parsed.and_then(|n| n.checked_mul(10)?.checked_add(u64::from(digit)));
        }
        return parsed.unwrap_or(u64::MAX);
    }
    if !volume.system {
        need.map_or(OTHER_RESERVE, |need| {
            OTHER_RESERVE.min(OTHER_MIN_RESERVE.max(need / 4))
        })
    } else if windows {
        WINDOWS_SYSTEM_RESERVE
    } else {
        SYSTEM_RESERVE
    }
}

fn decimal_digit(character: char) -> Option<u32> {
    const ZEROES: &[u32] = &[
        0x30, 0x660, 0x6F0, 0x7C0, 0x966, 0x9E6, 0xA66, 0xAE6, 0xB66, 0xBE6, 0xC66, 0xCE6, 0xD66,
        0xDE6, 0xE50, 0xED0, 0xF20, 0x1040, 0x1090, 0x17E0, 0x1810, 0x1946, 0x19D0, 0x1A80, 0x1A90,
        0x1B50, 0x1BB0, 0x1C40, 0x1C50, 0xA620, 0xA8D0, 0xA900, 0xA9D0, 0xA9F0, 0xAA50, 0xABF0,
        0xFF10, 0x104A0, 0x10D30, 0x10D40, 0x11066, 0x110F0, 0x11136, 0x111D0, 0x112F0, 0x11450,
        0x114D0, 0x11650, 0x116C0, 0x116D0, 0x116DA, 0x11730, 0x118E0, 0x11950, 0x11BF0, 0x11C50,
        0x11D50, 0x11DA0, 0x11DE0, 0x11F50, 0x16130, 0x16A60, 0x16AC0, 0x16B50, 0x16D70, 0x1CCF0,
        0x1D7CE, 0x1D7D8, 0x1D7E2, 0x1D7EC, 0x1D7F6, 0x1E140, 0x1E2F0, 0x1E4F0, 0x1E5F1, 0x1E950,
        0x1FBF0,
    ];
    let code = character as u32;
    ZEROES
        .iter()
        .find_map(|zero| code.checked_sub(*zero).filter(|digit| *digit < 10))
}

/// Decimal units, as the app's other size messages.
pub fn format_size(bytes: u64) -> String {
    if bytes >= 1_000_000_000 {
        format!("{:.1} GB", bytes as f64 / 1e9)
    } else if bytes >= 1_000_000 {
        format!("{:.0} MB", bytes as f64 / 1e6)
    } else {
        format!("{:.0} KB", bytes as f64 / 1e3)
    }
}

pub fn encoded_bound(format: &str, width: u64, height: u64, alpha: bool, bit_depth: u8) -> u64 {
    let calculate = || -> Option<u64> {
        let pixels = width.checked_mul(height)?;
        let bytes_per_sample = if bit_depth == 16 { 2_u64 } else { 1_u64 };
        match format.to_ascii_lowercase().as_str() {
            "jpg" | "jpeg" => 2_u64.checked_mul(pixels)?.checked_add(SLACK),
            "heic" => pixels.checked_add(SLACK),
            "webp" => (if alpha { 3_u64 } else { 2 })
                .checked_mul(pixels)?
                .checked_add(SLACK),
            _ => {
                let raw = (if alpha { 4_u64 } else { 3 })
                    .checked_mul(bytes_per_sample)?
                    .checked_mul(pixels)?;
                raw.checked_add(raw / 256)?
                    .checked_add(height)?
                    .checked_add(SLACK)
            }
        }
    };
    calculate().unwrap_or(u64::MAX)
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ImageNeed {
    /// The output memmap, at the model's native scale.
    pub scratch: u64,
    /// The encoded temporary; the final name links to it.
    pub encoded: u64,
}

impl ImageNeed {
    pub fn total(&self) -> u64 {
        self.scratch.saturating_add(self.encoded)
    }
}

pub fn image_need(
    width: u64,
    height: u64,
    scale: u64,
    output_scale: u64,
    format: &str,
    alpha: bool,
    bit_depth: u8,
) -> ImageNeed {
    let saved = if output_scale == 0 {
        scale
    } else {
        output_scale
    };
    image_need_sized(
        width,
        height,
        scale,
        (width.saturating_mul(saved), height.saturating_mul(saved)),
        format,
        alpha,
        bit_depth,
    )
}

/// `image_need` for a saved picture of exactly `saved` pixels (a target size).
pub fn image_need_sized(
    width: u64,
    height: u64,
    scale: u64,
    saved: (u64, u64),
    format: &str,
    alpha: bool,
    bit_depth: u8,
) -> ImageNeed {
    let bytes_per_sample = if bit_depth == 16 { 2_u64 } else { 1_u64 };
    ImageNeed {
        scratch: MEMMAP_CHANNELS
            .checked_mul(bytes_per_sample)
            .and_then(|n| n.checked_mul(width))
            .and_then(|n| n.checked_mul(scale))
            .and_then(|n| n.checked_mul(height))
            .and_then(|n| n.checked_mul(scale))
            .unwrap_or(u64::MAX),
        encoded: encoded_bound(format, saved.0, saved.1, alpha, bit_depth),
    }
}

pub fn video_bytes(width: u64, height: u64, frames: u64, master: bool) -> u64 {
    let calculate = || -> Option<u64> {
        let pixels = width.checked_mul(height)?.checked_mul(frames.max(1))?;
        let encoded = (pixels / VIDEO_BYTES_PER_PIXEL_FRAME).checked_add(SLACK)?;
        let lossless = if master {
            (pixels as f64 * 0.9) as u64
        } else {
            0
        };
        encoded.checked_mul(2)?.checked_add(lossless)
    };
    calculate().unwrap_or(u64::MAX)
}

/// The output folder, not the hidden per-job folder the host makes inside it.
fn shown(folder: &Path) -> &Path {
    match folder.file_name().and_then(|name| name.to_str()) {
        Some(name) if name.starts_with(".localsr-job-") => folder.parent().unwrap_or(folder),
        _ => folder,
    }
}

/// The sentence for a job that needs `need` bytes in `folder`, or None when it fits.
pub fn refusal(folder: &Path, need: u64, volume: &Volume) -> Option<String> {
    let reserve = reserve_for_need(volume, need);
    if need != u64::MAX && volume.free.saturating_sub(reserve) >= need {
        return None;
    }
    Some(format!(
        "Not enough free disk space in \"{}\": about {} is needed, but only {} is free, and {} must stay free so the computer keeps working.",
        shown(folder).display(),
        format_size(need),
        format_size(volume.free),
        format_size(reserve),
    ))
}

#[cfg(test)]
thread_local! {
    /// Pretend every volume looks like this; unset, tests see a roomy disk.
    static FOLDER_VOLUME: std::cell::RefCell<Option<(PathBuf, Volume)>> = const { std::cell::RefCell::new(None) };
    static VOLUME: std::cell::Cell<Option<Volume>> = const { std::cell::Cell::new(None) };
}

#[cfg(test)]
pub fn set_test_volume(volume: Option<Volume>) {
    VOLUME.with(|cell| cell.set(volume));
}

#[cfg(test)]
pub fn set_test_folder_volume(volume: Option<(PathBuf, Volume)>) {
    FOLDER_VOLUME.with(|cell| cell.replace(volume));
}

/// The largest file FAT32 can hold: 4 GiB less one byte.
pub const FAT32_FILE_LIMIT: u64 = u32::MAX as u64;
pub const FAT32_REFUSAL: &str = "This drive is formatted as FAT32 and cannot hold a file over \
    4 GB. Format it as exFAT, or choose a model folder on another drive under Settings › Storage.";

#[cfg(test)]
std::thread_local! {
    static FAT: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

#[cfg(test)]
pub fn set_test_fat(fat: bool) {
    FAT.with(|cell| cell.set(fat));
}

/// The refusal of a file of `size` bytes in `folder` when its drive is FAT (a USB stick of a
/// portable copy, most often): the download would fail at 4 GB. A drive whose file system
/// cannot be read is not refused.
pub fn fat_refusal(folder: &Path, size: u64) -> Option<&'static str> {
    (size > FAT32_FILE_LIMIT && is_fat(existing(folder))).then_some(FAT32_REFUSAL)
}

#[cfg(test)]
fn is_fat(_: &Path) -> bool {
    FAT.with(|cell| cell.get())
}

#[cfg(all(not(test), target_os = "macos"))]
fn is_fat(path: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    let Ok(name) = std::ffi::CString::new(path.as_os_str().as_bytes()) else {
        return false;
    };
    // SAFETY: statfs fills the zeroed struct for a NUL-terminated path; the type name is a
    // NUL-terminated array inside it.
    unsafe {
        let mut info: libc::statfs = std::mem::zeroed();
        libc::statfs(name.as_ptr(), &mut info) == 0
            && std::ffi::CStr::from_ptr(info.f_fstypename.as_ptr()).to_bytes() == b"msdos"
    }
}

#[cfg(all(not(test), target_os = "linux"))]
fn is_fat(path: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    const MSDOS_SUPER_MAGIC: i64 = 0x4d44;
    let Ok(name) = std::ffi::CString::new(path.as_os_str().as_bytes()) else {
        return false;
    };
    // SAFETY: statfs fills the zeroed struct for a NUL-terminated path.
    unsafe {
        let mut info: libc::statfs = std::mem::zeroed();
        libc::statfs(name.as_ptr(), &mut info) == 0 && info.f_type as i64 == MSDOS_SUPER_MAGIC
    }
}

#[cfg(all(not(test), windows))]
fn is_fat(path: &Path) -> bool {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetVolumePathNameW(file: *const u16, volume: *mut u16, length: u32) -> i32;
        fn GetVolumeInformationW(
            root: *const u16,
            name: *mut u16,
            name_size: u32,
            serial: *mut u32,
            component: *mut u32,
            flags: *mut u32,
            file_system: *mut u16,
            file_system_size: u32,
        ) -> i32;
    }
    let wide: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut root = vec![0u16; wide.len().max(261)];
    let mut file_system = [0u16; 32];
    let null = std::ptr::null_mut();
    // SAFETY: NUL-terminated input, and output buffers with their true lengths.
    let read = unsafe {
        GetVolumePathNameW(wide.as_ptr(), root.as_mut_ptr(), root.len() as u32) != 0
            && GetVolumeInformationW(
                root.as_ptr(),
                null,
                0,
                null.cast(),
                null.cast(),
                null.cast(),
                file_system.as_mut_ptr(),
                file_system.len() as u32,
            ) != 0
    };
    let end = file_system.iter().position(|&unit| unit == 0).unwrap_or(0);
    // FAT and FAT32; exFAT holds large files.
    read && String::from_utf16_lossy(&file_system[..end]).starts_with("FAT")
}

#[cfg(all(not(test), not(any(target_os = "macos", target_os = "linux", windows))))]
fn is_fat(_: &Path) -> bool {
    false
}

/// The nearest folder at or above `folder` that exists: an output folder may be made later.
fn existing(folder: &Path) -> &Path {
    let mut path = folder;
    while !path.exists() {
        match path.parent() {
            Some(parent) => path = parent,
            None => break,
        }
    }
    path
}

fn on_system_volume(path: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let device = |path: &Path| std::fs::metadata(path).ok().map(|info| info.dev());
        let Some(here) = device(path) else {
            return false;
        };
        let home = directories::BaseDirs::new().and_then(|dirs| device(dirs.home_dir()));
        home == Some(here) || device(Path::new("/")) == Some(here)
    }
    #[cfg(not(unix))]
    {
        let drive = |path: &Path| {
            std::fs::canonicalize(path).ok().and_then(|path| {
                path.components()
                    .next()
                    .map(|part| part.as_os_str().to_string_lossy().to_lowercase())
            })
        };
        let home = directories::BaseDirs::new().and_then(|dirs| drive(dirs.home_dir()));
        home.is_some() && home == drive(path)
    }
}

#[cfg_attr(test, allow(dead_code))]
fn real_volume(folder: &Path) -> std::io::Result<Volume> {
    let path = existing(folder);
    Ok(Volume {
        free: crate::free_space::available(path)?,
        total: fs2::total_space(path)?,
        system: on_system_volume(path),
    })
}

pub fn volume_of(folder: &Path) -> std::io::Result<Volume> {
    #[cfg(test)]
    {
        let selected = FOLDER_VOLUME.with(|cell| {
            cell.borrow()
                .as_ref()
                .filter(|(path, _)| path == folder)
                .map(|(_, volume)| *volume)
        });
        Ok(selected
            .or_else(|| VOLUME.with(|cell| cell.get()))
            .unwrap_or(Volume {
                free: u64::MAX / 2,
                total: u64::MAX / 2,
                system: false,
            }))
    }
    #[cfg(not(test))]
    real_volume(folder)
}

/// The sentence refusing a job that needs `need` bytes in `folder`. A volume that cannot
/// be read does not stop the job: the engine checks again and its writes report a full disk.
pub fn check(folder: &Path, need: u64) -> Option<String> {
    refusal(folder, need, &volume_of(folder).ok()?)
}

/// Output dimensions of an edit (`edit_dimensions` in `core/image_edit.py`):
/// a masked edit composites onto the original photo's full size, while an unmasked edit
/// scales the longer side down to `max_dimension` and rounds each side down to a multiple of 32.
pub fn edit_output_dimensions(
    width: u32,
    height: u32,
    max_dimension: u32,
    masked: bool,
) -> (u32, u32) {
    if masked || width == 0 || height == 0 || max_dimension == 0 {
        return (width, height);
    }
    let ratio = (f64::from(max_dimension) / f64::from(width.max(height))).min(1.0);
    let round32 = |side: u32| -> u32 {
        let pixels = (f64::from(side) * ratio / 32.0).floor() as u32 * 32;
        pixels.max(32)
    };
    (round32(width), round32(height))
}

/// The expanded canvas of an Expand `edit_job_request` for a `width` x `height` photo; None
/// for an ordinary edit.
fn expand_canvas(data: &Value, width: u32, height: u32) -> Option<(u32, u32)> {
    serde_json::from_value::<crate::editing::ExpandInput>(data["expand"].clone())
        .ok()
        .map(|expand| expand.canvas(width, height))
}

/// Output dimensions of an `edit_job_request` for `media`. Expand returns the photo at its
/// own size with the new area around it, not a picture reduced to `max_dimension`.
pub fn edit_request_output_dimensions(edit_request: &Value, media: &MediaItem) -> (u32, u32) {
    let data = &edit_request["data"];
    if let Some(canvas) = expand_canvas(data, media.width, media.height) {
        return canvas;
    }
    let masked = data["mask_path"].is_string();
    let max_dimension = u32::try_from(data["max_dimension"].as_u64().unwrap_or(0)).unwrap_or(0);
    edit_output_dimensions(media.width, media.height, max_dimension, masked)
}

/// The folder a stored request writes into and the bytes it needs there at its peak, from
/// what the host knows: the source's size in `media` and the model's native scale. None
/// for a request that writes no large file or whose size cannot be known here.
pub fn request_need(
    request: &Value,
    media: Option<&MediaItem>,
    native_scale: u64,
) -> Option<(PathBuf, u64)> {
    let data = &request["data"];
    let media = media?;
    let (width, height) = (u64::from(media.width), u64::from(media.height));
    let output_scale = data["output_scale"].as_u64().unwrap_or(0);
    match request["type"].as_str()? {
        "job_request" => {
            let folder = Path::new(data["output_path"].as_str()?).parent()?;
            let bit_depth = match data["output_bit_depth"].as_u64() {
                Some(16) => 16,
                _ => 8,
            };
            let format = data["output_format"].as_str().unwrap_or("png");
            // A target size has no output scale: its pixels come from the box and the photo.
            let target = serde_json::from_value::<crate::target_size::TargetBox>(
                data["target_size"].clone(),
            )
            .ok()
            .and_then(|target| target.plan(media.width, media.height).ok());
            let need = match target {
                // A resize alone runs no model, so no memmap at the model's scale.
                Some(plan) => image_need_sized(
                    width,
                    height,
                    if plan.resample_only {
                        1
                    } else {
                        native_scale.max(1)
                    },
                    (u64::from(plan.width), u64::from(plan.height)),
                    format,
                    false,
                    bit_depth,
                ),
                None => image_need(
                    width,
                    height,
                    native_scale.max(1),
                    output_scale,
                    format,
                    false,
                    bit_depth,
                ),
            };
            Some((folder.to_path_buf(), need.total()))
        }
        "video_job_request" => {
            let folder = Path::new(data["output_video_path"].as_str()?).parent()?;
            let scale = if output_scale == 0 {
                native_scale.max(1)
            } else {
                output_scale
            };
            if width == 0 || height == 0 {
                return None;
            }
            let kind = data["model_kind"].as_str().unwrap_or("spandrel_image");
            let (output_width, output_height) = if kind == "spandrel_image" {
                (width.saturating_mul(scale), height.saturating_mul(scale))
            } else {
                // Temporal engines (SeedVR2, FlashVSR, Kandinsky VSR) size their output by the
                // shorter edge, rounded down to even dimensions just like the worker.
                let shortest = width.min(height);
                let target = data["target_resolution"].as_u64().unwrap_or(0);
                let target = if target == 0 { shortest } else { target };
                let grown = target as f64 / shortest as f64;
                (
                    (((width as f64 * grown) as u64) / 2 * 2).max(2),
                    (((height as f64 * grown) as u64) / 2 * 2).max(2),
                )
            };
            let frames = data["start_frame"]
                .as_u64()
                .zip(data["end_frame"].as_u64())
                .map(|(start, end)| end.saturating_sub(start).saturating_add(1))
                .unwrap_or(media.frame_count);
            let need = if data["container"] == "sequence" {
                // Uncompressed 16-bit RGB worst case, row overhead and a sidecar.
                output_width
                    .saturating_mul(output_height)
                    .saturating_mul(6)
                    .saturating_add(output_height.saturating_mul(2))
                    .saturating_add(4096)
                    .saturating_mul(frames.max(1))
            } else {
                video_bytes(output_width, output_height, frames, false)
            };
            Some((folder.to_path_buf(), need))
        }
        "edit_job_request" => {
            let folder = Path::new(data["output_path"].as_str()?).parent()?;
            let max_dimension = data["max_dimension"].as_u64()?;
            let need =
                encoded_bound("png", max_dimension, max_dimension, false, 8).saturating_mul(2);
            let need = if data["mask_path"].is_string() {
                need.max(encoded_bound("png", width, height, false, 8))
            } else {
                need
            };
            // Expand writes the whole expanded canvas.
            let need = match expand_canvas(data, media.width, media.height) {
                Some((canvas_width, canvas_height)) => need.max(encoded_bound(
                    "png",
                    u64::from(canvas_width),
                    u64::from(canvas_height),
                    false,
                    8,
                )),
                None => need,
            };
            Some((folder.to_path_buf(), need))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const SYSTEM_FLOOR: u64 = if cfg!(windows) {
        3_000_000_000
    } else {
        8_000_000_000
    };

    fn cases() -> Value {
        serde_json::from_str(include_str!(
            "../../../tests/fixtures/disk_estimate_cases.json"
        ))
        .unwrap()
    }

    fn number(value: &Value) -> u64 {
        value.as_u64().unwrap()
    }

    #[test]
    fn the_estimate_and_the_reserve_agree_with_the_engine() {
        let cases = cases();
        for case in cases["images"].as_array().unwrap() {
            let need = image_need(
                number(&case["width"]),
                number(&case["height"]),
                number(&case["scale"]),
                number(&case["output_scale"]),
                case["format"].as_str().unwrap(),
                case["alpha"].as_bool().unwrap(),
                case.get("bit_depth").and_then(Value::as_u64).unwrap_or(8) as u8,
            );
            assert_eq!(
                (need.scratch, need.encoded),
                (number(&case["scratch"]), number(&case["encoded"])),
                "{case}"
            );
        }
        for case in cases["reserves"].as_array().unwrap() {
            let volume = Volume {
                free: 0,
                total: number(&case["total"]),
                system: case["system"].as_bool().unwrap(),
            };
            assert_eq!(
                reserve_with_override(&volume, "", false),
                number(&case["reserve"]),
                "{case}"
            );
            assert_eq!(
                reserve_with_override(&volume, "", true),
                number(&case["windows_reserve"]),
                "{case}"
            );
            let expected = if cfg!(windows) {
                "windows_reserve"
            } else {
                "reserve"
            };
            assert_eq!(reserve(&volume), number(&case[expected]), "{case}");
        }
        for case in cases["scaled_reserves"].as_array().unwrap() {
            let volume = Volume {
                free: 0,
                total: number(&case["total"]),
                system: case["system"].as_bool().unwrap(),
            };
            let need = Some(number(&case["need"]));
            assert_eq!(
                reserve_with_override_for(&volume, "", false, need),
                number(&case["reserve"]),
                "{case}"
            );
            assert_eq!(
                reserve_with_override_for(&volume, "", true, need),
                number(&case["windows_reserve"]),
                "{case}"
            );
        }
        for case in cases["videos"].as_array().unwrap() {
            let bytes = video_bytes(
                number(&case["width"]),
                number(&case["height"]),
                number(&case["frames"]),
                case["master"].as_bool().unwrap(),
            );
            assert_eq!(bytes, number(&case["bytes"]), "{case}");
        }
        for case in cases["sizes"].as_array().unwrap() {
            assert_eq!(
                format_size(number(&case["bytes"])),
                case["text"].as_str().unwrap(),
                "{case}"
            );
        }
    }

    #[test]
    fn oversized_video_is_refused_without_overflow() {
        let request = json!({"type": "video_job_request", "data": {
            "output_video_path": "/out/a.mp4", "output_scale": 4,
            "model_kind": "spandrel_image"}});
        let mut clip = media(1024, 1024);
        clip.frame_count = 1_u64 << 40;
        let (folder, need) = request_need(&request, Some(&clip), 4).unwrap();
        let volume = Volume {
            free: 8_100_000_000,
            total: 10_000_000_000,
            system: true,
        };
        assert!(refusal(&folder, need, &volume).is_some());
    }

    #[test]
    fn temporal_video_uses_target_resolution_for_disk_need() {
        for kind in ["seedvr2", "flashvsr", "kandinsky_vsr"] {
            let request = json!({"type": "video_job_request", "data": {
                "output_video_path": "/out/a.mp4", "output_scale": 4,
                "model_kind": kind, "target_resolution": 1080}});
            let mut clip = media(1920, 1080);
            clip.frame_count = 300;
            let (folder, need) = request_need(&request, Some(&clip), 4).unwrap();
            let volume = Volume {
                free: 8_100_000_000,
                total: 10_000_000_000,
                system: true,
            };
            assert!(refusal(&folder, need, &volume).is_none(), "{kind}");
        }
        // 854x480 at 1080p matches the worker's even-side floor rounding (1920x1080).
        let req_854 = json!({"type": "video_job_request", "data": {
            "output_video_path": "/out/a.mp4",
            "model_kind": "flashvsr", "target_resolution": 1080}});
        let mut clip_854 = media(854, 480);
        clip_854.frame_count = 300;
        let (_, need_854) = request_need(&req_854, Some(&clip_854), 4).unwrap();
        assert_eq!(need_854, video_bytes(1920, 1080, 300, false));
    }

    #[test]
    fn disk_reserve_override_accepts_zero_and_decimal_values() {
        let volume = Volume {
            free: 0,
            total: 0,
            system: true,
        };
        for (windows, floor) in [(false, 8_000_000_000), (true, 3_000_000_000)] {
            assert_eq!(reserve_with_override(&volume, "0", windows), 0);
            assert_eq!(reserve_with_override(&volume, "12345", windows), 12345);
            assert_eq!(reserve_with_override(&volume, "١٢", windows), 12);
            assert_eq!(
                reserve_with_override(&volume, "18446744073709551616", windows),
                u64::MAX
            );
            assert_eq!(reserve_with_override(&volume, "garbage", windows), floor);
        }
    }

    #[test]
    fn a_real_folder_has_a_volume_and_a_missing_one_takes_its_parent_s() {
        let directory = tempfile::tempdir().unwrap();
        let volume = real_volume(&directory.path().join("not").join("made").join("yet")).unwrap();
        assert!(volume.total > 0 && volume.free <= volume.total);
    }

    fn media(width: u32, height: u32) -> MediaItem {
        serde_json::from_value(json!({"id": "m", "path": "/in/a.jpg", "name": "a.jpg",
            "kind": "image", "width": width, "height": height, "frame_count": 1, "fps": 0.0,
            "duration_seconds": 0.0, "preview_data_url": "", "probe_status": "ready",
            "error": "", "selected": false}))
        .unwrap()
    }

    #[test]
    fn a_phone_photo_at_4x_png_needs_the_memmap_and_the_encoded_file() {
        let request = json!({"type": "job_request", "data": {
            "output_path": "/out/a.png", "output_format": "png", "output_scale": 4}});
        let (folder, bytes) = request_need(&request, Some(&media(3024, 4032)), 4).unwrap();
        assert_eq!(folder, Path::new("/out"));
        assert_eq!(bytes, 1_173_856_576);
        // The memmap is at the model's native scale even when a smaller one is saved.
        let half = json!({"type": "job_request", "data": {
            "output_path": "/out/a.png", "output_format": "png", "output_scale": 2}});
        let (_, bytes) = request_need(&half, Some(&media(3024, 4032)), 4).unwrap();
        assert_eq!(bytes, 585_252_864 + 147_941_392);
        assert!(request_need(&json!({"type": "edit_job_request", "data": {}}), None, 4).is_none());
    }

    #[test]
    fn a_target_size_needs_the_memmap_at_the_models_scale_and_the_encoded_file_at_the_target() {
        // 3024 x 4032 at a 6000 px long edge: the model's x4 memmap, the file at 4500 x 6000.
        let enlarged = json!({"type": "job_request", "data": {
            "output_path": "/out/a.png", "output_format": "png",
            "target_size": {"max_width": 6000, "max_height": 6000}}});
        let (_, bytes) = request_need(&enlarged, Some(&media(3024, 4032)), 4).unwrap();
        let expected = image_need_sized(3024, 4032, 4, (4500, 6000), "png", false, 8).total();
        assert_eq!(bytes, expected);
        // A photo that is only resized has no model memmap beyond its own pixels.
        let reduced = json!({"type": "job_request", "data": {
            "output_path": "/out/a.png", "output_format": "png",
            "target_size": {"max_width": 1000, "max_height": 1000}}});
        let (_, bytes) = request_need(&reduced, Some(&media(3024, 4032)), 4).unwrap();
        assert_eq!(
            bytes,
            image_need_sized(3024, 4032, 1, (750, 1000), "png", false, 8).total()
        );
        assert!(bytes < expected / 10);
        // The scale-based estimate is unchanged for a job without a target.
        let plain = json!({"type": "job_request", "data": {
            "output_path": "/out/a.png", "output_format": "png", "output_scale": 4}});
        assert_eq!(
            request_need(&plain, Some(&media(3024, 4032)), 4).unwrap().1,
            1_173_856_576
        );
    }

    #[test]
    fn a_job_fits_when_its_need_stays_inside_free_space_minus_the_reserve() {
        let need = 1_173_856_576;
        let system = |free| Volume {
            free,
            total: 500_000_000_000,
            system: true,
        };
        assert!(refusal(Path::new("/out"), need, &system(need + SYSTEM_FLOOR)).is_none());
        assert!(refusal(Path::new("/out"), need, &system(need + SYSTEM_FLOOR - 1)).is_some());
        let other = Volume {
            free: need + 1_000_000_000,
            total: 4_000_000_000_000,
            system: false,
        };
        assert!(refusal(Path::new("/out"), need, &other).is_none());
    }

    #[test]
    fn a_small_data_volume_takes_a_job_that_fits_it() {
        // A2-12: a 32 MiB stick with 34 MB free took no job at all behind a 1 GB reserve.
        let stick = Volume {
            free: 34_000_000,
            total: 33_554_432,
            system: false,
        };
        assert!(refusal(Path::new("/stick"), 2_000_000, &stick).is_none());
        let refused = refusal(Path::new("/stick"), 152_000_000, &stick).unwrap();
        assert!(refused.contains("38 MB must stay free"), "{refused}");
        // The system volume keeps its full reserve.
        assert!(refusal(
            Path::new("/home"),
            2_000_000,
            &Volume {
                system: true,
                ..stick
            }
        )
        .is_some());
    }

    #[test]
    fn the_refusal_is_one_sentence_naming_the_folder_the_need_and_what_is_free() {
        let volume = Volume {
            free: if cfg!(windows) {
                2_700_000_000
            } else {
                4_700_000_000
            },
            total: 500_000_000_000,
            system: true,
        };
        let folder =
            Path::new("/Users/a/Pictures/.localsr-job-0b8b2b39-6c1f-4d54-8f0e-5a5f2e2b8c11");
        assert_eq!(
            refusal(folder, 1_173_856_576, &volume).unwrap(),
            format!("Not enough free disk space in \"/Users/a/Pictures\": about 1.2 GB is needed, but only {:.1} GB is free, and {:.1} GB must stay free so the computer keeps working.", volume.free as f64 / 1e9, SYSTEM_FLOOR as f64 / 1e9)
        );
    }

    #[test]
    fn a_laptop_system_volume_fits_a_small_windows_photo_but_not_a_large_video() {
        let volume = Volume {
            free: 7_900_000_000,
            total: 256_000_000_000,
            system: true,
        };
        let folder = Path::new("/out");
        let photo = image_need(400, 400, 4, 4, "png", false, 8).total();
        assert_eq!(refusal(folder, photo, &volume).is_none(), cfg!(windows));
        let video = video_bytes(3840, 2160, 7200, false);
        assert!(video < volume.free);
        assert!(refusal(folder, video, &volume).is_some());
    }

    #[test]
    fn edit_output_dimensions_match_the_engines_max_dimension_rule() {
        assert_eq!(edit_output_dimensions(6000, 4000, 512, false), (512, 320));
        assert_eq!(edit_output_dimensions(6000, 4000, 1024, false), (1024, 672));
        assert_eq!(edit_output_dimensions(400, 300, 512, false), (384, 288));
        assert_eq!(edit_output_dimensions(6000, 100, 512, false), (512, 32));
        // Masked edits composite back onto the original photo's pixels.
        assert_eq!(edit_output_dimensions(6000, 4000, 512, true), (6000, 4000));
        // Missing dimensions stay unchanged.
        assert_eq!(edit_output_dimensions(0, 0, 512, false), (0, 0));
        assert_eq!(edit_output_dimensions(6000, 4000, 0, false), (6000, 4000));
    }

    fn expand_request(expand: Value) -> Value {
        json!({"type": "edit_job_request", "data": {
            "output_path": "/out/a_expanded.png", "max_dimension": 1024, "expand": expand}})
    }

    #[test]
    fn an_expand_edit_is_sized_at_its_expanded_canvas() {
        // A 4000 x 3000 photo expanded to 8000 x 6000: the chained upscale gets that size, not
        // the ~1 MP picture an ordinary edit is reduced to.
        let sides = json!({"left": 2000, "top": 1500, "right": 2000, "bottom": 1500});
        let request = expand_request(sides);
        let photo = media(4000, 3000);
        assert_eq!(
            edit_request_output_dimensions(&request, &photo),
            (8000, 6000)
        );
        let plain = json!({"type": "edit_job_request", "data": {
            "output_path": "/out/a_edited.png", "max_dimension": 1024}});
        assert_eq!(edit_request_output_dimensions(&plain, &photo), (1024, 768));
        let one_side = expand_request(json!({"left": 0, "top": 0, "right": 1000, "bottom": 0}));
        assert_eq!(
            edit_request_output_dimensions(&one_side, &photo),
            (5000, 3000)
        );
    }

    #[test]
    fn an_expand_edit_needs_room_for_its_expanded_canvas() {
        let sides = json!({"left": 2000, "top": 1500, "right": 2000, "bottom": 1500});
        let (folder, bytes) =
            request_need(&expand_request(sides), Some(&media(4000, 3000)), 4).unwrap();
        assert_eq!(folder, Path::new("/out"));
        assert_eq!(bytes, encoded_bound("png", 8000, 6000, false, 8));
        assert!(bytes > 2 * encoded_bound("png", 1024, 1024, false, 8));
        let plain = json!({"type": "edit_job_request", "data": {
            "output_path": "/out/a_edited.png", "max_dimension": 1024}});
        assert_eq!(
            request_need(&plain, Some(&media(4000, 3000)), 4).unwrap().1,
            2 * encoded_bound("png", 1024, 1024, false, 8)
        );
        // The chained upscale is checked at the canvas too: 8000 x 6000 at x2.
        let child = json!({"type": "job_request", "data": {
            "output_path": "/out/a_expanded_upscaled.png", "output_format": "png",
            "output_scale": 2}});
        let mut edited = media(4000, 3000);
        let (width, height) = edit_request_output_dimensions(
            &expand_request(json!({"left": 2000, "top": 1500, "right": 2000, "bottom": 1500})),
            &edited,
        );
        (edited.width, edited.height) = (width, height);
        assert_eq!(
            request_need(&child, Some(&edited), 2).unwrap().1,
            image_need(8000, 6000, 2, 2, "png", false, 8).total()
        );
    }
}
