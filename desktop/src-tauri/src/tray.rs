use std::any::{Any, TypeId};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

use tauri::{
    image::Image,
    menu::{Menu, MenuBuilder, MenuItemBuilder},
    tray::TrayIconBuilder,
    AppHandle, Manager, Runtime,
};

use crate::native_strings::NativeStrings;
use crate::state::lock;

pub const TRAY_ID: &str = "localsr-tray";

/// The icon style the tray was last drawn with.
static ICON_MONOCHROME: AtomicBool = AtomicBool::new(true);

const MENU_STATUS_ID: &str = "tray.status";
const MENU_WAITING_ID: &str = "tray.waiting";
const MENU_PAUSE_ID: &str = "tray.pause";
const MENU_RESUME_ID: &str = "tray.resume";
const MENU_REVEAL_LAST_ID: &str = "tray.reveal-last";
const MENU_SHOW_ID: &str = "tray.show";
const MENU_QUIT_ID: &str = "tray.quit";

/// What decides which items the menu has. While it stays the same, the menu's lines
/// are changed in place: replacing the menu would close it while someone reads it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct MenuShape {
    paused: bool,
    reveal: bool,
    locale_generation: u64,
}

/// The menu the tray shows now, with its shape.
static SHOWN_MENU: Mutex<Option<(MenuShape, Box<dyn Any + Send + Sync>)>> = Mutex::new(None);

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TraySnapshot {
    pub visible: bool,
    pub monochrome: bool,
    pub active_job_id: String,
    pub active_action: String,
    pub active_media_name: String,
    pub progress_percent: u32,
    pub waiting_count: usize,
    pub paused: bool,
    pub worker_status: String,
    pub last_output_path: String,
    pub title: Option<String>,
    pub locale_generation: u64,
}

pub fn format_tray_title(active_job_id: &str, progress: f64) -> Option<String> {
    if active_job_id.is_empty() {
        return None;
    }
    Some(format!("{}%", clamp_progress_percent(progress)))
}

fn clamp_progress_percent(progress: f64) -> u32 {
    if !progress.is_finite() {
        return 0;
    }
    progress.round().clamp(0.0, 100.0) as u32
}

#[cfg(test)]
pub fn derive_action_label(status_title: &str, request_json: Option<&str>) -> String {
    derive_action_label_with(status_title, request_json, &NativeStrings::default())
}

/// Translate the host's finite job-phase vocabulary for native chrome.
pub(crate) fn localized_action_label<'a>(raw: &'a str, strings: &'a NativeStrings) -> &'a str {
    let key = match raw {
        "Noise" => "benchmark.role.noise",
        "Blur" => "benchmark.role.blur",
        "Colour" => "benchmark.role.colour",
        "Compression" => "modelCatalog.step.compression",
        "Reflections" => "modelCatalog.step.dereflect",
        "Dust & scratches" => "modelCatalog.step.repair",
        "Background" => "modelCatalog.step.background",
        "Low light" => "modelCatalog.step.lowlight",
        "Film grain" => "modelCatalog.step.grain",
        "Text" => "modelCatalog.step.text",
        "Audio noise" => "modelCatalog.step.audioNoise",
        "De-flicker" => "modelCatalog.step.deflicker",
        "Editing" => "native.tray.action.editing",
        "Checking model files" => "workerStage.verifyingModel",
        "Converting the source with your FFmpeg" => "workerStage.externalDecode",
        "Encoding with your FFmpeg" => "workerStage.externalEncode",
        "Loading audio model" => "workerStage.loadingAudioDenoise",
        "Audio cleanup" => "workerStage.audioDenoise",
        "Loading video model" => "workerStage.loadingModel",
        "De-flickering" => "workerStage.deflickering",
        "Reading video frames" => "workerStage.readingFrames",
        "Preparing clip" => "workerStage.preparingClip",
        "Encoding clip" => "workerStage.encoding",
        "Enhancing clip" => "workerStage.enhancing",
        "Decoding enhanced clip" => "workerStage.decoding",
        "Finishing clip" => "workerStage.finishing",
        "Saving video" => "workerStage.saving",
        "Processing video" => "workerStage.processingVideo",
        "Adding colour" => "backend.stage.colourPreparing",
        "Saving the finished part" => "backend.stage.partialFinalizing",
        "Loading frame interpolation" => "backend.stage.loadingInterpolation",
        "Removing JPEG artifacts" => "backend.stage.deblock",
        "Restoring" => "backend.stage.restore",
        "Upscaling" => "backend.stage.upscale",
        "Preparing edit" => "backend.stage.edit",
        "Restoring faces" => "backend.stage.face",
        "Deinterlacing" => "backend.stage.deinterlace",
        "Stabilising" => "backend.stage.stabilise",
        "Cleaning RAW noise" => "backend.stage.rawDenoise",
        "Removing objects" => "backend.stage.remove",
        "Repairing marks" => "backend.stage.repair",
        "Removing reflections" => "backend.stage.dereflect",
        "Brightening" => "backend.stage.lowlight",
        "Removing background" => "backend.stage.background",
        "Removing halos" => "backend.stage.dehalo",
        "Sharpening" => "backend.stage.sharpen",
        "Denoising over time" => "backend.stage.temporalDenoise",
        "Restoring text" => "backend.stage.text",
        "Adding grain" => "backend.stage.grain",
        "Converting to HDR" => "backend.stage.hdr",
        "Filling large marks" => "backend.stage.fill",
        "Faces" => "backend.stage.faces",
        "Enhancing video" => "statusBar.status.enhancingVideo",
        "Benchmark running" => "statusBar.status.benchmarkRunning",
        "Benchmark preparing" => "benchmark.running.preparing",
        "Fix" => "recipes.plan.fix",
        "Edit" => "statusBar.action.edit",
        _ => return raw,
    };
    strings.get(key, raw)
}

pub fn derive_action_label_with(
    status_title: &str,
    request_json: Option<&str>,
    strings: &NativeStrings,
) -> String {
    let trimmed = status_title.trim();
    if trimmed.starts_with("Cancelling") {
        return strings
            .get("native.tray.action.cancelling", "Cancelling")
            .to_owned();
    }
    if let Some((prefix, rest)) = trimmed.split_once(" · ") {
        if rest.starts_with("stage ") && !prefix.is_empty() {
            return localized_action_label(prefix, strings).to_owned();
        }
        if let Some((step, total)) = prefix
            .strip_prefix("Step ")
            .and_then(|text| text.split_once(" of "))
        {
            return strings.format(
                "worker.detail.stepTitle",
                "Step {{step}} of {{total}} · {{name}}",
                &[
                    ("step", step),
                    ("total", total),
                    ("name", localized_action_label(rest, strings)),
                ],
            );
        }
    }
    if matches!(
        trimmed,
        "" | "Queued" | "Processing" | "Enhancing" | "Ready"
    ) {
        if let Some(json) = request_json {
            if let Ok(value) = serde_json::from_str::<serde_json::Value>(json) {
                match value["type"].as_str().unwrap_or_default() {
                    "edit_job_request" => {
                        return strings
                            .get("native.tray.action.editing", "Editing")
                            .to_owned();
                    }
                    "video_job_request" => {
                        let task = value["data"]["task"]
                            .as_str()
                            .or_else(|| value["data"]["video_task"].as_str())
                            .unwrap_or_default();
                        return if task == "denoise" {
                            strings
                                .get("native.tray.action.restoring", "Restoring")
                                .to_owned()
                        } else {
                            strings
                                .get("native.tray.action.enhancing", "Enhancing")
                                .to_owned()
                        };
                    }
                    "job_request" => {
                        let stages = value["data"]["stages"].as_array();
                        let has_upscale = stages.is_some_and(|list| {
                            list.iter().any(|stage| stage["kind"] == "upscale")
                        });
                        if has_upscale {
                            return strings
                                .get("native.tray.action.upscaling", "Upscaling")
                                .to_owned();
                        }
                        if stages.is_some_and(|list| !list.is_empty())
                            || value["data"]["output_scale"].as_u64() == Some(1)
                        {
                            return strings
                                .get("native.tray.action.restoring", "Restoring")
                                .to_owned();
                        }
                        return strings
                            .get("native.tray.action.upscaling", "Upscaling")
                            .to_owned();
                    }
                    _ => {}
                }
            }
        }
        return if trimmed == "Enhancing" {
            strings
                .get("native.tray.action.enhancing", "Enhancing")
                .to_owned()
        } else {
            strings
                .get("native.tray.action.processing", "Processing")
                .to_owned()
        };
    }
    localized_action_label(trimmed, strings).to_owned()
}

#[cfg(test)]
pub fn format_current_job_line(snapshot: &TraySnapshot) -> String {
    format_current_job_line_with(snapshot, &NativeStrings::default())
}

pub fn format_current_job_line_with(snapshot: &TraySnapshot, strings: &NativeStrings) -> String {
    if !snapshot.active_job_id.is_empty() {
        if !snapshot.active_media_name.is_empty() {
            return format!(
                "{} {} · {}%",
                snapshot.active_action, snapshot.active_media_name, snapshot.progress_percent
            );
        }
        return format!(
            "{} · {}%",
            snapshot.active_action, snapshot.progress_percent
        );
    }
    if snapshot.paused {
        return strings
            .get("native.tray.queuePaused", "Queue paused")
            .to_owned();
    }
    if snapshot.waiting_count > 0 {
        return if snapshot.worker_status == "ready" {
            strings
                .get("native.tray.startingNextJob", "Starting next job…")
                .to_owned()
        } else {
            strings
                .get("native.tray.waitingForEngine", "Waiting for engine…")
                .to_owned()
        };
    }
    match snapshot.worker_status.as_str() {
        "starting" | "negotiating" | "restarting" => strings
            .get("native.tray.startingEngine", "Starting engine…")
            .to_owned(),
        "failed" | "unavailable" => strings
            .get("native.tray.engineUnavailable", "Engine unavailable")
            .to_owned(),
        _ => strings.get("native.tray.idle", "Idle").to_owned(),
    }
}

#[cfg(test)]
pub fn format_waiting_line(waiting_count: usize) -> String {
    format_waiting_line_with(waiting_count, &NativeStrings::default())
}

pub fn format_waiting_line_with(waiting_count: usize, strings: &NativeStrings) -> String {
    match waiting_count {
        0 => strings
            .get("native.tray.waitingZero", "No files waiting")
            .to_owned(),
        1 => strings.format(
            "native.tray.waiting_one",
            "{{count}} file waiting",
            &[("count", "1")],
        ),
        count => {
            let count_text = count.to_string();
            let candidate = match (count % 10, count % 100) {
                (1, rem100) if rem100 != 11 => "native.tray.waiting_21",
                (2..=4, rem100) if !(12..=14).contains(&rem100) => "native.tray.waiting_few",
                _ => "native.tray.waiting_many",
            };
            let key = if strings.contains(candidate) {
                candidate
            } else {
                "native.tray.waiting_other"
            };
            strings.format(key, "{{count}} files waiting", &[("count", &count_text)])
        }
    }
}

/// Pausing needs something to pause; resuming is always possible.
pub fn pause_resume_enabled(snapshot: &TraySnapshot) -> bool {
    snapshot.paused || !snapshot.active_job_id.is_empty() || snapshot.waiting_count > 0
}

fn menu_shape(snapshot: &TraySnapshot) -> MenuShape {
    MenuShape {
        paused: snapshot.paused,
        reveal: !snapshot.last_output_path.is_empty(),
        locale_generation: snapshot.locale_generation,
    }
}

/// Changes the lines of the shown menu; false when an item is missing.
fn update_menu_in_place<R: Runtime>(
    menu: &Menu<R>,
    snapshot: &TraySnapshot,
    strings: &NativeStrings,
) -> bool {
    let item = |id: &str| menu.get(id).and_then(|kind| kind.as_menuitem().cloned());
    let (pause_id, _) = pause_resume_item_with(snapshot.paused, strings);
    let (Some(current), Some(waiting), Some(pause)) =
        (item(MENU_STATUS_ID), item(MENU_WAITING_ID), item(pause_id))
    else {
        return false;
    };
    current
        .set_text(format_current_job_line_with(snapshot, strings))
        .is_ok()
        && waiting
            .set_text(format_waiting_line_with(snapshot.waiting_count, strings))
            .is_ok()
        && pause.set_enabled(pause_resume_enabled(snapshot)).is_ok()
}

#[cfg(test)]
pub fn pause_resume_item(paused: bool) -> (&'static str, String) {
    pause_resume_item_with(paused, &NativeStrings::default())
}

pub fn pause_resume_item_with(paused: bool, strings: &NativeStrings) -> (&'static str, String) {
    if paused {
        (
            MENU_RESUME_ID,
            strings
                .get("native.tray.resumeQueue", "Resume Queue")
                .to_owned(),
        )
    } else {
        (
            MENU_PAUSE_ID,
            strings
                .get("native.tray.pauseQueue", "Pause Queue")
                .to_owned(),
        )
    }
}

/// Build a monochrome 36×36 template icon from the bundled RGBA app icon by
/// extracting the foreground crop marks and centre pixel against the card.
#[cfg(any(target_os = "macos", test))]
pub(crate) fn template_icon_from_rgba(
    rgba: &[u8],
    width: u32,
    height: u32,
) -> Option<Image<'static>> {
    if width == 0 || height == 0 || rgba.len() != (width as usize) * (height as usize) * 4 {
        return None;
    }
    // Determine whether the card background is dark (obsidian) or light (white/cream)
    // from the majority of opaque pixels, since the card dominates the foreground mark.
    let mut dark_opaque = 0u64;
    let mut light_opaque = 0u64;
    for px in rgba.chunks_exact(4) {
        if px[3] >= 240 {
            let luma = (u16::from(px[0]) + u16::from(px[1]) + u16::from(px[2])) / 3;
            if luma < 128 {
                dark_opaque += 1;
            } else {
                light_opaque += 1;
            }
        }
    }
    let dark_card = dark_opaque > light_opaque;

    let is_mark = |x: u32, y: u32| -> f32 {
        let index = ((y * width + x) * 4) as usize;
        let r = rgba[index];
        let g = rgba[index + 1];
        let b = rgba[index + 2];
        let a = rgba[index + 3];
        if a < 128 {
            return 0.0;
        }
        if dark_card {
            // Light foreground mark (~244) on dark obsidian card (~16); threshold
            // well above the subtle outer squircle rim (~55) so only the mark remains.
            let max_channel = r.max(g).max(b);
            if max_channel <= 110 {
                0.0
            } else {
                let coverage = ((f32::from(max_channel) - 110.0) / 80.0).clamp(0.0, 1.0);
                coverage * (f32::from(a) / 255.0)
            }
        } else {
            let min_channel = r.min(g).min(b);
            if min_channel >= 195 {
                0.0
            } else {
                let coverage = ((195.0 - f32::from(min_channel)) / 60.0).clamp(0.0, 1.0);
                coverage * (f32::from(a) / 255.0)
            }
        }
    };

    let mut min_x = width;
    let mut min_y = height;
    let mut max_x = 0u32;
    let mut max_y = 0u32;
    for y in 0..height {
        for x in 0..width {
            if is_mark(x, y) > 0.25 {
                min_x = min_x.min(x);
                min_y = min_y.min(y);
                max_x = max_x.max(x);
                max_y = max_y.max(y);
            }
        }
    }
    if min_x > max_x || min_y > max_y {
        return None;
    }

    let box_w = (max_x - min_x + 1) as f32;
    let box_h = (max_y - min_y + 1) as f32;
    let span = box_w.max(box_h);
    let pad = span * 0.14;
    let src_left = (min_x as f32) - (span - box_w) * 0.5 - pad;
    let src_top = (min_y as f32) - (span - box_h) * 0.5 - pad;
    let src_size = span + pad * 2.0;

    const OUT_SIZE: u32 = 36;
    let mut out = vec![0u8; (OUT_SIZE * OUT_SIZE * 4) as usize];
    let step = src_size / OUT_SIZE as f32;
    let samples = (step.ceil() as u32).clamp(1, 8);

    for oy in 0..OUT_SIZE {
        for ox in 0..OUT_SIZE {
            let mut sum = 0.0f32;
            let mut count = 0u32;
            for sy in 0..samples {
                for sx in 0..samples {
                    let fx = src_left + (ox as f32 + (sx as f32 + 0.5) / samples as f32) * step;
                    let fy = src_top + (oy as f32 + (sy as f32 + 0.5) / samples as f32) * step;
                    if fx >= 0.0 && fy >= 0.0 && fx < width as f32 && fy < height as f32 {
                        sum += is_mark(fx as u32, fy as u32);
                    }
                    count += 1;
                }
            }
            let alpha = ((sum / count as f32) * 255.0).round().clamp(0.0, 255.0) as u8;
            let idx = ((oy * OUT_SIZE + ox) * 4) as usize;
            out[idx] = 0;
            out[idx + 1] = 0;
            out[idx + 2] = 0;
            out[idx + 3] = alpha;
        }
    }

    Some(Image::new_owned(out, OUT_SIZE, OUT_SIZE))
}

#[cfg(target_os = "macos")]
fn tray_icon_image<R: Runtime>(app: &AppHandle<R>, monochrome: bool) -> Option<Image<'static>> {
    let icon = app.default_window_icon()?;
    if !monochrome {
        return Some(Image::new_owned(
            icon.rgba().to_vec(),
            icon.width(),
            icon.height(),
        ));
    }
    template_icon_from_rgba(icon.rgba(), icon.width(), icon.height()).or_else(|| {
        Some(Image::new_owned(
            icon.rgba().to_vec(),
            icon.width(),
            icon.height(),
        ))
    })
}

#[cfg(not(target_os = "macos"))]
fn tray_icon_image<R: Runtime>(app: &AppHandle<R>, _monochrome: bool) -> Option<Image<'static>> {
    app.default_window_icon()
        .map(|icon| Image::new_owned(icon.rgba().to_vec(), icon.width(), icon.height()))
}

fn build_tray_menu<R: Runtime>(
    app: &AppHandle<R>,
    snapshot: &TraySnapshot,
    strings: &NativeStrings,
) -> tauri::Result<Menu<R>> {
    // The status lines read as text, not greyed out: macOS draws a disabled item grey.
    // Choosing one shows LocalSR, where that work is.
    let current = MenuItemBuilder::with_id(
        MENU_STATUS_ID,
        format_current_job_line_with(snapshot, strings),
    )
    .build(app)?;
    let waiting = MenuItemBuilder::with_id(
        MENU_WAITING_ID,
        format_waiting_line_with(snapshot.waiting_count, strings),
    )
    .build(app)?;
    let (pause_id, pause_label) = pause_resume_item_with(snapshot.paused, strings);
    let pause_resume = MenuItemBuilder::with_id(pause_id, pause_label)
        .enabled(pause_resume_enabled(snapshot))
        .build(app)?;
    let show = MenuItemBuilder::with_id(
        MENU_SHOW_ID,
        strings.get("native.tray.showApp", "Show LocalSR"),
    )
    .build(app)?;
    let quit = MenuItemBuilder::with_id(MENU_QUIT_ID, strings.get("native.tray.quit", "Quit"))
        .build(app)?;

    let mut builder = MenuBuilder::new(app)
        .item(&current)
        .item(&waiting)
        .separator()
        .item(&pause_resume);
    if !snapshot.last_output_path.is_empty() {
        let reveal_label = if cfg!(target_os = "macos") {
            strings.get("native.tray.revealLastMac", "Show Last Result in Finder")
        } else {
            strings.get("native.tray.revealLast", "Show Last Result")
        };
        let reveal = MenuItemBuilder::with_id(MENU_REVEAL_LAST_ID, reveal_label).build(app)?;
        builder = builder.item(&reveal);
    }
    builder.separator().item(&show).item(&quit).build()
}

fn snapshot_from_state(
    state: &crate::state::AppState,
    strings: &NativeStrings,
) -> Option<TraySnapshot> {
    let (visible, monochrome) = {
        let settings = lock(&state.settings).ok()?;
        (
            settings.show_in_menu_bar && settings.privacy_choice_made,
            settings.menu_bar_icon_monochrome,
        )
    };
    let locale_generation = strings.generation();
    if !visible {
        return Some(TraySnapshot {
            visible: false,
            monochrome,
            active_job_id: String::new(),
            active_action: String::new(),
            active_media_name: String::new(),
            progress_percent: 0,
            waiting_count: 0,
            paused: false,
            worker_status: String::new(),
            last_output_path: String::new(),
            title: None,
            locale_generation,
        });
    }
    let (active_job_id, status_title, progress, paused, worker_status, last_output_path) = {
        let runtime = lock(&state.runtime).ok()?;
        (
            runtime.active_job_id.clone(),
            runtime.status_title.clone(),
            runtime.progress,
            runtime.queue_paused,
            runtime.worker.clone(),
            runtime.last_output_path.clone(),
        )
    };
    let (waiting_count, active_info) = {
        let database = lock(&state.database).ok()?;
        let waiting = database.queued_job_count().unwrap_or(0);
        let active_info = if active_job_id.is_empty() {
            None
        } else {
            database.active_job_tray_info(&active_job_id).ok().flatten()
        };
        (waiting, active_info)
    };
    let (active_media_name, request_json) = match active_info {
        Some((name, json)) => (name, Some(json)),
        None => (String::new(), None),
    };
    let active_action = if active_job_id.is_empty() {
        String::new()
    } else {
        derive_action_label_with(&status_title, request_json.as_deref(), strings)
    };
    let title = if cfg!(target_os = "macos") {
        format_tray_title(&active_job_id, progress)
    } else {
        None
    };

    Some(TraySnapshot {
        visible: true,
        monochrome,
        active_job_id,
        active_action,
        active_media_name,
        progress_percent: clamp_progress_percent(progress),
        waiting_count,
        paused,
        worker_status,
        last_output_path,
        title,
        locale_generation,
    })
}

fn apply_snapshot<R: Runtime>(
    app: &AppHandle<R>,
    snapshot: &TraySnapshot,
    strings: &NativeStrings,
) {
    let Ok(mut shown) = SHOWN_MENU.lock() else {
        return;
    };
    if !snapshot.visible {
        *shown = None;
        let _ = app.remove_tray_by_id(TRAY_ID);
        return;
    }
    let shape = menu_shape(snapshot);
    if let Some(tray) = app.tray_by_id(TRAY_ID) {
        // The icon style changes rarely: only swap the image when it did.
        if ICON_MONOCHROME.swap(snapshot.monochrome, Ordering::SeqCst) != snapshot.monochrome {
            // The monochrome icon is a macOS template image, so it follows the menu bar's
            // colour; on Linux and Windows `set_icon_templated` is the same as `set_icon`.
            if let Some(icon) = tray_icon_image(app, snapshot.monochrome) {
                let _ = if snapshot.monochrome {
                    tray.set_icon_templated(Some(icon))
                } else {
                    tray.set_icon(Some(icon))
                };
            }
        }
        let kept = shown.as_ref().is_some_and(|(cached, menu)| {
            *cached == shape
                && menu
                    .downcast_ref::<Menu<R>>()
                    .is_some_and(|menu| update_menu_in_place(menu, snapshot, strings))
        });
        if !kept {
            let Ok(menu) = build_tray_menu(app, snapshot, strings) else {
                return;
            };
            let _ = tray.set_menu(Some(menu.clone()));
            *shown = Some((shape, Box::new(menu)));
        }
        #[cfg(target_os = "macos")]
        let _ = tray.set_title(snapshot.title.as_deref());
        return;
    }
    let Ok(menu) = build_tray_menu(app, snapshot, strings) else {
        return;
    };
    *shown = Some((shape, Box::new(menu.clone())));
    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .tooltip("LocalSR")
        .menu(&menu)
        .show_menu_on_left_click(true);
    ICON_MONOCHROME.store(snapshot.monochrome, Ordering::SeqCst);
    if let Some(icon) = tray_icon_image(app, snapshot.monochrome) {
        builder = if snapshot.monochrome {
            builder.icon_templated(icon)
        } else {
            builder.icon(icon)
        };
    }
    #[cfg(target_os = "macos")]
    if let Some(title) = snapshot.title.as_deref() {
        builder = builder.title(title);
    }
    let _ = builder.build(app);
}

pub fn install<R: Runtime>(app: &AppHandle<R>) {
    sync(app);
}

pub fn sync<R: Runtime>(app: &AppHandle<R>) {
    if TypeId::of::<R>() != TypeId::of::<tauri::Wry>() {
        return;
    }
    let Some(state) = app.try_state::<std::sync::Arc<crate::state::AppState>>() else {
        return;
    };
    let strings = state.native_strings_snapshot();
    let Some(snapshot) = snapshot_from_state(&state, &strings) else {
        return;
    };
    {
        let Ok(mut cached) = state.tray_state.lock() else {
            return;
        };
        if cached.as_ref() == Some(&snapshot) {
            return;
        }
        *cached = Some(snapshot.clone());
    }
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        crate::native_menu::set_start_label(&handle, !snapshot.active_job_id.is_empty());
        apply_snapshot(&handle, &snapshot, &strings);
    });
}

pub fn handle_menu_event(app: &AppHandle, id: &str) -> bool {
    match id {
        MENU_PAUSE_ID => {
            let app = app.clone();
            tauri::async_runtime::spawn_blocking(move || {
                if let Some(state) = app.try_state::<std::sync::Arc<crate::state::AppState>>() {
                    crate::worker::pause_queue(&state, &app);
                }
            });
            true
        }
        MENU_RESUME_ID => {
            let app = app.clone();
            tauri::async_runtime::spawn_blocking(move || {
                if let Some(state) = app.try_state::<std::sync::Arc<crate::state::AppState>>() {
                    if let Err(error) = crate::worker::resume_queue(&state, &app) {
                        eprintln!("LocalSR: could not resume queue from tray: {error}");
                    }
                }
            });
            true
        }
        MENU_REVEAL_LAST_ID => {
            let app = app.clone();
            tauri::async_runtime::spawn_blocking(move || {
                if let Some(state) = app.try_state::<std::sync::Arc<crate::state::AppState>>() {
                    let path = lock(&state.runtime)
                        .map(|runtime| runtime.last_output_path.clone())
                        .unwrap_or_default();
                    if !path.is_empty() {
                        if let Err(error) = crate::commands::reveal_result_path(&state, &path) {
                            eprintln!("LocalSR: could not reveal result from tray: {error}");
                        }
                    }
                }
            });
            true
        }
        MENU_SHOW_ID | MENU_STATUS_ID | MENU_WAITING_ID => {
            crate::focus_main_window(app);
            true
        }
        MENU_QUIT_ID => {
            app.exit(0);
            true
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tray_visibility_waits_for_setup_and_respects_choice() {
        let dir = tempfile::tempdir().unwrap();
        let paths = crate::paths::AppPaths::under(dir.path());
        std::fs::create_dir_all(&paths.next_root).unwrap();
        std::fs::create_dir_all(&paths.model_root).unwrap();
        let state = crate::state::AppState::from_paths(paths).unwrap();
        let strings = NativeStrings::default();
        assert!(!snapshot_from_state(&state, &strings).unwrap().visible);
        lock(&state.settings).unwrap().privacy_choice_made = true;
        assert!(snapshot_from_state(&state, &strings).unwrap().visible);
        lock(&state.settings).unwrap().show_in_menu_bar = false;
        assert!(!snapshot_from_state(&state, &strings).unwrap().visible);
    }

    fn sample_snapshot() -> TraySnapshot {
        TraySnapshot {
            visible: true,
            monochrome: true,
            active_job_id: String::new(),
            active_action: String::new(),
            active_media_name: String::new(),
            progress_percent: 0,
            waiting_count: 0,
            paused: false,
            worker_status: "ready".into(),
            last_output_path: String::new(),
            title: None,
            locale_generation: 0,
        }
    }

    #[test]
    fn tray_title_shows_integer_percentage_while_running_and_clears_when_idle() {
        assert_eq!(format_tray_title("", 42.0), None);
        assert_eq!(format_tray_title("job-1", 42.4), Some("42%".into()));
        assert_eq!(format_tray_title("job-1", 42.6), Some("43%".into()));
        assert_eq!(format_tray_title("job-1", 150.0), Some("100%".into()));
        assert_eq!(format_tray_title("job-1", -3.0), Some("0%".into()));
        assert_eq!(format_tray_title("job-1", f64::NAN), Some("0%".into()));
    }

    #[test]
    fn current_job_and_waiting_lines_format_running_paused_and_idle_states() {
        let mut snap = sample_snapshot();
        assert_eq!(format_current_job_line(&snap), "Idle");
        assert_eq!(format_waiting_line(0), "No files waiting");

        snap.active_job_id = "job-1".into();
        snap.active_action = "Upscaling".into();
        snap.active_media_name = "IMG_1234.jpg".into();
        snap.progress_percent = 42;
        snap.waiting_count = 1;
        assert_eq!(
            format_current_job_line(&snap),
            "Upscaling IMG_1234.jpg · 42%"
        );
        assert_eq!(format_waiting_line(1), "1 file waiting");

        snap.waiting_count = 3;
        assert_eq!(format_waiting_line(3), "3 files waiting");

        snap.active_job_id.clear();
        snap.paused = true;
        assert_eq!(format_current_job_line(&snap), "Queue paused");
        assert_eq!(
            pause_resume_item(false),
            (MENU_PAUSE_ID, "Pause Queue".to_owned())
        );
        let mut idle = sample_snapshot();
        idle.active_job_id.clear();
        idle.waiting_count = 0;
        idle.paused = false;
        assert!(!pause_resume_enabled(&idle), "nothing to pause when idle");
        idle.waiting_count = 2;
        assert!(pause_resume_enabled(&idle));
        idle.waiting_count = 0;
        idle.paused = true;
        assert!(
            pause_resume_enabled(&idle),
            "a paused queue can always resume"
        );
        assert_eq!(
            pause_resume_item(true),
            (MENU_RESUME_ID, "Resume Queue".to_owned())
        );
    }

    #[test]
    fn tray_lines_use_localized_native_strings() {
        let strings = NativeStrings::from_pairs(&[
            ("native.tray.idle", "Bereit"),
            ("native.tray.queuePaused", "Warteschlange pausiert"),
            (
                "native.tray.waitingZero",
                "Keine Dateien in der Warteschlange",
            ),
            ("native.tray.waiting_one", "{{count}} Datei wartet"),
            ("native.tray.waiting_other", "{{count}} Dateien warten"),
            ("native.tray.pauseQueue", "Warteschlange pausieren"),
            ("native.tray.resumeQueue", "Warteschlange fortsetzen"),
            ("native.tray.action.upscaling", "Vergrößern"),
        ]);
        let mut snap = sample_snapshot();
        assert_eq!(format_current_job_line_with(&snap, &strings), "Bereit");
        assert_eq!(
            format_waiting_line_with(0, &strings),
            "Keine Dateien in der Warteschlange"
        );
        assert_eq!(format_waiting_line_with(1, &strings), "1 Datei wartet");
        assert_eq!(format_waiting_line_with(4, &strings), "4 Dateien warten");
        assert_eq!(format_waiting_line_with(21, &strings), "21 Dateien warten");

        let ru_strings = NativeStrings::from_pairs(&[
            ("native.tray.waitingZero", "Нет ожидающих файлов"),
            ("native.tray.waiting_one", "{{count}} файл ожидает"),
            ("native.tray.waiting_21", "{{count}} файл ожидает"),
            ("native.tray.waiting_few", "{{count}} файла ожидают"),
            ("native.tray.waiting_many", "{{count}} файлов ожидают"),
            ("native.tray.waiting_other", "{{count}} файла ожидает"),
        ]);
        assert_eq!(
            format_waiting_line_with(0, &ru_strings),
            "Нет ожидающих файлов"
        );
        assert_eq!(format_waiting_line_with(1, &ru_strings), "1 файл ожидает");
        assert_eq!(format_waiting_line_with(2, &ru_strings), "2 файла ожидают");
        assert_eq!(format_waiting_line_with(5, &ru_strings), "5 файлов ожидают");
        assert_eq!(
            format_waiting_line_with(11, &ru_strings),
            "11 файлов ожидают"
        );
        assert_eq!(
            format_waiting_line_with(14, &ru_strings),
            "14 файлов ожидают"
        );
        assert_eq!(format_waiting_line_with(21, &ru_strings), "21 файл ожидает");
        assert_eq!(
            format_waiting_line_with(22, &ru_strings),
            "22 файла ожидают"
        );
        assert_eq!(
            format_waiting_line_with(25, &ru_strings),
            "25 файлов ожидают"
        );
        snap.paused = true;
        assert_eq!(
            format_current_job_line_with(&snap, &strings),
            "Warteschlange pausiert"
        );
        assert_eq!(
            pause_resume_item_with(false, &strings),
            (MENU_PAUSE_ID, "Warteschlange pausieren".to_owned())
        );
        assert_eq!(
            pause_resume_item_with(true, &strings),
            (MENU_RESUME_ID, "Warteschlange fortsetzen".to_owned())
        );
        assert_eq!(
            derive_action_label_with(
                "Enhancing",
                Some(r#"{"type":"job_request","data":{"stages":[{"kind":"upscale"}]}}"#),
                &strings
            ),
            "Vergrößern"
        );
    }

    #[test]
    fn tray_translates_job_phases_from_host_status() {
        let strings = NativeStrings::from_pairs(&[
            ("native.tray.action.editing", "Bearbeiten"),
            ("workerStage.saving", "Video wird gespeichert"),
            ("workerStage.loadingModel", "Videomodell wird geladen"),
            ("backend.stage.deblock", "JPEG-Artefakte werden entfernt"),
        ]);
        for (raw, localized) in [
            ("Editing", "Bearbeiten"),
            ("Saving video", "Video wird gespeichert"),
            ("Loading video model", "Videomodell wird geladen"),
            (
                "Removing JPEG artifacts · stage 1/2",
                "JPEG-Artefakte werden entfernt",
            ),
        ] {
            assert_eq!(derive_action_label_with(raw, None, &strings), localized);
        }
    }

    #[test]
    fn action_label_derives_upscaling_restoring_and_editing_from_request_or_stage() {
        assert_eq!(
            derive_action_label(
                "Enhancing",
                Some(r#"{"type":"job_request","data":{"stages":[{"kind":"upscale"}]}}"#)
            ),
            "Upscaling"
        );
        assert_eq!(
            derive_action_label(
                "Enhancing",
                Some(r#"{"type":"job_request","data":{"stages":[{"kind":"restore"}]}}"#)
            ),
            "Restoring"
        );
        assert_eq!(
            derive_action_label(
                "Processing",
                Some(r#"{"type":"edit_job_request","data":{}}"#)
            ),
            "Editing"
        );
        assert_eq!(
            derive_action_label("Removing JPEG artifacts · stage 1/2", None),
            "Removing JPEG artifacts"
        );
        assert_eq!(derive_action_label("Saving video", None), "Saving video");
        assert_eq!(derive_action_label("Cancelling", None), "Cancelling");
    }

    #[test]
    fn template_icon_extracts_dark_foreground_mark_from_cream_app_icon() {
        // 8x8 cream card with a 2x2 dark pixel in the centre.
        let mut rgba = Vec::with_capacity(8 * 8 * 4);
        for y in 0..8 {
            for x in 0..8 {
                if (3..=4).contains(&x) && (3..=4).contains(&y) {
                    rgba.extend_from_slice(&[20, 24, 17, 255]);
                } else {
                    rgba.extend_from_slice(&[242, 239, 231, 255]);
                }
            }
        }
        let icon = template_icon_from_rgba(&rgba, 8, 8).expect("template icon");
        assert_eq!(icon.width(), 36);
        assert_eq!(icon.height(), 36);
        // Corners should be transparent; centre should have solid black RGB and non-zero alpha.
        let out = icon.rgba();
        assert_eq!(out[3], 0);
        let centre = ((18 * 36 + 18) * 4) as usize;
        assert_eq!(out[centre], 0);
        assert_eq!(out[centre + 1], 0);
        assert_eq!(out[centre + 2], 0);
        assert!(out[centre + 3] > 200);
    }

    #[test]
    fn template_icon_extracts_light_foreground_mark_from_dark_app_icon() {
        // 8x8 obsidian card with a 2x2 light mark in the centre.
        let mut rgba = Vec::with_capacity(8 * 8 * 4);
        for y in 0..8 {
            for x in 0..8 {
                if (3..=4).contains(&x) && (3..=4).contains(&y) {
                    rgba.extend_from_slice(&[244, 244, 245, 255]);
                } else {
                    rgba.extend_from_slice(&[16, 16, 20, 255]);
                }
            }
        }
        let icon = template_icon_from_rgba(&rgba, 8, 8).expect("template icon");
        assert_eq!(icon.width(), 36);
        assert_eq!(icon.height(), 36);
        let out = icon.rgba();
        assert_eq!(out[3], 0);
        let centre = ((18 * 36 + 18) * 4) as usize;
        assert_eq!(out[centre], 0);
        assert_eq!(out[centre + 1], 0);
        assert_eq!(out[centre + 2], 0);
        assert!(out[centre + 3] > 200);
    }
}
