pub mod app_archive_engine;
#[cfg(unix)]
mod appimage_gstreamer;
mod autopilot;
mod awake_clock;
mod benchmark_speeds;
mod cache_cleanup;
mod cancellation;
mod catalog;
mod checkpoint_approvals;
mod commands;
mod compare;
mod crash_reports;
mod crop_trace;
mod database;
mod dereflect;
#[cfg(feature = "devdiag")]
mod devdiag;
mod device_identity;
#[cfg(not(feature = "devdiag"))]
mod devdiag {
    macro_rules! record {
        ($kind:expr, $id:expr $(,)?) => {{}};
        ($kind:expr, $id:expr, $($key:expr => $val:expr),+ $(,)?) => {{}};
    }
    pub(crate) use record;
}
#[cfg(any(target_os = "linux", test))]
mod diagnostics;
mod disk_room;
mod distribution;
mod downloads;
mod editing;
pub mod engine_chunks;
mod engine_files;
mod engine_manager;
mod engine_payload;
mod error;
mod estimate;
mod found_marks;
mod free_space;
mod gpu_notice;
mod grants;
mod hand_off;
mod headless_smoke;
#[cfg(test)]
mod host_contracts_a_tests;
#[cfg(test)]
mod host_contracts_b_tests;
mod host_open;
mod integrations;
mod job_plan;
mod launch;
pub mod macos_bundle_installer;
#[cfg(any(target_os = "macos", test))]
mod macos_window;
#[cfg(any(target_os = "linux", target_os = "macos", test))]
mod media_server;
mod model_speeds;
mod model_storage;
mod name_pattern;
mod native_menu;
mod native_strings;
mod output_names;
mod patch_preview;
mod paths;
#[cfg(test)]
mod perf_bench;
mod photo_plan;
mod pipe_lines;
mod plugin_token;
mod portable_copy;
mod preview_cache;
mod process_priority;
mod process_tree;
mod profile_lock;
mod programs;
mod protocol;
mod queue_timing;
mod reference_copies;
mod regular_file;
mod repair_mask;
mod results;
mod run_report;
mod scan_check;
mod sequence_proxy;
mod settings;
mod shared_files;
mod snapshot_changes;
mod speed_modes;
mod speed_probe;
mod speeds;
mod stamps_find;
mod state;
mod stay_awake;
mod step_results;
mod steps;
mod system_accent;
mod system_dir;
mod target_size;
#[cfg(test)]
mod test_sparse;
mod text_detect;
mod thumbnail;
mod trash;
mod tray;
mod types;
mod update_storage;
mod updates;
mod verified_dir;
mod video_preview;
mod webview_recovery;
mod windows_file_assoc;
mod worker;

use std::{
    env,
    ffi::OsString,
    path::{Path, PathBuf},
    sync::Arc,
    thread,
    time::{Duration, Instant},
};

use launch::{ImmediateAction, LaunchIntent, LaunchPolicy, ParsedLaunch};
use state::{lock, AppState};
use tauri::{Emitter, Manager};

pub(crate) fn compiled_context() -> tauri::Context<tauri::Wry> {
    tauri::generate_context!()
}

#[cfg(any(all(target_os = "windows", feature = "devdiag"), test))]
const WRY_DEFAULT_WEBVIEW2_BROWSER_ARGS: &str =
    "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection --autoplay-policy=no-user-gesture-required";

#[cfg(any(all(target_os = "windows", feature = "devdiag"), test))]
fn resolve_devdiag_webview2_browser_args(
    devdiag_env: Option<&str>,
    existing: Option<&str>,
    env_args: Option<&str>,
) -> Option<String> {
    if devdiag_env.map(str::trim) != Some("1") {
        return None;
    }
    let extra = env_args.map(str::trim).filter(|value| !value.is_empty())?;
    let base = existing
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .unwrap_or(WRY_DEFAULT_WEBVIEW2_BROWSER_ARGS);
    Some(format!("{base} {extra}"))
}

/// WebView2 Runtime 150+ ignores `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` in elevated host
/// processes (including GitHub Actions' `runneradmin`), which drops Edge WebDriver's
/// `--remote-debugging-port`. In `devdiag` Windows builds only, when `LOCALSR_DEVDIAG=1`,
/// forward that variable through `WindowConfig.additional_browser_args` (WebView2's COM API
/// option, which survives elevation) while keeping wry's default flags. Non-`devdiag`
/// release builds never compile or apply this.
#[cfg(any(all(target_os = "windows", feature = "devdiag"), test))]
fn apply_devdiag_webview2_browser_args(
    windows: &mut [tauri::utils::config::WindowConfig],
    devdiag_env: Option<&str>,
    env_args: Option<&str>,
) {
    #[cfg(all(target_os = "windows", feature = "devdiag"))]
    {
        for window in windows {
            if let Some(merged) = resolve_devdiag_webview2_browser_args(
                devdiag_env,
                window.additional_browser_args.as_deref(),
                env_args,
            ) {
                window.additional_browser_args = Some(merged);
            }
        }
    }
    #[cfg(not(all(target_os = "windows", feature = "devdiag")))]
    {
        let _ = (windows, devdiag_env, env_args);
    }
}

/// The compiled context, with Tauri's own app folders in a portable copy's data folder: on
/// Windows and Linux they hold the window's web data (WebView2's and WebKitGTK's profile).
/// WKWebView keeps its data in the account's Library whatever the folders are.
fn app_context() -> tauri::Context<tauri::Wry> {
    let mut context = compiled_context();
    if let Some(copy) = portable_copy::current().filter(|copy| copy.writable()) {
        context.config_mut().app.app_directories_override = Some(
            tauri::utils::config::AppDirectoriesOverride::Root(copy.webview_root()),
        );
    }
    #[cfg(all(target_os = "windows", feature = "devdiag"))]
    {
        let devdiag_env = env::var("LOCALSR_DEVDIAG").ok();
        let webview2_args = env::var("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS").ok();
        apply_devdiag_webview2_browser_args(
            &mut context.config_mut().app.windows,
            devdiag_env.as_deref(),
            webview2_args.as_deref(),
        );
    }
    context
}

#[doc(hidden)]
pub fn fuzz_detect_gguf_edit_family(bytes: &[u8]) -> Option<&'static str> {
    editing::detect_gguf_edit_family_bytes(bytes)
}

#[doc(hidden)]
pub fn fuzz_parse_engine_manifest(bytes: &[u8]) -> std::io::Result<()> {
    engine_payload::parse_manifest(bytes).map(|_| ())
}

/// Files macOS asked us to open before the setup hook created the app state.
///
/// When the app is launched by opening a document, `application:openURLs:` is
/// delivered before Tauri's `Ready` event runs `setup`, so there is no managed
/// state yet. The paths wait here and are read as a request in `setup`, which, like
/// the open event, runs on the main thread.
#[cfg(target_os = "macos")]
static EARLY_OPENED_PATHS: std::sync::Mutex<Vec<Vec<PathBuf>>> = std::sync::Mutex::new(Vec::new());

/// What launches are checked against: the account's plugin token (`plugin_token.rs`), the
/// home folder and the temporary folder. Read again for every launch, so a token made after
/// LocalSR started counts too.
fn launch_policy() -> LaunchPolicy {
    LaunchPolicy::current(
        plugin_token::account_folder().and_then(|folder| plugin_token::load(&folder)),
    )
}

/// Launch requests that arrive while LocalSR runs are read on this thread, one after another
/// in the order they came, so reading a request (its run file, its files and folders) never
/// holds up the window.
fn on_launch_thread(job: impl FnOnce() + Send + 'static) {
    type Job = Box<dyn FnOnce() + Send>;
    static QUEUE: std::sync::OnceLock<std::sync::Mutex<std::sync::mpsc::Sender<Job>>> =
        std::sync::OnceLock::new();
    let queue = QUEUE.get_or_init(|| {
        let (sender, receiver) = std::sync::mpsc::channel::<Job>();
        let spawned = thread::Builder::new()
            .name("localsr-launch".into())
            .spawn(move || {
                for job in receiver {
                    job();
                }
            });
        if let Err(error) = spawned {
            eprintln!("LocalSR could not start the launch reader: {error}");
        }
        std::sync::Mutex::new(sender)
    });
    let job: Job = Box::new(job);
    let unsent = match queue.lock() {
        Ok(sender) => sender.send(job).err().map(|error| error.0),
        Err(_) => Some(job),
    };
    // Without the thread the request is still read, here.
    if let Some(job) = unsent {
        job();
    }
}

pub fn run() {
    let restarted = hand_off::take_restarted_marker();
    #[cfg(target_os = "linux")]
    appimage_gstreamer::use_own_registry();
    // No UI, profile or worker: other updater processes query the file they are
    // about to replace, rather than trusting their own running package version.
    if env::args_os()
        .nth(1)
        .is_some_and(|arg| arg == "--headless-update-version")
    {
        println!("{}", env!("CARGO_PKG_VERSION"));
        return;
    }
    let raw_args: Vec<OsString> = env::args_os().collect();
    if let Some(exit_code) = engine_payload::run_arguments(&raw_args) {
        std::process::exit(exit_code);
    }
    if let Some(exit_code) = paths::run_uninstall_cleanup_arguments(&raw_args) {
        std::process::exit(exit_code);
    }
    if let Some(exit_code) = windows_file_assoc::run_arguments(&raw_args) {
        std::process::exit(exit_code);
    }
    let cwd = env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    // The flags only; the request is read again below, once the profile's token is known.
    let parsed = launch::parse_os_arguments(env::args_os().skip(1), &cwd, &LaunchPolicy::default());
    if parsed.headless_smoke_test {
        let exit_code = headless_smoke::run();
        if exit_code != 0 {
            std::process::exit(exit_code);
        }
        return;
    }
    if let Some(exit_code) = run_immediate_action(parsed.action) {
        if exit_code != 0 {
            std::process::exit(exit_code);
        }
        return;
    }

    // A portable copy that cannot write beside itself, or an executable started from inside
    // its zip, ends here with a system message, before anything is written.
    if let Some(exit_code) = portable_copy::stop_at_start() {
        std::process::exit(exit_code);
    }

    crash_reports::install_hook();
    let mut early_notices = Vec::new();
    if let Ok(paths) = paths::AppPaths::discover() {
        let enabled = settings::load(&paths).0.crash_reports;
        crash_reports::configure_hook(&paths, enabled);
        crash_reports::cleanup(&paths);
        // After the window crashed in a loop: this start draws no colour glyphs.
        #[cfg(target_os = "linux")]
        early_notices.extend(webview_recovery::apply_safe_start(&paths.next_root));
        // The plugins copy this token into their run files (`plugin_token.rs`); without it
        // they cannot work, which the window says once.
        if paths.portable_copy.is_none() {
            if let Err(error) = plugin_token::ensure(&paths.next_root) {
                early_notices.push(format!(
                    "LocalSR could not make the key its Lightroom and Photoshop plugins use, in {}: {error}. The plugins will report a missing key until it can.",
                    paths.next_root.display()
                ));
            }
        }
    }
    // Defer parsing launch arguments (and consuming any one-use private plugin request_ref)
    // until `.setup(...)` AFTER `tauri_plugin_single_instance` decides this process is the
    // winning instance — otherwise a secondary Windows/Linux process would consume the private
    // request before forwarding its original argv to the running instance.
    let initial_args: Vec<OsString> = env::args_os().skip(1).collect();

    // A crash during an executable swap is rolled back before anything opens the profile.
    if updates::recover_interrupted_update() {
        return;
    }
    // Then an engine switch that a crash cut short, for the version that runs now.
    updates::recover_engine_switch_at_start();
    // And an engine installation that a crash killed between its two renames, beside it.
    if let Ok(executable) = env::current_exe() {
        engine_payload::recover_beside(&executable);
    }
    #[cfg(target_os = "macos")]
    macos_window::disable_state_restoration("com.localsr.desktop.next");

    let application = match build_application(initial_args, cwd, parsed.smoke_test, early_notices) {
        Ok(application) => application,
        Err(error) if hand_off::is_hand_off_failure(&error) => {
            recover_from_failed_hand_off(&error, restarted)
        }
        Err(error) => panic!("failed to build LocalSR: {error:?}"),
    };

    application.run(|app, event| {
        if let tauri::RunEvent::ExitRequested { api, code, .. } = &event {
            if !matches!(code, Some(tauri::RESTART_EXIT_CODE)) && !request_quit(app, *code) {
                api.prevent_exit();
            }
        }
        if matches!(&event, tauri::RunEvent::Exit) {
            let state = app.state::<Arc<AppState>>();
            let _ = step_results::release(&state);
            let _ = step_results::drop_run(&state);
            worker::shutdown(&state);
            // Keep the process alive until the supervisor has removed the job's scratch.
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
            while state.worker.pid.load(std::sync::atomic::Ordering::SeqCst) != 0
                && std::time::Instant::now() < deadline
            {
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            worker::tidy_after_shutdown(&state);
            #[cfg(any(target_os = "linux", target_os = "macos"))]
            if let Ok(mut server) = state.media_server.lock() {
                server.take();
            };
        }
        #[cfg(target_os = "macos")]
        if let tauri::RunEvent::Opened { urls } = &event {
            let paths = urls
                .iter()
                .filter_map(|url| url.to_file_path().ok())
                .collect::<Vec<_>>();
            if paths.is_empty() {
                return;
            }
            if app.try_state::<Arc<AppState>>().is_some() {
                // A run file (`launch::RUN_FILE_EXTENSION`) opens as the request it holds.
                let app = app.clone();
                on_launch_thread(move || {
                    let Some(state) = app.try_state::<Arc<AppState>>() else {
                        return;
                    };
                    let state = state.inner().clone();
                    let policy = launch_policy();
                    let intents = launch::intents_for_opened_paths(&paths, &policy);
                    enqueue_launch_intents(&app, &state, intents, &policy);
                });
            } else if let Ok(mut early) = EARLY_OPENED_PATHS.lock() {
                early.push(paths);
            }
        }
        #[cfg(target_os = "macos")]
        if let tauri::RunEvent::Reopen { .. } = &event {
            focus_main_window(app);
        }
    });
}

/// Tell the user once about what start-up had to work around.
fn show_startup_notices(app: &tauri::AppHandle, state: &AppState) {
    use tauri_plugin_dialog::{DialogExt, MessageDialogKind};

    let mut notices = state.take_startup_notices();
    notices.extend(engine_manager::engine_waiting_notice(
        state,
        &updates::UpdateConfig::load(),
        std::env::consts::OS,
        std::env::consts::ARCH,
    ));
    if notices.is_empty() {
        return;
    }
    app.dialog()
        .message(notices.join("\n\n"))
        .title("LocalSR")
        .kind(MessageDialogKind::Warning)
        .show(|_| {});
}

fn run_immediate_action(action: ImmediateAction) -> Option<i32> {
    let result = match action {
        ImmediateAction::Run => return None,
        ImmediateAction::InstallIntegrations => integrations::install(),
        ImmediateAction::UninstallIntegrations => integrations::uninstall(),
    };
    match result {
        Ok(status) => {
            println!("{}", status.summary);
            Some(0)
        }
        Err(error) => {
            eprintln!("{error}");
            Some(1)
        }
    }
}

/// The app. Build it at most once per process: the event loop it creates cannot be
/// created again (see `hand_off`).
fn build_application(
    initial_args: Vec<OsString>,
    initial_cwd: PathBuf,
    smoke_test: bool,
    early_notices: Vec<String>,
) -> tauri::Result<tauri::App> {
    let context = app_context();
    let builder = tauri::Builder::default();
    // This plugin must be registered first. A second file-manager launch
    // is folded into the existing queue instead of starting a competing
    // worker and SQLite connection.
    #[cfg(target_os = "macos")]
    let builder = if should_register_macos_single_instance(&context.config().identifier) {
        builder.plugin(single_instance(&context.config().identifier))
    } else {
        builder
    };
    #[cfg(not(target_os = "macos"))]
    let builder = builder.plugin(single_instance(&context.config().identifier));
    let builder = builder
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .on_menu_event(|app, event| native_menu::dispatch(app, event.id().as_ref()))
        .on_window_event(|window, event| {
            grant_dropped_window_paths(window.app_handle(), event);
            handle_window_close(window, event);
            #[cfg(target_os = "macos")]
            if matches!(event, tauri::WindowEvent::Focused(true)) && window.label() == "main" {
                macos_window::recover_or_repaint_main_webview(window.app_handle());
            }
        })
        .on_webview_event(|webview, event| {
            grant_dropped_webview_paths(webview.app_handle(), event);
        });
    // Reload once, then stop and say so if it dies again right away (webview_recovery.rs).
    #[cfg(target_os = "macos")]
    let builder =
        builder.on_web_content_process_terminate(webview_recovery::web_content_terminated);
    let builder = builder.setup(move |app| {
        let paths = paths::AppPaths::discover()?;
        // Before the queue is opened: its start marks running jobs interrupted and sweeps
        // their scratch, which must never happen to another running instance's jobs.
        if !profile_lock::hold_at_start(&paths.next_root) {
            stop_second_instance();
        }
        let state = Arc::new(AppState::from_paths(paths)?);
        #[cfg(target_os = "macos")]
        macos_window::route_native_quit(app.handle());

        #[cfg(feature = "devdiag")]
        if let Err(error) = devdiag::init_sink(&state.paths.next_root.join("devdiag")) {
            eprintln!("LocalSR could not initialize devdiag sink: {error}");
        }
        devdiag::record!("startup", "host", "version" => env!("CARGO_PKG_VERSION"));
        if let Err(error) = cache_cleanup::cleanup_at_start(&state) {
            eprintln!("LocalSR could not clean the model cache: {error}");
        }
        // A Windows installer that finished while LocalSR was closed.
        updates::confirm_pending_install(
            &state.paths.next_root,
            &app.package_info().version.to_string(),
        );
        worker::take_previous_gpu_crash(&state);
        for notice in early_notices.clone() {
            state.add_startup_notice(notice);
        }
        let policy = launch_policy();
        let initial_intents =
            launch::parse_os_arguments(initial_args.clone(), &initial_cwd, &policy).intents();
        for intent in initial_intents {
            let intent = accept_launch_intent(&state, intent, &policy);
            lock(&state.launch_intents)?.push(intent);
        }
        #[cfg(target_os = "macos")]
        if let Ok(mut early) = EARLY_OPENED_PATHS.lock() {
            for paths in early.drain(..) {
                for intent in launch::intents_for_opened_paths(&paths, &policy) {
                    let intent = accept_launch_intent(&state, intent, &policy);
                    lock(&state.launch_intents)?.push(intent);
                }
            }
        }
        app.manage(state.clone());
        // The graphics card check (nvidia-smi can be slow) runs in the background;
        // the window refreshes when it has the final answer.
        let detecting_app = app.handle().clone();
        gpu_notice::warm_engine_recommendation(&state.paths.next_root, move || {
            state::emit_state_changed(&detecting_app)
        });
        authorize_asset_caches(&app.asset_protocol_scope(), &state.paths)?;
        *lock(&state.bundled_engine_path)? = worker::bundled_engine_executable(app.handle());
        if !smoke_test {
            show_startup_notices(app.handle(), &state);
        }
        let pins = lock(&state.settings)?.recipe_pins.clone();
        native_menu::install(app, &lock(&state.recipes)?, &pins)?;
        tray::install(app.handle());
        #[cfg(target_os = "macos")]
        macos_window::configure_main_window(app.handle());
        fit_main_window(app.handle());
        #[cfg(any(target_os = "linux", target_os = "windows"))]
        webview_recovery::watch_main_webview(app.handle(), state.clone());
        let startup_state = state.clone();
        let startup_app = app.handle().clone();
        tauri::async_runtime::spawn_blocking(move || {
            if !crate::distribution::managed_by_store() {
                engine_manager::recover_engine_files_at_startup(&startup_state);
                engine_manager::anchor_installed_engines_at_start(&startup_state, &startup_app);
            }
            worker::start_or_report(&startup_state, &startup_app);
        });
        if smoke_test {
            start_smoke_monitor(app.handle().clone(), state);
        }
        Ok(())
    });

    macro_rules! localsr_invoke_handler {
        ($($extra:path),* $(,)?) => {
            tauri::generate_handler![
                updates::update_status,
                updates::skip_update,
                updates::open_update_discover,
                updates::open_store_updates,
                updates::check_update,
                updates::check_update_at_launch,
                updates::download_update,
                updates::install_update,
                updates::cancel_update,
                updates::discard_update,
                updates::set_update_channel,
                updates::recover_update_settings,
                engine_manager::refresh_engine_catalog,
                engine_manager::install_engine,
                engine_manager::cancel_engine_install,
                engine_manager::use_engine,
                engine_manager::verify_engine,
                engine_manager::remove_engine,
                engine_manager::choose_engine_manifest,
                engine_manager::import_engine,
                engine_manager::install_mlx_component,
                engine_manager::cancel_mlx_component_install,
                engine_manager::remove_mlx_component,
                engine_manager::nvidia_pack_status,
                engine_manager::change_nvidia_pack,
                engine_manager::cancel_nvidia_pack_install,
                commands::open_bug_report,
                commands::list_crash_reports,
                commands::delete_crash_report,
                commands::delete_all_crash_reports,
                commands::record_frontend_error,
                cache_cleanup::cache_size,
                cache_cleanup::clear_cache,
                commands::bootstrap,
                commands::get_snapshot,
                commands::get_snapshot_changes,
                commands::open_model_license,
                commands::open_example_source,
                model_speeds::model_speeds,
                photo_plan::photo_plan_preview,
                scan_check::scan_check,
                commands::take_launch_intents,
                commands::add_request_media,
                commands::approve_untrusted_launch_request,
                commands::dismiss_untrusted_launch_request,
                commands::scan_media_folder,
                commands::add_folder,
                commands::add_folder_as,
                commands::add_media,
                commands::import_image_sequence,
                commands::set_image_sequence_fps,
                sequence_proxy::make_sequence_proxy,
                sequence_proxy::cancel_sequence_proxy,
                commands::choose_media_files,
                commands::choose_media_folder,
                commands::choose_output_directory,
                commands::preview_output_name,
                commands::output_folder_room,
                commands::choose_model_directory,
                commands::set_model_directory,
                commands::reset_model_directory,
                commands::dismiss_gpu_download_notice,
                commands::dismiss_linux_menu_prompt,
                commands::install_linux_menu,
                commands::uninstall_linux_menu,
                commands::choose_custom_model,
                commands::checkpoint_consent,
                commands::choose_benchmark_export,
                commands::select_media,
                commands::remove_media,
                commands::clear_media,
                commands::get_repair_strokes,
                commands::set_repair_strokes,
                commands::get_step_strokes,
                commands::set_step_strokes,
                commands::set_media_settings,
                found_marks::find_marks,
                found_marks::cancel_find_marks,
                found_marks::clear_found_marks,
                found_marks::get_found_marks,
                found_marks::get_found_mask,
                text_detect::text_detect,
                text_detect::cancel_text_detect,
                stamps_find::find_stamps,
                stamps_find::cancel_find_stamps,
                commands::clear_results,
                commands::hide_result,
                commands::trash_result,
                commands::trash_all_results,
                commands::save_settings,
                commands::set_preference,
                commands::set_native_strings,
                system_accent::system_accent,
                commands::set_run_low_priority,
                commands::set_privacy_choice,
                commands::save_recipe,
                commands::delete_recipe,
                commands::plan_job,
                commands::start_jobs,
                commands::reorder_queue,
                commands::remove_queued,
                commands::open_edit_link,
                commands::start_edit,
                commands::preview_edit_memory,
                commands::choose_edit_references,
                commands::add_edit_references,
                commands::remove_edit_references,
                commands::choose_edit_user_loras,
                commands::remove_edit_user_lora,
                commands::set_edit_user_lora_weight,
                commands::start_benchmark,
                benchmark_speeds::benchmark_plan,
                benchmark_speeds::speed_rows,
                benchmark_speeds::benchmark_share_model_speeds,
                speeds::forget_speeds,
                speed_probe::improve_estimate,
                speed_probe::cancel_improve_estimate,
                commands::export_benchmark,
                commands::fetch_benchmark_leaderboard,
                commands::submit_benchmark_leaderboard,
                commands::prepare_video_comparison,
                commands::prepare_compare_video,
                commands::cancel_video_comparison,
                commands::request_image_comparison,
                commands::request_compare,
                commands::set_compare_menu_mode,
                commands::request_compare_regions,
                commands::clear_compare_regions,
                commands::request_preview_regions,
                patch_preview::request_patch_preview,
                patch_preview::cancel_patch_preview,
                autopilot::request_diagnosis,
                autopilot::use_suggestion,
                autopilot::suggestion_cost,
                autopilot::undo_suggestion,
                commands::clear_preview_regions,
                commands::note_preview_crop,
                commands::retry_engine,
                commands::retry_job_on_cpu,
                commands::retry_job,
                commands::retry_job_with,
                commands::cancel_jobs,
                commands::cancel_jobs_for_media,
                commands::start_model_trials,
                commands::estimate_model_trials,
                commands::estimate_start,
                estimate::model_times,
                commands::estimate_edit,
                commands::list_media_results,
                commands::list_all_media_results,
                commands::refresh_capabilities,
                commands::clear_device_crash,
                commands::probe_path,
                commands::download_model,
                commands::cancel_download,
                commands::remove_model,
                commands::import_catalog_model,
                commands::open_result,
                commands::open_user_guide,
                commands::open_download_page,
                commands::reveal_data_folder,
                commands::open_custom_model_tutorial,
                commands::open_intel_mac_help,
                commands::open_privacy_page,
                commands::open_licences_page,
                commands::open_nvidia_licence,
                commands::open_source_page,
                commands::open_release_notes_page,
                commands::open_leaderboard_page,
                commands::benchmark_leaderboard_configured,
                commands::reveal_result,
                commands::save_result_as,
                commands::reveal_saved_copy,
                commands::use_result_as_input,
                commands::open_output_directory,
                commands::detect_external_ffmpeg,
                commands::choose_external_ffmpeg,
                commands::check_external_ffmpeg,
                commands::choose_edit_runtime,
                commands::choose_edit_model_file,
                commands::save_custom_edit_model,
                commands::open_ffmpeg_download_page,
                commands::ffmpeg_install_hint,
                commands::open_terminal_with_install_command,
                commands::diagnostic_summary,
                commands::integration_status,
                commands::install_integrations,
                commands::uninstall_integrations,
                $($extra,)*
            ]
        };
    }

    #[cfg(feature = "devdiag")]
    let builder = builder.invoke_handler(localsr_invoke_handler!(devdiag::devdiag_report));
    #[cfg(not(feature = "devdiag"))]
    let builder = builder.invoke_handler(localsr_invoke_handler!());

    builder.build(context)
}

/// The single-instance plugin could not hand this launch to the instance that holds its
/// D-Bus name, e.g. `NoReply` because that instance died during the call (#203). Start
/// again in place once; if that fails the same way, stop rather than run a second host.
fn recover_from_failed_hand_off(error: &tauri::Error, restarted: bool) -> ! {
    match hand_off::recovery(hand_off::CAN_RESTART, restarted) {
        hand_off::Recovery::Restart => {
            eprintln!(
                "LocalSR could not reach the instance already registered ({error}); starting again"
            );
            let error = hand_off::restart();
            eprintln!("LocalSR could not start again: {error}");
        }
        hand_off::Recovery::Stop => eprintln!(
            "LocalSR could not reach the instance already registered ({error}). \
             Close the other LocalSR, or end its process, and start LocalSR again."
        ),
    }
    std::process::exit(1)
}

/// Observed `lstat` metadata for the macOS single-instance socket path in `/tmp`.
#[cfg(any(target_os = "macos", test))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct SingleInstancePathEntry {
    is_socket: bool,
    uid: u32,
}

/// The fixed `/tmp` socket path `tauri-plugin-single-instance` opens on macOS.
#[cfg(any(target_os = "macos", test))]
fn macos_single_instance_socket_path(identifier: &str) -> PathBuf {
    let normalized = identifier.replace(['.', '-'], "_");
    PathBuf::from(format!("/tmp/{normalized}_si.sock"))
}

/// Whether the macOS single-instance plugin may safely register against its `/tmp` socket.
///
/// Missing path or a Unix domain socket owned by `euid` is safe. Any entry owned by another uid
/// (or a non-socket / symlink at the path) means another local account may be squatting on the
/// fixed name, so skip the plugin and start normally rather than connecting and quitting.
#[cfg(any(target_os = "macos", test))]
fn allow_macos_single_instance(entry: Option<SingleInstancePathEntry>, euid: u32) -> bool {
    match entry {
        None => true,
        Some(meta) => meta.is_socket && meta.uid == euid,
    }
}

#[cfg(target_os = "macos")]
fn should_register_macos_single_instance(identifier: &str) -> bool {
    use std::os::unix::fs::{FileTypeExt, MetadataExt};
    let path = macos_single_instance_socket_path(identifier);
    let entry = match std::fs::symlink_metadata(&path) {
        Ok(meta) => Some(SingleInstancePathEntry {
            is_socket: meta.file_type().is_socket(),
            uid: meta.uid(),
        }),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
        Err(error) => {
            eprintln!(
                "LocalSR: could not inspect single-instance socket {}: {error}; \
                 skipping single-instance plugin",
                path.display()
            );
            return false;
        }
    };
    let euid = unsafe { libc::geteuid() };
    let allowed = allow_macos_single_instance(entry, euid);
    if !allowed {
        eprintln!(
            "LocalSR: skipping single-instance plugin because {} is not a socket owned by uid \
             {euid}",
            path.display()
        );
    }
    allowed
}

/// A second LocalSR on a profile that another running LocalSR holds (`profile_lock`):
/// say so and end, before anything in the profile is touched.
fn stop_second_instance() -> ! {
    const TITLE: &str = "LocalSR is already running";
    const TEXT: &str = "LocalSR is already open for this account, so this second start ends \
        without touching its queue. Switch to the LocalSR window that is open, or quit it \
        before you start LocalSR again.";
    eprintln!("{TITLE}: {TEXT}");
    rfd::MessageDialog::new()
        .set_level(rfd::MessageLevel::Info)
        .set_title(TITLE)
        .set_description(TEXT)
        .set_buttons(rfd::MessageButtons::Ok)
        .show();
    std::process::exit(0);
}

/// One running LocalSR at a time. A second start of this copy hands its files to it. A start
/// of another copy (another folder, a portable and an installed copy) never does: on Windows
/// and macOS this copy names the other in a `second-copy` event, and on Linux, where an
/// AppImage's path says nothing, a portable copy has a single-instance name of its own.
fn single_instance(identifier: &str) -> tauri::plugin::TauriPlugin<tauri::Wry> {
    let builder = tauri_plugin_single_instance::Builder::new().callback(|app, argv, cwd| {
        let app = app.clone();
        on_launch_thread(move || {
            #[cfg(not(target_os = "linux"))]
            if let Some(other) = env::current_exe()
                .ok()
                .and_then(|own| portable_copy::other_copy(&argv, Path::new(&cwd), &own))
            {
                report_second_copy(&app, &other);
                return;
            }
            // Before the app state exists there is no list to add the files to.
            let Some(state) = app.try_state::<Arc<AppState>>() else {
                focus_main_window(&app);
                return;
            };
            let state = state.inner().clone();
            let policy = launch_policy();
            let parsed = parse_forwarded_arguments(argv, &cwd, &policy);
            if parsed.action == ImmediateAction::Run {
                enqueue_launch_intents(&app, &state, parsed.intents(), &policy);
            }
        });
    });
    #[cfg(target_os = "linux")]
    let builder = match portable_copy::single_instance_name(identifier, portable_copy::current()) {
        Some(name) => builder.dbus_id(name),
        None => builder,
    };
    #[cfg(not(target_os = "linux"))]
    let _ = identifier;
    builder.build()
}

/// What the window shows when another copy was started: both copies' folders.
#[cfg(not(target_os = "linux"))]
#[derive(Clone, serde::Serialize)]
struct SecondCopy {
    other_path: String,
    own_path: String,
}

#[cfg(not(target_os = "linux"))]
fn report_second_copy(app: &tauri::AppHandle, other: &Path) {
    let own = portable_copy::current()
        .map(|copy| copy.app_folder().to_path_buf())
        .or_else(|| {
            let exe = env::current_exe().ok()?;
            portable_copy::app_folder(env::consts::OS, &exe, None, |_| Ok(None)).ok()
        })
        .unwrap_or_default();
    let _ = app.emit(
        "second-copy",
        SecondCopy {
            other_path: other.to_string_lossy().into_owned(),
            own_path: own.to_string_lossy().into_owned(),
        },
    );
    focus_main_window(app);
}

pub(crate) fn authorize_asset_caches(
    scope: &tauri::scope::fs::Scope,
    paths: &paths::AppPaths,
) -> error::AppResult<()> {
    scope
        .allow_directory(&paths.preview_root, false)
        .map_err(|error| {
            crate::error::AppError::Config(format!(
                "could not authorize the preview cache: {error}"
            ))
        })?;
    // The optional sequence cache may not exist yet, or may be unavailable. Authorize it
    // when a proxy is requested as well, so neither condition prevents app startup.
    if paths.sequence_proxies_root.exists() {
        if let Err(error) =
            sequence_proxy::authorize_cache_directory(scope, &paths.sequence_proxies_root)
        {
            eprintln!("LocalSR could not authorize the sequence proxy cache: {error}");
        }
    }
    Ok(())
}

fn parse_forwarded_arguments(argv: Vec<String>, cwd: &str, policy: &LaunchPolicy) -> ParsedLaunch {
    // Reject forwarded invocations when either `cwd` or an argument contains U+FFFD (which
    // single-instance IPC produces via lossy conversion of invalid UTF-8 OS strings) so relative
    // arguments cannot resolve beneath a replacement-character sibling directory.
    if cwd.contains('\u{FFFD}') {
        return ParsedLaunch::default();
    }
    let arguments = argv
        .into_iter()
        .skip(1)
        .filter(|arg| !arg.contains('\u{FFFD}'))
        .map(OsString::from);
    launch::parse_os_arguments(arguments, Path::new(cwd), policy)
}

/// Grant a launch's files and set up its output folders and result file.
///
/// - Unsigned `.localsr-run` files (`intent.untrusted_run_file`) grant NOTHING and perform ZERO
///   filesystem I/O here; their candidate paths wait under `untrusted_request_id` until the user
///   explicitly approves them via `approve_untrusted_launch_request`.
/// - Trusted run files resolve sources once inside `run_report::handle_launch` (freezing
///   canonical paths into `intent.files`) BEFORE granting those exact files one by one (never as
///   a folder, and granting nothing if the request was refused).
fn accept_launch_intent(
    state: &Arc<AppState>,
    mut intent: LaunchIntent,
    policy: &LaunchPolicy,
) -> LaunchIntent {
    if intent.untrusted_run_file {
        if let Some(request_id) = intent.untrusted_request_id.clone() {
            if let Ok(mut pending) = state.pending_untrusted_requests.lock() {
                let limit = std::time::Duration::from_secs(30 * 60);
                pending.retain(|_, (_, at)| at.elapsed() < limit);
                if pending.len() >= 64 {
                    if let Some(oldest) = pending
                        .iter()
                        .min_by_key(|(_, (_, at))| *at)
                        .map(|(k, _)| k.clone())
                    {
                        pending.remove(&oldest);
                    }
                }
                pending.insert(
                    request_id,
                    (intent.files.clone(), std::time::Instant::now()),
                );
            }
        }
        return intent;
    }
    if intent.from_request_file {
        run_report::handle_launch(state, &mut intent, policy);
        if intent.refused.is_none() {
            state.grants.grant_media_files(&intent.files);
        }
    } else {
        state.grants.grant_launch_files(&intent.files);
        run_report::handle_launch(state, &mut intent, policy);
    }
    intent
}

fn enqueue_launch_intents(
    app: &tauri::AppHandle,
    state: &Arc<AppState>,
    intents: Vec<LaunchIntent>,
    policy: &LaunchPolicy,
) {
    if !intents.is_empty() {
        for intent in intents {
            let intent = accept_launch_intent(state, intent, policy);
            if let Ok(mut pending) = state.launch_intents.lock() {
                pending.push(intent);
            }
        }
        let _ = app.emit("launch-intent-available", ());
    }
    focus_main_window(app);
}

/// Shrinks the window to the screen's work area. The configured 1380 × 860 is taller
/// than a 1366 × 768 laptop or a 1280 × 800 display, where the status bar with the
/// start button would sit under the taskbar or the Dock.
fn fit_main_window(app: &tauri::AppHandle) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let (Ok(Some(monitor)), Ok(outer), Ok(inner)) = (
        window.current_monitor(),
        window.outer_size(),
        window.inner_size(),
    ) else {
        return;
    };
    let area = monitor.work_area();
    if outer.width <= area.size.width && outer.height <= area.size.height {
        return;
    }
    let frame_width = outer.width.saturating_sub(inner.width);
    let frame_height = outer.height.saturating_sub(inner.height);
    let width = inner.width.min(area.size.width.saturating_sub(frame_width));
    let height = inner
        .height
        .min(area.size.height.saturating_sub(frame_height));
    let _ = window.set_size(tauri::PhysicalSize::new(width, height));
    let left = area.position.x + (area.size.width.saturating_sub(width + frame_width) / 2) as i32;
    let top = area.position.y + (area.size.height.saturating_sub(height + frame_height) / 2) as i32;
    let _ = window.set_position(tauri::PhysicalPosition::new(left, top));
}

fn grant_dropped_window_paths(app: &tauri::AppHandle, event: &tauri::WindowEvent) {
    if let tauri::WindowEvent::DragDrop(tauri::DragDropEvent::Drop { paths, .. }) = event {
        if let Some(state) = app.try_state::<Arc<AppState>>() {
            state.grants.grant_dropped_media(paths);
        }
    }
}

fn grant_dropped_webview_paths(app: &tauri::AppHandle, event: &tauri::WebviewEvent) {
    if let tauri::WebviewEvent::DragDrop(tauri::DragDropEvent::Drop { paths, .. }) = event {
        if let Some(state) = app.try_state::<Arc<AppState>>() {
            state.grants.grant_dropped_media(paths);
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ExitAction {
    Allow,
    Hide,
    Wait,
    Prompt,
    KeepOpen,
}

#[derive(Clone, Copy)]
enum ExitIntent {
    Quit,
    Close,
    KeepRunning,
}

fn write_exit_decision(
    intent: ExitIntent,
    saving: bool,
    waiting_or_running: bool,
    pending: bool,
    write_failed: bool,
) -> ExitAction {
    if cfg!(target_os = "macos") && matches!(intent, ExitIntent::Close) {
        ExitAction::Hide
    } else if pending || write_failed || matches!(intent, ExitIntent::KeepRunning) {
        ExitAction::KeepOpen
    } else if waiting_or_running {
        ExitAction::Prompt
    } else if saving {
        ExitAction::Wait
    } else {
        ExitAction::Allow
    }
}

#[derive(Default, PartialEq, Eq)]
pub(crate) enum QuitProgress {
    #[default]
    Idle,
    Pending,
    Approved,
}

pub(crate) fn quit_in_progress(state: &AppState) -> bool {
    state
        .quit
        .lock()
        .is_ok_and(|quit| *quit != QuitProgress::Idle)
}

fn quit_work(state: &AppState) -> error::AppResult<(bool, bool, u64)> {
    let database = lock(&state.database)?;
    let runtime = lock(&state.runtime)?;
    let running = std::iter::once(&runtime.active_job_id)
        .chain(&runtime.active_batch_job_ids)
        .any(|id| !id.is_empty() && !runtime.saving.iter().any(|save| save.job_id == *id));
    Ok((
        !runtime.saving.is_empty(),
        running || database.queued_job_count()? != 0,
        state
            .worker
            .save_failures
            .load(std::sync::atomic::Ordering::SeqCst),
    ))
}

fn request_quit(app: &tauri::AppHandle, code: Option<i32>) -> bool {
    let Some(state) = app.try_state::<Arc<AppState>>() else {
        return true;
    };
    if state
        .worker
        .shutting_down
        .load(std::sync::atomic::Ordering::SeqCst)
        || code.is_some_and(|code| code != 0)
    {
        return true;
    }
    let Ok(mut quit) = lock(&state.quit) else {
        return false;
    };
    if *quit == QuitProgress::Approved {
        return true;
    }
    if write_exit_decision(
        ExitIntent::Quit,
        false,
        false,
        *quit == QuitProgress::Pending,
        false,
    ) == ExitAction::KeepOpen
    {
        return false;
    }
    let failures = state
        .worker
        .save_failures
        .load(std::sync::atomic::Ordering::SeqCst);
    let deadline = Instant::now() + Duration::from_secs(10);
    *quit = QuitProgress::Pending;
    let state = Arc::clone(&state);
    let app = app.clone();
    drop(quit);
    // Admission can be validating files or changing engines. Leave the native
    // event loop available while the quit request takes a consistent snapshot.
    thread::spawn(move || resolve_quit(app, state, failures, deadline));
    false
}

fn resolve_quit(app: tauri::AppHandle, state: Arc<AppState>, failures: u64, deadline: Instant) {
    loop {
        let Ok(scheduler) = lock(&state.scheduler) else {
            finish_quit(&app, &state, false);
            return;
        };
        let Ok((saving, running, save_failures)) = quit_work(&state) else {
            drop(scheduler);
            finish_quit(&app, &state, false);
            return;
        };
        let action = write_exit_decision(
            ExitIntent::Quit,
            saving,
            running,
            false,
            failures != save_failures,
        );
        if action == ExitAction::Allow {
            if let Ok(mut quit) = lock(&state.quit) {
                *quit = QuitProgress::Approved;
            }
            app.exit(0);
            return;
        }
        drop(scheduler);
        match action {
            ExitAction::Prompt => prompt_for_quit(app, state, false),
            ExitAction::KeepOpen => finish_quit(&app, &state, false),
            ExitAction::Wait if Instant::now() >= deadline => prompt_for_quit(app, state, true),
            ExitAction::Wait => {
                thread::sleep(Duration::from_millis(25));
                continue;
            }
            ExitAction::Hide | ExitAction::Allow => unreachable!(),
        }
        return;
    }
}

fn quit_prompt_copy(
    saving: bool,
    strings: &crate::native_strings::NativeStrings,
) -> (String, String, String, String, String) {
    let title = strings
        .get(
            "native.dialog.quitTitle",
            "Quit before the run is finished?",
        )
        .to_owned();
    let (message, keep) = if saving {
        (
            strings
                .get(
                    "native.dialog.quitSavingMessage",
                    "A photo is still being saved. Quitting now may lose this result.",
                )
                .to_owned(),
            strings
                .get("native.dialog.keepSaving", "Keep saving")
                .to_owned(),
        )
    } else {
        (
            strings
                .get(
                    "native.dialog.quitRunningMessage",
                    "Quitting stops the unfinished work. Finished files are kept.",
                )
                .to_owned(),
            strings
                .get("native.dialog.keepRunning", "Keep running")
                .to_owned(),
        )
    };
    let quit = strings
        .get("native.dialog.quitAnyway", "Quit anyway")
        .to_owned();
    let cancel = strings.get("statusBar.action.cancel", "Cancel").to_owned();
    (title, message, keep, quit, cancel)
}

fn prompt_for_quit(app: tauri::AppHandle, state: Arc<AppState>, saving: bool) {
    use tauri_plugin_dialog::{
        DialogExt, MessageDialogButtons, MessageDialogKind, MessageDialogResult,
    };

    let strings = state.native_strings_snapshot();
    let (title, message, keep, quit, cancel) = quit_prompt_copy(saving, &strings);
    // The first native button is the default. Closing the dialog also keeps the app open.
    let prompt_app = app.clone();
    let _ = app.run_on_main_thread(move || {
        let mut dialog = prompt_app
            .dialog()
            .message(message)
            .title(title)
            .kind(MessageDialogKind::Warning)
            .buttons(MessageDialogButtons::YesNoCancelCustom(
                keep,
                quit.clone(),
                cancel,
            ));
        if let Some(window) = prompt_app.get_webview_window("main") {
            let _ = window.show();
            dialog = dialog.parent(&window);
        }
        dialog.show_with_result(move |answer| {
            let intent = if answer == MessageDialogResult::Custom(quit) {
                ExitIntent::Quit
            } else {
                ExitIntent::KeepRunning
            };
            let approved =
                write_exit_decision(intent, false, false, false, false) == ExitAction::Allow;
            finish_quit(&prompt_app, &state, approved);
        });
    });
}

fn finish_quit(app: &tauri::AppHandle, state: &Arc<AppState>, approved: bool) {
    if approved {
        if let Ok(_scheduler) = lock(&state.scheduler) {
            if let Err(error) =
                lock(&state.database).and_then(|db| db.cancel_queued_jobs_except(&[]))
            {
                eprintln!("LocalSR could not cancel waiting jobs before exiting: {error}");
            }
        }
    }
    let Ok(mut quit) = lock(&state.quit) else {
        return;
    };
    *quit = if approved {
        QuitProgress::Approved
    } else {
        QuitProgress::Idle
    };
    drop(quit);
    if approved {
        app.exit(0);
    } else if let Err(error) = worker::dispatch_next(state, app) {
        eprintln!("LocalSR could not resume its queue: {error}");
    }
}

/// Keep the main window available until its quit request resolves. On macOS
/// Close hides the window and leaves the queue running.
fn handle_window_close(window: &tauri::Window, event: &tauri::WindowEvent) {
    if let tauri::WindowEvent::CloseRequested { api, .. } = event {
        if window.label() == "main" {
            api.prevent_close();
            if write_exit_decision(ExitIntent::Close, false, false, false, false)
                == ExitAction::Hide
            {
                let _ = window.hide();
            } else {
                window.app_handle().exit(0);
            }
        }
    }
}

pub(crate) fn focus_main_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
    #[cfg(target_os = "macos")]
    macos_window::recover_or_repaint_main_webview(app);
}

fn start_smoke_monitor(app: tauri::AppHandle, state: Arc<AppState>) {
    thread::spawn(move || {
        let mut exit_code = 1;
        let mut worker_status = "timeout".to_owned();
        let mut status_title = "Engine did not become ready".to_owned();
        let mut status_detail =
            "The packaged worker did not answer before the smoke-test timeout.".to_owned();
        // A freshly installed worker can need appreciably longer on cold,
        // CPU-only CI hosts while the dynamic libraries are first loaded.
        for _ in 0..720 {
            thread::sleep(Duration::from_millis(250));
            let Ok(runtime) = state.runtime.lock() else {
                break;
            };
            worker_status = runtime.worker.clone();
            status_title = runtime.status_title.clone();
            status_detail = runtime.status_detail.clone();
            if let Some(code) = smoke_terminal_exit_code(&runtime.worker) {
                exit_code = code;
                break;
            }
        }
        if let Some(report_path) = env::var_os("LOCALSR_SMOKE_REPORT") {
            let report = serde_json::json!({
                "app": "LocalSR",
                "version": env!("CARGO_PKG_VERSION"),
                "platform": env::consts::OS,
                "architecture": env::consts::ARCH,
                "worker": worker_status,
                "passed": exit_code == 0,
                "status_title": status_title,
                "status_detail": status_detail,
            });
            let _ = headless_smoke::write_report(Path::new(&report_path), &report);
        }
        app.exit(exit_code);
    });
}

fn smoke_terminal_exit_code(worker_status: &str) -> Option<i32> {
    match worker_status {
        "ready" => Some(0),
        "failed" => Some(1),
        // `unavailable` is recoverable: the worker supervisor changes to this
        // state before its bounded restart. A package smoke test must exercise
        // that recovery path instead of terminating the host first.
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lifecycle_quit_waits_for_the_rename_then_allows_exit() {
        assert_eq!(
            write_exit_decision(ExitIntent::Quit, true, false, false, false),
            ExitAction::Wait
        );
        assert_eq!(
            write_exit_decision(ExitIntent::Quit, false, false, false, false),
            ExitAction::Allow
        );
    }

    #[test]
    fn lifecycle_quit_prompts_for_work_and_repeated_quit_keeps_one_request() {
        assert_eq!(
            write_exit_decision(ExitIntent::Quit, false, true, false, false),
            ExitAction::Prompt
        );
        assert_eq!(
            write_exit_decision(ExitIntent::Quit, true, false, true, false),
            ExitAction::KeepOpen
        );
    }

    #[test]
    fn lifecycle_declining_a_prompt_keeps_the_window_open() {
        assert_eq!(
            write_exit_decision(ExitIntent::KeepRunning, true, true, true, false),
            ExitAction::KeepOpen
        );
    }

    #[test]
    fn lifecycle_failed_save_keeps_the_window_open() {
        assert_eq!(
            write_exit_decision(ExitIntent::Quit, false, false, false, true),
            ExitAction::KeepOpen
        );
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn lifecycle_macos_close_hides_and_quit_still_waits() {
        assert_eq!(
            write_exit_decision(ExitIntent::Close, true, false, false, false),
            ExitAction::Hide
        );
        assert_eq!(
            write_exit_decision(ExitIntent::Quit, true, false, false, false),
            ExitAction::Wait
        );
    }

    #[cfg(any(target_os = "windows", target_os = "linux"))]
    #[test]
    fn lifecycle_windows_linux_close_waits_and_honors_failure() {
        assert_eq!(
            write_exit_decision(ExitIntent::Close, true, false, false, false),
            ExitAction::Wait
        );
        assert_eq!(
            write_exit_decision(ExitIntent::Close, false, false, false, true),
            ExitAction::KeepOpen
        );
    }

    #[test]
    fn launch_requests_are_read_off_the_calling_thread_one_after_another() {
        let (sender, receiver) = std::sync::mpsc::channel();
        let caller = thread::current().id();
        for index in 0..20 {
            let sender = sender.clone();
            on_launch_thread(move || {
                sender.send((index, thread::current().id())).unwrap();
            });
        }
        let ran: Vec<_> = (0..20)
            .map(|_| receiver.recv_timeout(Duration::from_secs(10)).unwrap())
            .collect();
        assert_eq!(
            ran.iter().map(|(index, _)| *index).collect::<Vec<_>>(),
            (0..20).collect::<Vec<_>>()
        );
        assert!(ran.iter().all(|(_, thread)| *thread != caller));
    }

    #[test]
    fn forwarded_single_instance_arguments_skip_the_executable() {
        let parsed = parse_forwarded_arguments(
            vec![
                "/Applications/LocalSR".into(),
                "--preset".into(),
                "best".into(),
                "image.png".into(),
            ],
            "/incoming",
            &LaunchPolicy::default(),
        );
        assert_eq!(parsed.intent.preset.as_deref(), Some("best"));
        assert_eq!(
            parsed.intent.files,
            vec![Path::new("/incoming")
                .join("image.png")
                .to_string_lossy()
                .into_owned()]
        );
    }

    #[test]
    fn forwarded_single_instance_arguments_reject_lossy_utf8_cwd() {
        let parsed = parse_forwarded_arguments(
            vec!["/Applications/LocalSR".into(), "image.png".into()],
            "/incoming/\u{FFFD}dir",
            &LaunchPolicy::default(),
        );
        assert!(parsed.intent.is_empty());
        assert!(parsed.requests.is_empty());
    }

    #[test]
    fn smoke_monitor_waits_for_recoverable_worker_restart() {
        assert_eq!(smoke_terminal_exit_code("starting"), None);
        assert_eq!(smoke_terminal_exit_code("unavailable"), None);
        assert_eq!(smoke_terminal_exit_code("ready"), Some(0));
        assert_eq!(smoke_terminal_exit_code("failed"), Some(1));
    }

    #[test]
    fn quit_prompt_copy_uses_localized_native_strings_with_english_fallback() {
        let default_copy =
            quit_prompt_copy(false, &crate::native_strings::NativeStrings::default());
        assert_eq!(default_copy.0, "Quit before the run is finished?");
        assert_eq!(
            default_copy.1,
            "Quitting stops the unfinished work. Finished files are kept."
        );
        assert_eq!(default_copy.2, "Keep running");
        assert_eq!(default_copy.3, "Quit anyway");
        assert_eq!(default_copy.4, "Cancel");

        let de = crate::native_strings::NativeStrings::from_pairs(&[
            ("native.dialog.quitTitle", "Vor dem Abschluss beenden?"),
            (
                "native.dialog.quitSavingMessage",
                "Ein Foto wird noch gespeichert.",
            ),
            ("native.dialog.keepSaving", "Weiter speichern"),
            ("native.dialog.quitAnyway", "Trotzdem beenden"),
            ("statusBar.action.cancel", "Abbrechen"),
        ]);
        let saving_copy = quit_prompt_copy(true, &de);
        assert_eq!(saving_copy.0, "Vor dem Abschluss beenden?");
        assert_eq!(saving_copy.1, "Ein Foto wird noch gespeichert.");
        assert_eq!(saving_copy.2, "Weiter speichern");
        assert_eq!(saving_copy.3, "Trotzdem beenden");
        assert_eq!(saving_copy.4, "Abbrechen");
    }

    #[test]
    fn macos_single_instance_ownership_check_skips_foreign_or_non_socket_paths() {
        assert_eq!(
            macos_single_instance_socket_path("com.localsr.desktop-next"),
            PathBuf::from("/tmp/com_localsr_desktop_next_si.sock")
        );
        let own_socket = SingleInstancePathEntry {
            is_socket: true,
            uid: 501,
        };
        let foreign_socket = SingleInstancePathEntry {
            is_socket: true,
            uid: 502,
        };
        let own_file = SingleInstancePathEntry {
            is_socket: false,
            uid: 501,
        };
        let foreign_file = SingleInstancePathEntry {
            is_socket: false,
            uid: 502,
        };
        assert!(allow_macos_single_instance(None, 501));
        assert!(allow_macos_single_instance(Some(own_socket), 501));
        assert!(!allow_macos_single_instance(Some(foreign_socket), 501));
        assert!(!allow_macos_single_instance(Some(own_file), 501));
        assert!(!allow_macos_single_instance(Some(foreign_file), 501));
    }

    #[test]
    fn devdiag_webview2_browser_args_require_opt_in_and_preserve_wry_defaults() {
        for off in [None, Some(""), Some("0"), Some("true"), Some("yes")] {
            assert_eq!(
                resolve_devdiag_webview2_browser_args(
                    off,
                    None,
                    Some("--remote-debugging-port=9222"),
                ),
                None,
                "must stay disabled for LOCALSR_DEVDIAG={off:?}"
            );
        }
        assert_eq!(
            resolve_devdiag_webview2_browser_args(Some("1"), None, None),
            None
        );
        assert_eq!(
            resolve_devdiag_webview2_browser_args(Some("1"), None, Some("   ")),
            None
        );
        assert_eq!(
            resolve_devdiag_webview2_browser_args(
                Some("1"),
                None,
                Some(" --remote-debugging-port=0 "),
            ),
            Some(format!(
                "{WRY_DEFAULT_WEBVIEW2_BROWSER_ARGS} --remote-debugging-port=0"
            ))
        );
        assert_eq!(
            resolve_devdiag_webview2_browser_args(
                Some("1"),
                Some("--existing-flag"),
                Some("--remote-debugging-port=9222"),
            ),
            Some("--existing-flag --remote-debugging-port=9222".to_string())
        );
    }

    #[test]
    fn compiled_config_never_sets_remote_debugging_port_and_release_ignores_env() {
        let mut context = compiled_context();
        for window in &context.config().app.windows {
            assert_eq!(window.additional_browser_args, None);
        }
        #[cfg(not(feature = "devdiag"))]
        {
            apply_devdiag_webview2_browser_args(
                &mut context.config_mut().app.windows,
                Some("1"),
                Some("--remote-debugging-port=9222"),
            );
            for window in &context.config().app.windows {
                assert_eq!(window.additional_browser_args, None);
            }
        }
        #[cfg(all(target_os = "windows", feature = "devdiag"))]
        {
            apply_devdiag_webview2_browser_args(
                &mut context.config_mut().app.windows,
                None,
                Some("--remote-debugging-port=9222"),
            );
            for window in &context.config().app.windows {
                assert_eq!(window.additional_browser_args, None);
            }
            apply_devdiag_webview2_browser_args(
                &mut context.config_mut().app.windows,
                Some("1"),
                Some("--remote-debugging-port=0"),
            );
            assert!(context.config().app.windows.iter().all(|window| {
                window.additional_browser_args.as_deref()
                    == Some(&format!(
                        "{WRY_DEFAULT_WEBVIEW2_BROWSER_ARGS} --remote-debugging-port=0"
                    ))
            }));
        }
    }
}
