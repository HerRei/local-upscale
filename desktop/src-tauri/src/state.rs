use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering},
        Arc, Mutex, MutexGuard, Weak,
    },
};

use tauri::{AppHandle, Emitter};

use crate::{
    catalog::{load_catalog_in, refresh_install_state_in},
    database::Database,
    error::{AppError, AppResult},
    launch::LaunchIntent,
    paths::AppPaths,
    settings,
    types::{
        AppSnapshot, BenchmarkResult, CapabilityInfo, CatalogManifest, EngineInfo, Recipe,
        RuntimeStatus, UiSettings, APP_VERSION, PROTOCOL_VERSION,
    },
};

/// The host feature the window reads from `engine.features`: a photo's paint for the area of any
/// step that takes a mask. Listed only when the engine can run it
/// (`commands::STEP_AREAS_ENGINE_FEATURE`).
pub(crate) const HOST_STEP_AREAS_FEATURE: &str = "step_areas";
/// The host feature the window reads from `engine.features`: Text mask strokes and edit mask.
pub(crate) const HOST_TEXT_MASK_FEATURE: &str = "text_mask";
/// The host feature the window reads from `engine.features`: Remove objects' Find date stamps / text (C13).
pub(crate) const HOST_REMOVE_FIND_FEATURE: &str = "remove_find";

pub struct WorkerControl {
    /// Serializes worker launch and publication or rollback of an engine.
    pub engine_files: Mutex<()>,
    /// The command the current worker run was verified and started with.
    pub(crate) verified_run: Mutex<Option<crate::worker::VerifiedRun>>,
    pub cancellation: Mutex<crate::cancellation::Cancellation>,
    pub sender: Mutex<Option<std::sync::mpsc::Sender<String>>>,
    pub generation: AtomicU64,
    pub pid: AtomicU32,
    /// Starts in a row after which the engine stopped by itself, before it ran long
    /// enough or finished a job.
    pub restart_count: AtomicU32,
    /// Whether the running engine has finished a job; with a long run it shows the
    /// engine works, so its stopping later is not a failing start.
    pub finished_job: AtomicBool,
    pub shutting_down: AtomicBool,
    /// True when application exit or an app update (not an engine switch) initiated shutdown.
    pub(crate) app_shutting_down: AtomicBool,
    /// True while an engine switch owns `shutting_down`.
    pub(crate) switch_shutdown: AtomicBool,
    pub(crate) result_preview_fresh: AtomicBool,
    pub(crate) source_preview_fresh: AtomicBool,
    pub(crate) source_preview_data_url: Mutex<String>,
    pub save_failures: AtomicU64,
    /// The engine run (its `generation`) LocalSR asked to exit: to quit, to switch
    /// engines, for a new model folder. 0 for none.
    pub exit_requested: AtomicU64,
    /// The process ID of an engine that ended on its own with a failure, for its
    /// replacement: the engine then knows which GPU step crashed it.
    pub crashed_engine: AtomicU32,
    /// The process ID of an engine the host terminated after it hung in a GPU driver call.
    pub hung_engine: AtomicU32,
    /// The queue was stopped because the disk is full; it ends when the next job is sent.
    /// One stop covers every failure that follows it.
    pub disk_stop: AtomicBool,
    pub using_installed_engine: AtomicBool,
    pub failed_engines: Mutex<HashSet<String>>,
    pub use_bundled_fallback: AtomicBool,
    /// The last start ran nothing because an installed engine waits for its signed file
    /// list; the engine starts once the list is kept (`worker::start_after_file_list`).
    pub awaiting_file_list: AtomicBool,
    pub engine_ready_seen: AtomicBool,
    pub queue_paused: AtomicBool,
    /// Job IDs that belong to the current queue/batch run, used to summarize failures when the run ends.
    pub run_job_ids: Mutex<Vec<String>>,
    /// Model IDs from stage_started, paired with stage_completed by job and index.
    pub timed_stages: Mutex<HashMap<String, HashMap<u64, String>>>,
    /// The settings the last prepare_request was made for and when, so adding many photos
    /// asks once (`commands::prepare_next_photo_job`).
    pub last_prepare: Mutex<Option<(serde_json::Value, std::time::Instant)>>,
    /// Models currently loaded/prepared in the running worker `(model_id, device, precision,
    /// neural_engine)` so `estimate::for_jobs` omits cold-load overhead when already warm.
    pub warm_models: Mutex<HashSet<(String, String, String, bool)>>,
    /// Models currently running post-download one-time preparation (`model_id -> (progress, message)`).
    pub preparing_models: Mutex<HashMap<String, (f64, String)>>,
}

impl Default for WorkerControl {
    fn default() -> Self {
        Self {
            engine_files: Mutex::new(()),
            verified_run: Mutex::new(None),
            cancellation: Mutex::new(crate::cancellation::Cancellation::default()),
            sender: Mutex::new(None),
            generation: AtomicU64::new(0),
            pid: AtomicU32::new(0),
            restart_count: AtomicU32::new(0),
            finished_job: AtomicBool::new(false),
            shutting_down: AtomicBool::new(false),
            app_shutting_down: AtomicBool::new(false),
            switch_shutdown: AtomicBool::new(false),
            result_preview_fresh: AtomicBool::new(false),
            source_preview_fresh: AtomicBool::new(false),
            source_preview_data_url: Mutex::new(String::new()),
            save_failures: AtomicU64::new(0),
            exit_requested: AtomicU64::new(0),
            crashed_engine: AtomicU32::new(0),
            hung_engine: AtomicU32::new(0),
            disk_stop: AtomicBool::new(false),
            using_installed_engine: AtomicBool::new(false),
            failed_engines: Mutex::new(HashSet::new()),
            use_bundled_fallback: AtomicBool::new(false),
            awaiting_file_list: AtomicBool::new(false),
            engine_ready_seen: AtomicBool::new(false),
            queue_paused: AtomicBool::new(false),
            run_job_ids: Mutex::new(Vec::new()),
            timed_stages: Mutex::new(HashMap::new()),
            last_prepare: Mutex::new(None),
            warm_models: Mutex::new(HashSet::new()),
            preparing_models: Mutex::new(HashMap::new()),
        }
    }
}

/// RAII guard that releases `AppState::file_dialog_open` when the native file picker closes.
pub(crate) struct FileDialogGuard<'a>(&'a AtomicBool);

impl Drop for FileDialogGuard<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

pub struct AppState {
    pub video_preview: crate::video_preview::VideoPreviewControl,
    pub updates: crate::updates::UpdateControl,
    pub engines: crate::engine_manager::EngineControl,
    #[cfg(any(target_os = "linux", target_os = "macos"))]
    pub media_server: Mutex<Option<crate::media_server::MediaServer>>,
    pub paths: AppPaths,
    pub frontend_error_recorded: AtomicBool,
    pub database: Mutex<Database>,
    pub catalog: Mutex<CatalogManifest>,
    pub settings: Mutex<UiSettings>,
    pub recipes: Mutex<Vec<Recipe>>,
    pub capabilities: Mutex<CapabilityInfo>,
    pub engine: Mutex<Option<EngineInfo>>,
    pub runtime: Mutex<RuntimeStatus>,
    pub latest_benchmark: Mutex<Option<BenchmarkResult>>,
    /// The native editing executable for the current engine, or empty.
    pub edit_runtime: Mutex<String>,
    /// Session-only reference images attached to the Edit composer.
    pub edit_references: Mutex<Vec<crate::editing::StoredEditReference>>,
    /// Session-only user LoRA adapters attached to the Edit panel.
    pub edit_user_loras: Mutex<Vec<crate::editing::StoredEditUserLora>>,
    pub reference_copies: crate::reference_copies::ReferenceCopies,
    pub bundled_engine_path: Mutex<Option<PathBuf>>,
    pub worker: WorkerControl,
    pub scheduler: Mutex<()>,
    pub(crate) quit: Mutex<crate::QuitProgress>,
    pub(crate) photo_timings: Option<Mutex<crate::run_report::PhotoTimings>>,
    // One writer of the settings file at a time, from taking the copy to writing it, so an
    // older copy can never land after a newer one.
    pub settings_io: Mutex<()>,
    pub downloads: Mutex<HashMap<String, crate::downloads::DownloadEntry>>,
    pub download_semaphore: Arc<tokio::sync::Semaphore>,
    pub download_sequence: AtomicU64,
    pub download_file_locks: Mutex<HashMap<PathBuf, Weak<tokio::sync::Mutex<()>>>>,
    pub launch_intents: Mutex<Vec<LaunchIntent>>,
    /// The output folders that launches asked for (`run_report.rs`).
    pub run_outputs: crate::run_report::RunOutputs,
    /// The jobs each launch's own start admitted (`run_report.rs`).
    pub run_jobs: crate::run_report::RunJobs,
    /// Candidate photo lists from unsigned `.localsr-run` files waiting for explicit user approval
    /// before any filesystem metadata check, grant, or media probe occurs.
    pub pending_untrusted_requests: Mutex<HashMap<String, (Vec<String>, std::time::Instant)>>,
    pub edit_previews: Mutex<HashMap<String, tokio::sync::oneshot::Sender<serde_json::Value>>>,
    /// Filesystem identities pinned when launch/unsigned-request photos were verified at admission,
    /// forwarded to media probing and jobs so an in-place swap before probing or starting is refused.
    pub verified_media_identities: Mutex<HashMap<String, crate::verified_dir::FileIdentity>>,
    /// Set when no settings file existed at launch: the first device report
    /// then replaces the CPU default with the computer's GPU.
    pub choose_device: AtomicBool,
    /// What the user has to be told once at start-up, for example that a damaged
    /// queue file was moved aside. Shown and emptied by `take_startup_notices`.
    startup_notices: Mutex<Vec<String>>,
    /// The programs the user's choices and the host's own searches have named.
    pub programs: crate::programs::GrantedPrograms,
    /// The editing runtimes the user picked in the host's own file dialog.
    pub edit_programs: crate::programs::GrantedPrograms,
    /// The media files, output folders, custom models, and export destinations granted by the host.
    pub grants: crate::grants::GrantRegistry,
    pub moving_models: AtomicBool,
    /// Cached result of Windows DXGI GPU probing so `snapshot()` enumerates at most once.
    gpu_download_notice_cache: Mutex<Option<Option<String>>>,
    pub tray_state: Mutex<Option<crate::tray::TraySnapshot>>,
    /// Low priority chosen in Advanced for the work of this session; the saved setting
    /// is only the default. None follows the default.
    pub run_low_priority: Mutex<Option<bool>>,
    /// Why Start left a file out, by media id; in memory, replaced by the next Start that
    /// names the file (`MediaItem::skip_reason`).
    pub skip_reasons: Mutex<HashMap<String, String>>,
    pub stay_awake: crate::stay_awake::StayAwake,
    /// What happened to the preview's full-resolution crops, for a problem report.
    pub crop_trace: crate::crop_trace::CropTrace,
    /// What the host knows about each preview patch slot beyond the snapshot.
    pub patch: Mutex<crate::patch_preview::PatchBook>,
    /// Suggestions' checks, findings and what `Use` applied; in memory only.
    pub autopilot: Mutex<crate::autopilot::AutopilotBook>,
    /// The library's requests for the engine's measured speeds that wait for an answer.
    pub model_speeds: crate::model_speeds::SpeedsBook,
    /// Weight-free photo bundle memory plan previews waiting for the worker.
    pub photo_plan: crate::photo_plan::PhotoPlanBook,
    pub scan_checks: crate::scan_check::ScanBook,
    /// The searches for dust and scratches waiting for the engine (found_marks.rs).
    pub found_marks: crate::found_marks::FoundBook,
    /// The text line searches waiting for the engine (text_detect.rs).
    pub text_detect: crate::found_marks::FoundBook,
    /// The date-stamp and text searches waiting for the engine (stamps_find.rs, C13).
    pub stamps_find: crate::found_marks::FoundBook,
    /// Low-resolution playback proxy state for image sequences (sequence_proxy.rs, C16).
    pub sequence_proxies: Mutex<crate::sequence_proxy::SequenceProxyBook>,
    /// Guards native file/folder pickers against concurrent duplicate GTK dialogs (080-list.md:79).
    pub file_dialog_open: AtomicBool,
    /// A portable copy's Save to folder that is not on this computer: the default folder
    /// stands in for it until LocalSR quits, and the settings file keeps it.
    output_fallback: Option<crate::portable_copy::OutputFallback>,
    /// The last copy saved through Save as, for `reveal_saved_copy` during this session.
    pub last_saved_copy: Mutex<Option<PathBuf>>,
    /// The recent revisions of the window's state (`get_snapshot_changes`).
    pub snapshot_ledger: Mutex<crate::snapshot_changes::SnapshotLedger>,
    /// Localized labels pushed by the frontend for native menus, tray, dialogs, and notifications.
    pub native_strings: Mutex<crate::native_strings::NativeStrings>,
    /// Whether the View menu currently labels the comparison sides as Reference / Showing Result.
    pub compare_reference_is_result: AtomicBool,
    pub compare_mode_active: AtomicBool,
}

impl AppState {
    pub(crate) fn from_paths(paths: AppPaths) -> AppResult<Self> {
        let mut notices = Vec::new();
        let version = crate::distribution::profile_version();
        // A portable copy's data folder moved into the zip of another version.
        let moved =
            paths.is_portable_copy() && crate::update_storage::from_other_version(&paths, &version);
        // The safety copy is a convenience: a full disk or a damaged queue must not keep
        // the app from starting. No update step depends on it.
        if let Err(error) = crate::update_storage::before_version(&paths, &version) {
            eprintln!("LocalSR could not copy its data before the new version: {error}");
            notices.push(format!(
                "LocalSR could not make its safety copy of your settings and queue ({error})."
            ));
        }
        if moved {
            crate::engine_manager::note_engine_after_move(
                &paths,
                &crate::updates::UpdateConfig::load(),
            );
        }
        // Step pictures belong to the run that made them; a crash may have left some.
        crate::step_results::empty_at_start(&paths.work_root);
        let (mut database, set_aside) = Database::open_or_set_aside(&paths.database)?;
        let worker = WorkerControl::default();
        for id in crate::cancellation::sweep_scratch(&database.take_interrupted_scratch(), &worker)
        {
            if let Err(error) = database.forget_scratch(&id) {
                eprintln!("LocalSR could not update a job's scratch record: {error}");
            }
        }
        if let Some(moved) = set_aside {
            notices.push(format!(
                "The queue and history file was damaged. LocalSR moved it to {} and started a new, empty queue. Your settings and models were not touched.",
                moved.display()
            ));
        }
        let first_run = !settings::has_existing_settings(&paths);
        if settings::is_future_schema(&paths) {
            notices.push("Your settings come from a newer LocalSR. This version uses defaults and will not save settings changes.".into());
        }
        let (mut settings, recipes, faces_notice) = settings::load_at_start(&paths);
        if let Some(notice) = faces_notice {
            let _ = settings::save(&paths, &settings, &recipes);
            notices.push(notice);
        }
        let output_fallback = crate::portable_copy::OutputFallback::apply(
            paths.portable_copy.as_ref(),
            &mut settings,
            &paths.default_output,
        );
        notices.extend(output_fallback.as_ref().map(|fallback| fallback.notice()));
        if let Err(error) = crate::preview_cache::sweep_unreferenced_at_start(
            &paths.preview_root,
            &database,
            &settings,
        ) {
            eprintln!("LocalSR could not clean unreferenced preview files: {error}");
        }
        crate::checkpoint_approvals::prepare_at_start(&paths, &settings.trusted_checkpoint_sha256);
        let output_overlaps_managed_models = !settings.output_directory.trim().is_empty()
            && Path::new(&settings.output_directory).starts_with(&paths.model_root);
        if !output_overlaps_managed_models {
            crate::catalog::sweep_stale_partials_in_managed_root(
                &paths.model_root,
                std::time::SystemTime::now(),
            );
        }
        let model_root = effective_model_root(&paths, &settings);
        let catalog = load_catalog_in(&model_root)?;
        let latest_benchmark = settings::load_benchmark(&paths);
        if let Err(error) = database.seed_speeds(&catalog, latest_benchmark.as_ref()) {
            eprintln!("LocalSR could not copy earlier speed measurements: {error}");
        }
        let programs = crate::programs::GrantedPrograms::default();
        programs.grant(&settings.external_ffmpeg_path);
        let media = database.list_media()?;
        let resumed_queued_jobs = u32::try_from(database.queued_job_count()?).unwrap_or(u32::MAX);
        let grants = crate::grants::GrantRegistry::new(&paths, &media, &settings, &recipes);
        // Older queues did not record whether a sequence was opened as a folder or a frame.
        // Resolve those records once while restoring their grants, never while making snapshots.
        let folders: Vec<_> = media
            .iter()
            .filter(|item| item.beside_folder.is_none())
            .filter_map(|item| {
                let source = Path::new(&item.path);
                let folder = if item.image_sequence {
                    let metadata = std::fs::metadata(source).ok()?;
                    if !metadata.is_file() && !metadata.is_dir() {
                        return None;
                    }
                    grants.beside_output_parent(source, true).ok()
                } else {
                    crate::grants::beside_parent(source, false).map(Path::to_path_buf)
                }?;
                Some((item.id.clone(), folder.to_str()?.to_owned()))
            })
            .collect();
        if let Err(error) = database.backfill_beside_folders(&folders) {
            eprintln!("LocalSR could not recover previous save folders: {error}");
        }
        let timing_stamps_enabled =
            std::env::var_os("LOCALSR_TIMING_STAMPS").as_deref() == Some(std::ffi::OsStr::new("1"));
        Ok(Self {
            video_preview: crate::video_preview::VideoPreviewControl::default(),
            updates: crate::updates::UpdateControl::default(),
            engines: crate::engine_manager::EngineControl::default(),
            #[cfg(any(target_os = "linux", target_os = "macos"))]
            media_server: Mutex::new(None),
            paths,
            frontend_error_recorded: AtomicBool::new(false),
            database: Mutex::new(database),
            catalog: Mutex::new(catalog),
            settings: Mutex::new(settings),
            recipes: Mutex::new(recipes),
            capabilities: Mutex::new(CapabilityInfo::detecting()),
            engine: Mutex::new(None),
            runtime: Mutex::new(RuntimeStatus {
                resumed_queued_jobs,
                timing_stamps_enabled,
                ..RuntimeStatus::default()
            }),
            latest_benchmark: Mutex::new(latest_benchmark),
            edit_runtime: Mutex::new(String::new()),
            edit_references: Mutex::new(Vec::new()),
            edit_user_loras: Mutex::new(Vec::new()),
            reference_copies: Default::default(),
            bundled_engine_path: Mutex::new(None),
            worker,
            scheduler: Mutex::new(()),
            quit: Mutex::default(),
            photo_timings: timing_stamps_enabled.then(Mutex::default),
            settings_io: Mutex::new(()),
            downloads: Mutex::new(HashMap::new()),
            download_semaphore: Arc::new(tokio::sync::Semaphore::new(
                crate::downloads::MAX_CONCURRENT_DOWNLOADS,
            )),
            download_sequence: AtomicU64::new(0),
            download_file_locks: Mutex::new(HashMap::new()),
            launch_intents: Mutex::new(Vec::new()),
            run_outputs: crate::run_report::RunOutputs::default(),
            run_jobs: crate::run_report::RunJobs::default(),
            pending_untrusted_requests: Mutex::new(HashMap::new()),
            edit_previews: Mutex::default(),
            verified_media_identities: Mutex::new(HashMap::new()),
            choose_device: AtomicBool::new(first_run),
            startup_notices: Mutex::new(notices),
            programs,
            edit_programs: crate::programs::GrantedPrograms::default(),
            grants,
            moving_models: AtomicBool::new(false),
            gpu_download_notice_cache: Mutex::new(None),
            tray_state: Mutex::new(None),
            run_low_priority: Mutex::new(None),
            skip_reasons: Mutex::new(HashMap::new()),
            stay_awake: crate::stay_awake::StayAwake::default(),
            crop_trace: crate::crop_trace::CropTrace::default(),
            patch: Mutex::new(crate::patch_preview::PatchBook::default()),
            autopilot: Mutex::new(crate::autopilot::AutopilotBook::default()),
            model_speeds: crate::model_speeds::SpeedsBook::default(),
            photo_plan: crate::photo_plan::PhotoPlanBook::default(),
            scan_checks: crate::scan_check::ScanBook::default(),
            found_marks: crate::found_marks::FoundBook::default(),
            text_detect: crate::found_marks::FoundBook::default(),
            stamps_find: crate::found_marks::FoundBook::default(),
            sequence_proxies: Mutex::new(crate::sequence_proxy::SequenceProxyBook::default()),
            file_dialog_open: AtomicBool::new(false),
            output_fallback,
            last_saved_copy: Mutex::new(None),
            snapshot_ledger: Mutex::new(crate::snapshot_changes::SnapshotLedger::default()),
            native_strings: Mutex::new(crate::native_strings::NativeStrings::default()),
            compare_reference_is_result: AtomicBool::new(false),
            compare_mode_active: AtomicBool::new(false),
        })
    }

    /// The start-up notices, once: a second call returns nothing.
    /// A notice to show once at start, beside the ones `AppState::new` found.
    pub fn add_startup_notice(&self, notice: String) {
        if let Ok(mut notices) = self.startup_notices.lock() {
            notices.push(notice);
        }
    }

    pub fn take_startup_notices(&self) -> Vec<String> {
        self.startup_notices
            .lock()
            .map(|mut notices| std::mem::take(&mut *notices))
            .unwrap_or_default()
    }

    pub fn native_strings_snapshot(&self) -> crate::native_strings::NativeStrings {
        self.native_strings
            .lock()
            .map(|strings| strings.clone())
            .unwrap_or_default()
    }

    /// Acquires the single-dialog guard for native file/folder pickers so rapid clicks on Linux
    /// (GTK) cannot stack duplicate modal dialogs (080-list.md:79).
    pub(crate) fn try_acquire_file_dialog(&self) -> Option<FileDialogGuard<'_>> {
        self.file_dialog_open
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .ok()
            .map(|_| FileDialogGuard(&self.file_dialog_open))
    }

    pub(crate) fn edit_reference_preview_urls(&self) -> Vec<String> {
        self.edit_references
            .lock()
            .map(|refs| {
                refs.iter()
                    .map(|entry| entry.preview_data_url.clone())
                    .filter(|url| !url.is_empty())
                    .collect()
            })
            .unwrap_or_default()
    }

    pub(crate) fn active_extra_preview_urls(&self) -> Vec<String> {
        let mut urls = self.edit_reference_preview_urls();
        if let Ok(source_url) = self.worker.source_preview_data_url.lock() {
            if !source_url.is_empty() {
                urls.push(source_url.clone());
            }
        }
        urls
    }

    pub(crate) fn take_source_preview_url(&self) -> Option<String> {
        self.worker
            .source_preview_fresh
            .store(false, std::sync::atomic::Ordering::SeqCst);
        self.worker
            .source_preview_data_url
            .lock()
            .ok()
            .map(|mut url| std::mem::take(&mut *url))
            .filter(|url| !url.is_empty())
    }

    pub fn snapshot(&self) -> AppResult<AppSnapshot> {
        // Keep every guard in a short, explicit scope. In particular, do not
        // lock `database` twice inside one struct literal: Rust extends those
        // temporary guards to the end of the statement and a non-reentrant
        // mutex would deadlock the first frontend bootstrap.
        self.reconcile_catalog_on_disk()?;
        let catalog = lock(&self.catalog)?.clone();
        let (mut media, mut jobs, runtime, queue_summary, queued_models) = {
            let database = lock(&self.database)?;
            let mut runtime = lock(&self.runtime)?;
            crate::compare::refresh(&database, &mut runtime.compare)?;
            let mut snapshot_runtime = runtime.clone();
            snapshot_runtime.active_ask_output_directory = database
                .active_run_destination()?
                .1
                .map(|directory| directory.to_string_lossy().into_owned());
            snapshot_runtime.output_fallbacks = database.output_fallback_notes();
            (
                database.list_media()?,
                database.list_jobs()?,
                snapshot_runtime,
                database.queue_summary()?,
                database.queued_model_ids()?,
            )
        };
        let mut runtime = runtime;
        runtime.queue_summary = queue_summary;
        // The library keeps a model a running or waiting job names (C32).
        runtime.models_in_queue = queued_models
            .into_iter()
            .filter(|id| crate::results::catalog_label(&catalog, id).is_some())
            .collect();
        {
            let reasons = lock(&self.skip_reasons)?;
            let proxies = lock(&self.sequence_proxies)?;
            let mut latest = HashMap::new();
            for job in &jobs {
                latest.entry(&job.media_id).or_insert(job);
            }
            for item in &mut media {
                item.proxy = proxies.status_for(&item.id);
                item.skip_reason = reasons.get(&item.id).cloned().or_else(|| {
                    let job = latest.get(&item.id)?;
                    if !matches!(job.status.as_str(), "cancelled" | "failed") {
                        return None;
                    }
                    crate::cancellation::SkipReason::from_sentence(&job.error)
                        .map(|reason| reason.sentence().to_owned())
                });
            }
        }
        let patching = lock(&self.engine)?
            .as_ref()
            .is_some_and(|engine| engine.features.iter().any(|f| f == "patch_preview"));
        if patching && runtime.patches.is_none() {
            runtime.patches = Some(crate::types::Patches::default());
        }
        runtime.cancel_grace_seconds = crate::cancellation::CANCEL_GRACE.as_secs();
        // The queue row says which model runs ("Running SwinIR · 2 queued").
        for job in &mut jobs {
            if let Some(label) = crate::results::catalog_label(&catalog, &job.model_id) {
                job.model_name = Some(label.clone());
                job.model_label = label;
            }
        }
        let settings = lock(&self.settings)?.clone();
        let recipes = lock(&self.recipes)?.clone();
        let capabilities = lock(&self.capabilities)?.clone();
        let engine = lock(&self.engine)?.clone();
        // Live ×2 (Labs) is offered only on an engine that runs it while its switch is on, or once installed.
        let catalog = crate::catalog::catalog_for_window(catalog, &settings, engine.as_ref());
        crate::estimate::attach_queue_estimates(
            self,
            &catalog,
            &capabilities,
            engine.as_ref(),
            &mut jobs,
            &media,
        )?;
        let latest_benchmark = lock(&self.latest_benchmark)?.clone();
        let model_root = effective_model_root(&self.paths, &settings);
        let model_directory_missing =
            !settings.model_directory.trim().is_empty() && !model_root.is_dir();
        let shared_model_files = crate::shared_files::linked_files(
            &model_root,
            &crate::shared_files::known_files_in(&catalog),
        );
        let (edit_models, edit_addons, edit_step_models) =
            crate::editing::setup_entries_in(&model_root)?;
        let edit = crate::editing::EditSetup {
            models: crate::editing::on_this_computer(
                edit_models,
                &capabilities,
                engine
                    .as_ref()
                    .map_or(&[][..], |engine| &engine.features[..]),
            ),
            addons: edit_addons,
            step_models: edit_step_models,
            edit_kinds: crate::editing::bundled_edit_kinds()?.to_vec(),
            runtime_path: lock(&self.edit_runtime)?.clone(),
            custom_model: crate::editing::custom_edit_model(&settings.custom_edit_model),
            references: lock(&self.edit_references)?
                .iter()
                .map(crate::editing::StoredEditReference::to_public)
                .collect(),
            user_loras: lock(&self.edit_user_loras)?
                .iter()
                .map(crate::editing::StoredEditUserLora::to_public)
                .collect(),
        };
        // A portable copy does not offer to add itself to this account's menu; the
        // switch in Settings still can.
        let linux_menu_offer = !self.paths.is_portable_copy()
            && crate::integrations::offer_linux_menu(settings.linux_menu_prompt_dismissed);
        let linux_menu_installed = crate::integrations::linux_menu_installed();
        let linux_menu_available =
            crate::integrations::running_in_appimage() || linux_menu_installed;
        let engines = crate::engine_manager::snapshot_for(
            self,
            &crate::updates::UpdateConfig::load(),
            crate::gpu_notice::engine_recommendation_now().clone(),
        );
        // Suggestions for the selected photo, from the copies above; a job running or waiting
        // gets none.
        let busy = !runtime.active_job_id.is_empty()
            || !runtime.active_batch_job_ids.is_empty()
            || jobs.iter().any(|job| job.status == "queued");
        runtime.autopilot = crate::autopilot::status_for(
            self,
            &catalog,
            &settings,
            &capabilities,
            engine.as_ref(),
            &media,
            busy,
        );

        let gpu_download_notice = self.gpu_download_notice(&settings, &capabilities, &engines);

        // What the host itself does on top of the engine: a photo's paint for the area of a step
        // needs an engine that lets any step take a mask.
        let engine = engine.map(|mut engine| {
            if engine
                .features
                .iter()
                .any(|feature| feature == crate::commands::STEP_AREAS_ENGINE_FEATURE)
            {
                engine.features.push(HOST_STEP_AREAS_FEATURE.into());
            }
            if !engine
                .features
                .iter()
                .any(|feature| feature == HOST_TEXT_MASK_FEATURE)
            {
                engine.features.push(HOST_TEXT_MASK_FEATURE.into());
            }
            if engine.features.iter().any(|feature| {
                feature == crate::text_detect::FEATURE || feature == HOST_REMOVE_FIND_FEATURE
            }) && !engine
                .features
                .iter()
                .any(|feature| feature == HOST_REMOVE_FIND_FEATURE)
            {
                engine.features.push(HOST_REMOVE_FIND_FEATURE.into());
            }
            // Recover (Labs) is listed only while the user's switch in Settings › Labs is on.
            crate::catalog::engine_for_window(engine, &settings)
        });
        Ok(AppSnapshot {
            app_version: APP_VERSION.into(),
            protocol_version: PROTOCOL_VERSION,
            catalog,
            media,
            jobs,
            settings,
            recipes,
            capabilities,
            engine,
            runtime,
            latest_benchmark,
            edit,
            default_model_directory: self.paths.model_root.to_string_lossy().into_owned(),
            model_directory_missing,
            shared_model_files,
            gpu_download_notice,
            linux_menu_offer,
            linux_menu_installed,
            linux_menu_available,
            engines,
            portable: self.paths.portable_copy.as_ref().map(|copy| copy.info()),
            about: Some(crate::types::AboutInfo {
                version: APP_VERSION.into(),
                licence_line: crate::native_menu::ABOUT_LICENCE_LINE.into(),
                portable_line: self
                    .paths
                    .is_portable_copy()
                    .then(crate::portable_copy::about_line),
            }),
            build: Some(crate::types::BuildInfo::current()),
        })
    }

    pub fn model_root(&self) -> PathBuf {
        self.settings
            .lock()
            .map(|settings| effective_model_root(&self.paths, &settings))
            .unwrap_or_else(|_| self.paths.model_root.clone())
    }

    pub fn model_root_missing(&self) -> bool {
        self.settings
            .lock()
            .map(|settings| {
                !settings.model_directory.trim().is_empty()
                    && !Path::new(&settings.model_directory).is_dir()
            })
            .unwrap_or(false)
    }

    fn gpu_download_notice(
        &self,
        settings: &UiSettings,
        capabilities: &CapabilityInfo,
        engines: &crate::types::EngineManagerSnapshot,
    ) -> Option<String> {
        let settled = crate::gpu_notice::engine_recommendation_settled();
        resolve_gpu_download_notice(
            cfg!(windows),
            option_env!("LOCALSR_UPDATE_BACKEND").unwrap_or(""),
            settings.gpu_download_notice_dismissed,
            capabilities,
            &engines.active_backend,
            settled.unwrap_or(&engines.recommendation),
            settled,
            &self.gpu_download_notice_cache,
            || {
                crate::gpu_notice::download_notice_for_adapters(
                    &crate::gpu_notice::detect_dxgi_adapters(),
                )
            },
        )
    }

    pub(crate) fn resolve_portable_output_mode(
        &self,
        previous: &UiSettings,
        next: &mut UiSettings,
    ) {
        use crate::types::OutputLocation;
        let Some(fallback) = &self.output_fallback else {
            return;
        };
        let was_folder = previous.output_location.unwrap_or_default() == OutputLocation::Folder;
        let will_be_folder = next.output_location.unwrap_or_default() == OutputLocation::Folder;
        if was_folder && !will_be_folder && previous.output_directory == next.output_directory {
            fallback.restore(next);
        } else if !was_folder
            && will_be_folder
            && next.output_directory == fallback.stored
            && crate::portable_copy::output_folder_missing(&next.output_directory)
        {
            next.output_directory.clone_from(&fallback.session);
        }
    }

    pub fn persist_settings(&self) -> AppResult<()> {
        let _io = lock(&self.settings_io)?;
        self.write_settings()
    }

    /// Write the settings as they are now. The caller holds `settings_io`.
    pub fn write_settings(&self) -> AppResult<()> {
        let mut ui = lock(&self.settings)?.clone();
        if ui.output_location.unwrap_or_default() == crate::types::OutputLocation::Folder {
            if let Some(fallback) = &self.output_fallback {
                fallback.restore(&mut ui);
            }
        }
        let recipes = lock(&self.recipes)?.clone();
        settings::save(&self.paths, &ui, &recipes)
    }

    pub fn refresh_catalog(&self) -> AppResult<()> {
        let model_root = self.model_root();
        let mut catalog = lock(&self.catalog)?;
        refresh_install_state_in(&mut catalog, &model_root);
        Ok(())
    }

    pub fn reconcile_catalog_on_disk(&self) -> AppResult<()> {
        let model_root = self.model_root();
        let mut catalog = lock(&self.catalog)?;
        crate::catalog::reconcile_live_install_state_in(&mut catalog, &model_root);
        Ok(())
    }
}

pub(crate) fn effective_model_root(paths: &AppPaths, settings: &UiSettings) -> PathBuf {
    let custom = settings.model_directory.trim();
    if custom.is_empty() {
        paths.model_root.clone()
    } else {
        PathBuf::from(&settings.model_directory)
    }
}

#[allow(clippy::too_many_arguments)]
fn resolve_gpu_download_notice(
    is_windows: bool,
    update_backend: &str,
    dismissed: bool,
    capabilities: &CapabilityInfo,
    active_backend: &str,
    recommendation: &crate::types::EngineRecommendation,
    settled_recommendation: Option<&crate::types::EngineRecommendation>,
    cache: &Mutex<Option<Option<String>>>,
    detect_adapter_notice: impl FnOnce() -> Option<String>,
) -> Option<String> {
    if !crate::gpu_notice::should_show_windows_cpu_notice(
        is_windows,
        update_backend,
        active_backend,
        recommendation,
        capabilities,
        dismissed,
    ) {
        return None;
    }
    // Not remembered, and not shown, until the graphics card check has finished.
    let settled = settled_recommendation?;
    if crate::gpu_notice::backend_satisfies_recommendation(active_backend, settled) {
        return None;
    }
    let mut cached = cache.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(notice) = cached.as_ref() {
        return notice.clone();
    }
    let detected = settled
        .cuda_unavailable_reason
        .clone()
        .or_else(detect_adapter_notice);
    *cached = Some(detected.clone());
    detected
}

pub fn lock<T>(mutex: &Mutex<T>) -> AppResult<MutexGuard<'_, T>> {
    mutex
        .lock()
        .map_err(|_| AppError::Config("internal state lock was poisoned".into()))
}

pub fn emit_state_changed<R: tauri::Runtime>(app: &AppHandle<R>) {
    let _ = app.emit("state-changed", ());
    crate::tray::sync(app);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_scratch_of_a_job_a_stopped_host_left_running_is_removed_at_the_next_start() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let output = directory.path().join("out").join("clip.mp4");
        let scratch = directory
            .path()
            .join("out")
            .join(format!(".localsr-job-{}", uuid::Uuid::new_v4()));
        // Made by someone else beside the same output: never this profile's to delete.
        let stranger = directory
            .path()
            .join("out")
            .join(format!(".localsr-job-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&stranger).unwrap();
        std::fs::write(stranger.join("file"), b"not ours").unwrap();
        std::fs::create_dir_all(&scratch).unwrap();
        std::fs::write(scratch.join("frame"), b"partial").unwrap();
        {
            let state = AppState::from_paths(paths.clone()).unwrap();
            let database = state.database.lock().unwrap();
            database
                .insert_media("m", "/in/clip.mov", "clip", "video")
                .unwrap();
            let request = serde_json::json!({"type": "video_job_request",
                "data": {"output_video_path": output}});
            database.insert_job("j", "m", &request.to_string()).unwrap();
            database.set_job_status("j", "running").unwrap();
            database.record_scratch("j", &scratch).unwrap();
            // The host stops here without cleaning up.
            assert!(scratch.is_dir());
        }
        let state = AppState::from_paths(paths).unwrap();
        assert!(!scratch.exists());
        assert!(stranger.join("file").is_file());
        let jobs = state.database.lock().unwrap().list_jobs().unwrap();
        assert_eq!(jobs[0].status, "interrupted");
    }

    #[test]
    fn the_program_saved_by_an_earlier_run_is_known_at_start() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        let saved = UiSettings {
            external_ffmpeg_path: "/opt/tools/ffmpeg".into(),
            ..UiSettings::default()
        };
        crate::settings::save(&paths, &saved, &[]).unwrap();
        let state = AppState::from_paths(paths).unwrap();
        assert!(state.programs.check("/opt/tools/ffmpeg").is_ok());
        assert!(state.programs.check("/opt/tools/other").is_err());
    }

    fn paths_with_queue(directory: &std::path::Path, content: &[u8]) -> AppPaths {
        let paths = AppPaths::under(directory);
        std::fs::create_dir_all(&paths.next_root).unwrap();
        std::fs::write(&paths.database, content).unwrap();
        paths
    }

    #[test]
    fn the_snapshot_names_a_portable_copys_data_folder_and_is_null_for_an_installed_one() {
        let installed = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(installed.path())).unwrap();
        let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
        assert!(snapshot["portable"].is_null());
        let folder = tempfile::tempdir().unwrap();
        let paths = AppPaths::portable_under(folder.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        let snapshot = serde_json::to_value(state.snapshot().unwrap()).unwrap();
        let data = folder.path().join(crate::portable_copy::DATA_FOLDER);
        assert_eq!(
            snapshot["portable"]["data_directory"],
            data.to_string_lossy().as_ref()
        );
        assert_eq!(snapshot["portable"]["folder_name"], "LocalSR-Data");
        assert!(snapshot["portable"]["free_bytes"].as_u64().is_some());
        assert_eq!(
            snapshot["default_model_directory"],
            data.join("models").to_string_lossy().as_ref()
        );
        // Everything the profile wrote at start is inside the data folder.
        let outside: Vec<_> = std::fs::read_dir(folder.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(outside.len(), 2, "{outside:?}");
    }

    #[test]
    fn a_portable_copy_finds_its_chosen_folders_after_the_folder_moved() {
        let folder = tempfile::tempdir().unwrap();
        let paths = AppPaths::portable_under(folder.path());
        let data = folder.path().join(crate::portable_copy::DATA_FOLDER);
        let outside = tempfile::tempdir().unwrap();
        std::fs::create_dir_all(folder.path().join("Results")).unwrap();
        std::fs::create_dir_all(data.join("big models")).unwrap();
        let state = AppState::from_paths(paths.clone()).unwrap();
        {
            let mut settings = state.settings.lock().unwrap();
            settings.output_directory = folder.path().join("Results").to_string_lossy().into();
            settings.model_directory = data.join("big models").to_string_lossy().into();
        }
        state.persist_settings().unwrap();
        let file: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&paths.settings).unwrap()).unwrap();
        assert_eq!(file["ui"]["output_directory"], "../Results");
        assert_eq!(file["ui"]["model_directory"], "big models");
        // A folder outside the portable folder is kept in full.
        state.settings.lock().unwrap().output_directory = outside.path().to_string_lossy().into();
        state.persist_settings().unwrap();
        let file: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&paths.settings).unwrap()).unwrap();
        assert_eq!(
            file["ui"]["output_directory"],
            outside.path().to_string_lossy().as_ref()
        );
        state.settings.lock().unwrap().output_directory =
            folder.path().join("Results").to_string_lossy().into();
        state.persist_settings().unwrap();
        drop(state);

        // On another drive letter or mount: the same folders, where the copy is now.
        let elsewhere = tempfile::tempdir().unwrap();
        crate::portable_copy::copy_tree(folder.path(), elsewhere.path());
        let moved = AppPaths::portable_under(elsewhere.path());
        let state = AppState::from_paths(moved.clone()).unwrap();
        let settings = state.settings.lock().unwrap().clone();
        assert_eq!(
            Path::new(&settings.output_directory),
            elsewhere.path().join("Results")
        );
        let models = elsewhere
            .path()
            .join(crate::portable_copy::DATA_FOLDER)
            .join("big models");
        assert_eq!(Path::new(&settings.model_directory), models);
        assert_eq!(state.model_root(), models);
        assert!(!state.model_root_missing());
        assert!(state.take_startup_notices().is_empty());
    }

    #[test]
    fn a_save_to_folder_not_on_this_computer_gives_way_to_the_default_until_quit() {
        let folder = tempfile::tempdir().unwrap();
        let paths = AppPaths::portable_under(folder.path());
        let gone = folder.path().join("Users").join("anna").join("Desktop");
        let saved = UiSettings {
            output_directory: gone.to_string_lossy().into(),
            ..Default::default()
        };
        settings::save(&paths, &saved, &[]).unwrap();
        let state = AppState::from_paths(paths.clone()).unwrap();
        let default = paths.default_output.to_string_lossy().into_owned();
        assert_eq!(state.settings.lock().unwrap().output_directory, default);
        assert_eq!(
            state.take_startup_notices(),
            vec![format!(
                "Save to folder not found: {}. Until LocalSR quits, results are saved to {default}. \
                 Reconnect the drive or choose another folder.",
                gone.display()
            )]
        );
        // Saving another setting keeps the chosen folder for a computer that has it.
        state.settings.lock().unwrap().low_priority = true;
        state.persist_settings().unwrap();
        let (on_disk, _) = settings::load(&paths);
        assert!(on_disk.low_priority);
        assert_eq!(Path::new(&on_disk.output_directory), gone);
        // Choosing another folder replaces it.
        let chosen = tempfile::tempdir().unwrap();
        state.settings.lock().unwrap().output_directory = chosen.path().to_string_lossy().into();
        state.persist_settings().unwrap();
        assert_eq!(
            Path::new(&settings::load(&paths).0.output_directory),
            chosen.path()
        );

        // An installed copy keeps its folder as it is.
        let installed = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(installed.path());
        settings::save(&paths, &saved, &[]).unwrap();
        let state = AppState::from_paths(paths).unwrap();
        assert_eq!(
            Path::new(&state.settings.lock().unwrap().output_directory),
            gone
        );
        assert!(state.take_startup_notices().is_empty());
    }

    #[test]
    fn newer_settings_get_one_startup_notice() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        std::fs::create_dir_all(&paths.next_root).unwrap();
        std::fs::write(&paths.settings, r#"{"schema_version":3}"#).unwrap();
        let state = AppState::from_paths(paths).unwrap();
        let notices = state.take_startup_notices();
        assert_eq!(notices.len(), 1);
        assert!(notices[0].contains("newer LocalSR"));
        assert!(state.take_startup_notices().is_empty());
    }

    #[test]
    fn a_damaged_queue_does_not_keep_the_app_from_starting() {
        let directory = tempfile::tempdir().unwrap();
        let paths = paths_with_queue(directory.path(), b"not a database\n");
        std::fs::write(&paths.settings, r#"{"schema_version":2}"#).unwrap();
        let state = AppState::from_paths(paths.clone()).unwrap();
        assert!(state.snapshot().unwrap().media.is_empty());
        let notices = state.take_startup_notices();
        let moved = std::fs::read_dir(&paths.next_root)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .find(|path| path.to_string_lossy().contains("queue.damaged-"))
            .unwrap();
        assert_eq!(std::fs::read(&moved).unwrap(), b"not a database\n");
        assert!(notices
            .iter()
            .any(|notice| notice.contains(moved.to_str().unwrap())));
        assert!(state.take_startup_notices().is_empty());
        assert_eq!(
            std::fs::read_to_string(&paths.settings).unwrap(),
            r#"{"schema_version":2}"#
        );
    }

    #[test]
    fn a_failed_safety_copy_is_reported_and_does_not_keep_the_app_from_starting() {
        let directory = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(directory.path());
        std::fs::create_dir_all(&paths.next_root).unwrap();
        drop(crate::database::Database::open(&paths.database).unwrap());
        std::fs::write(paths.next_root.join("data-version.json"), "0.0.1").unwrap();
        std::fs::write(paths.next_root.join("backups"), b"a file, not a folder").unwrap();
        let state = AppState::from_paths(paths).unwrap();
        let notices = state.take_startup_notices();
        assert_eq!(notices.len(), 1);
        assert!(notices[0].contains("safety copy"));
    }

    #[test]
    fn old_sequence_destinations_are_recovered_once_and_unknown_sources_stay_unknown() {
        let directory = tempfile::tempdir().unwrap();
        let root = directory.path().canonicalize().unwrap();
        let paths = AppPaths::under(&root);
        let sequence = root.join("sequence.png");
        std::fs::create_dir(&sequence).unwrap();
        let frame = sequence.join("frame.png");
        std::fs::write(&frame, b"frame").unwrap();
        let missing = sequence.join("missing.png");
        let state = AppState::from_paths(paths.clone()).unwrap();
        {
            let database = state.database.lock().unwrap();
            for (id, path) in [
                ("folder", &sequence),
                ("frame", &frame),
                ("missing", &missing),
            ] {
                database
                    .insert_image_sequence(id, path.to_str().unwrap(), id, None, None)
                    .unwrap();
            }
        }
        drop(state);
        let state = AppState::from_paths(paths.clone()).unwrap();
        let items = state.snapshot().unwrap().media;
        for id in ["folder", "frame"] {
            assert_eq!(
                items
                    .iter()
                    .find(|item| item.id == id)
                    .unwrap()
                    .beside_folder
                    .as_deref(),
                root.to_str()
            );
        }
        assert!(items
            .iter()
            .find(|item| item.id == "missing")
            .unwrap()
            .beside_folder
            .is_none());
        drop(state);
        std::fs::remove_dir_all(&sequence).unwrap();
        let state = AppState::from_paths(paths).unwrap();
        let items = state.snapshot().unwrap().media;
        assert_eq!(
            items
                .iter()
                .find(|item| item.id == "frame")
                .unwrap()
                .beside_folder
                .as_deref(),
            root.to_str()
        );
    }

    #[test]
    fn snapshot_reads_media_and_jobs_without_relocking_database() {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();

        let snapshot = state.snapshot().unwrap();

        assert!(snapshot.media.is_empty());
        assert!(snapshot.jobs.is_empty());
        assert_eq!(snapshot.app_version, APP_VERSION);
    }

    #[test]
    fn snapshot_tells_how_long_a_cancelled_job_may_take_to_stop() {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
        assert_eq!(state.snapshot().unwrap().runtime.cancel_grace_seconds, 8);
    }

    fn median_ms(samples: &[f64]) -> (f64, f64, f64) {
        let mut sorted = samples.to_vec();
        sorted.sort_by(f64::total_cmp);
        let mid = sorted.len() / 2;
        let median = if sorted.len() % 2 == 1 {
            sorted[mid]
        } else {
            (sorted[mid - 1] + sorted[mid]) / 2.0
        };
        (median, sorted[0], sorted[sorted.len() - 1])
    }

    fn realistic_png_bytes(width: u32, height: u32) -> Vec<u8> {
        use flate2::{write::ZlibEncoder, Compression};
        use std::io::Write;
        // Deterministic pseudo-random textured RGB pixels so PNG compression yields
        // realistic photographic crop sizes (~500-900 KB for 640x480).
        let stride = 1 + (width as usize) * 3;
        let mut raw = Vec::with_capacity(stride * (height as usize));
        let mut s: u64 = 0x9e37_79b9_7f4a_7c15;
        for y in 0..height {
            raw.push(0); // filter type 0
            for x in 0..width {
                s = s
                    .wrapping_mul(6364136223846793005)
                    .wrapping_add(1442695040888963407);
                let base = ((x.wrapping_mul(3) ^ y.wrapping_mul(5)) & 0xff) as u8;
                let n1 = (s >> 56) as u8 & 0x3f;
                let n2 = (s >> 48) as u8 & 0x3f;
                let n3 = (s >> 40) as u8 & 0x3f;
                raw.push(base.wrapping_add(n1));
                raw.push(base.wrapping_add(n2));
                raw.push(base.wrapping_add(n3));
            }
        }
        let mut compressed = ZlibEncoder::new(Vec::new(), Compression::default());
        compressed.write_all(&raw).unwrap();
        let compressed = compressed.finish().unwrap();

        fn crc32(tag: &[u8; 4], data: &[u8]) -> u32 {
            let mut crc = 0xffff_ffffu32;
            for &b in tag.iter().chain(data.iter()) {
                crc ^= u32::from(b);
                for _ in 0..8 {
                    let mask = (crc & 1).wrapping_neg();
                    crc = (crc >> 1) ^ (0xedb8_8320 & mask);
                }
            }
            !crc
        }
        fn chunk(out: &mut Vec<u8>, tag: &[u8; 4], data: &[u8]) {
            out.extend_from_slice(&(data.len() as u32).to_be_bytes());
            out.extend_from_slice(tag);
            out.extend_from_slice(data);
            out.extend_from_slice(&crc32(tag, data).to_be_bytes());
        }
        let mut header = Vec::with_capacity(13);
        header.extend_from_slice(&width.to_be_bytes());
        header.extend_from_slice(&height.to_be_bytes());
        header.extend_from_slice(&[8, 2, 0, 0, 0]); // 8-bit RGB
        let mut png = vec![0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a];
        chunk(&mut png, b"IHDR", &header);
        chunk(&mut png, b"IDAT", &compressed);
        chunk(&mut png, b"IEND", &[]);
        png
    }

    fn setup_benchmark_state() -> (tempfile::TempDir, AppState, Vec<u8>) {
        let dir = tempfile::tempdir().unwrap();
        let dir_root = std::fs::canonicalize(dir.path()).unwrap();
        let paths = AppPaths::under(&dir_root);
        std::fs::create_dir_all(&paths.model_root).unwrap();
        std::fs::create_dir_all(&paths.preview_root).unwrap();

        // Install a 4,411-file engine (matches the bundled engine size in REPORT.md).
        let engine_id = "cpu";
        let engine_dir = paths
            .next_root
            .join("engines")
            .join(engine_id)
            .join("engine");
        std::fs::create_dir_all(&engine_dir).unwrap();
        std::fs::write(
            engine_dir.join(crate::updates::worker_executable_name()),
            b"#!/bin/sh\n",
        )
        .unwrap();
        for pkg in 0..22 {
            let pkg_dir = engine_dir.join("lib").join(format!("pkg_{pkg:02}"));
            std::fs::create_dir_all(&pkg_dir).unwrap();
            let count = if pkg < 21 { 200 } else { 210 };
            for file in 0..count {
                std::fs::write(pkg_dir.join(format!("mod_{file:03}.py")), b"x = 1\n").unwrap();
            }
        }
        let files = crate::updates::test_engine_files(&paths.next_root, engine_id);
        assert_eq!(files.len(), 4411);
        crate::updates::write_engine_meta(
            &paths.next_root,
            &crate::updates::EngineMeta {
                id: engine_id.into(),
                backend: "cpu".into(),
                os: std::env::consts::OS.into(),
                arch: std::env::consts::ARCH.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: String::new(),
                files,
            },
        )
        .unwrap();
        crate::engine_files::test_signing::write_list_for_installed(&paths.next_root, engine_id);
        std::fs::write(paths.next_root.join("active-engine.txt"), engine_id).unwrap();

        let state = AppState::from_paths(paths).unwrap();
        *lock(&state.engine).unwrap() = Some(crate::types::EngineInfo {
            protocol_version: PROTOCOL_VERSION,
            minimum_protocol_version: PROTOCOL_VERSION,
            engine_id: engine_id.into(),
            engine_version: APP_VERSION.into(),
            features: vec![
                "image_multi_fix".into(),
                "compare_regions".into(),
                "preview_regions".into(),
                "patch_preview".into(),
            ],
            model_formats: vec!["pth".into(), "safetensors".into()],
            video_engines: vec![],
        });

        let sample_photo = dir_root.join("photo_00.png");
        let sample_out = dir_root.join("out_00.png");
        std::fs::write(&sample_photo, b"photo").unwrap();
        std::fs::write(&sample_out, b"out").unwrap();
        let preview_url = crate::preview_cache::save_jpeg_bytes(
            &state.paths.preview_root,
            b"\xff\xd8\xff\xe0preview",
        )
        .unwrap();

        {
            let db = lock(&state.database).unwrap();
            for i in 0..50 {
                let id = format!("m{i:02}");
                let (path, kind) = if i == 0 {
                    (sample_photo.to_string_lossy().into_owned(), "image")
                } else if i < 40 {
                    (format!("/photos/item_{i:02}.png"), "image")
                } else {
                    (format!("/videos/clip_{i:02}.mp4"), "video")
                };
                db.insert_media(&id, &path, &format!("item_{i:02}"), kind)
                    .unwrap();
                db.update_media_probe(
                    &path,
                    kind,
                    4000,
                    3000,
                    if kind == "video" { 120 } else { 1 },
                    if kind == "video" { 30.0 } else { 0.0 },
                    if kind == "video" { 4.0 } else { 0.0 },
                    &preview_url,
                    "",
                    "",
                    kind == "video",
                    "",
                )
                .unwrap();
            }
            db.select_media("m00").unwrap();

            let photo_req = serde_json::json!({
                "type": "image_job_request",
                "data": {
                    "model_path": "/models/spanx4.pth",
                    "output_scale": 4,
                    "tile_size": 256,
                    "stages": [{"kind": "upscale", "model_id": "span_x4"}]
                }
            })
            .to_string();
            let video_req = serde_json::json!({
                "type": "video_job_request",
                "data": {
                    "model_path": "/models/realbasicvsr.pth",
                    "model_kind": "realbasicvsr",
                    "output_scale": 2,
                    "tile_size": 256
                }
            })
            .to_string();
            for j in 0..250 {
                let job_id = format!("job_{j:03}");
                let media_id = format!("m{:02}", j % 50);
                let req = if j % 50 >= 40 { &video_req } else { &photo_req };
                db.insert_job(&job_id, &media_id, req).unwrap();
                if j < 240 {
                    let out = if j == 0 {
                        sample_out.to_string_lossy().into_owned()
                    } else {
                        format!("/outputs/out_{j:03}.png")
                    };
                    db.finish_job(&job_id, "completed", &out, "").unwrap();
                }
            }
        }

        let png = realistic_png_bytes(640, 480);
        (dir, state, png)
    }

    #[test]
    #[ignore]
    fn benchmark_get_snapshot_baseline() {
        use base64::Engine;
        let (_dir, state, png) = setup_benchmark_state();
        let png_b64 = base64::engine::general_purpose::STANDARD.encode(&png);
        println!(
            "fixture: 50 media, 250 jobs, 4411-file installed engine, crop PNG {} bytes (b64 {} bytes)",
            png.len(),
            png_b64.len()
        );

        let initial = state.snapshot().unwrap();
        assert!(initial.jobs.len() >= 200, "got {} jobs", initial.jobs.len());
        assert!(
            initial
                .engines
                .installed
                .iter()
                .any(|e| !e.bundled && e.active && !e.needs_reinstall),
            "expected verified active installed engine, got {:?}",
            initial.engines.installed
        );

        let measure = |label: &str| {
            for _ in 0..2 {
                let snap = state.snapshot().unwrap();
                let _ = serde_json::to_vec(&snap).unwrap();
            }
            let mut snap_ms = Vec::with_capacity(9);
            let mut json_ms = Vec::with_capacity(9);
            let mut total_ms = Vec::with_capacity(9);
            let mut json_bytes = 0usize;
            for _ in 0..9 {
                let t0 = std::time::Instant::now();
                let snap = state.snapshot().unwrap();
                let t1 = std::time::Instant::now();
                let bytes = serde_json::to_vec(&snap).unwrap();
                let t2 = std::time::Instant::now();
                json_bytes = bytes.len();
                snap_ms.push((t1 - t0).as_secs_f64() * 1000.0);
                json_ms.push((t2 - t1).as_secs_f64() * 1000.0);
                total_ms.push((t2 - t0).as_secs_f64() * 1000.0);
            }
            let (sm, smin, smax) = median_ms(&snap_ms);
            let (jm, jmin, jmax) = median_ms(&json_ms);
            let (tm, tmin, tmax) = median_ms(&total_ms);
            println!(
                "{label}: snapshot={sm:.2} ms ({smin:.2}-{smax:.2}), json={jm:.2} ms ({jmin:.2}-{jmax:.2}), total={tm:.2} ms ({tmin:.2}-{tmax:.2}), json_bytes={json_bytes}"
            );
        };

        // 1) No regions
        measure("baseline_no_regions");

        // Breakdown of state.snapshot() components (no regions)
        let mut db_ms = Vec::with_capacity(9);
        let mut edit_ms = Vec::with_capacity(9);
        let mut eng_ms = Vec::with_capacity(9);
        let model_root = state.model_root();
        let config = crate::updates::UpdateConfig::load();
        let rec = crate::gpu_notice::engine_recommendation_now().clone();
        for _ in 0..2 {
            let db = lock(&state.database).unwrap();
            let _ = (db.list_media().unwrap(), db.list_jobs().unwrap());
            drop(db);
            let _ = (
                crate::editing::catalog_in(&model_root).unwrap(),
                crate::editing::addons_in(&model_root).unwrap(),
                crate::editing::step_models_in(&model_root).unwrap(),
            );
            let _ = crate::engine_manager::snapshot_for(&state, &config, rec.clone());
        }
        for _ in 0..9 {
            let t0 = std::time::Instant::now();
            {
                let db = lock(&state.database).unwrap();
                let _ = (db.list_media().unwrap(), db.list_jobs().unwrap());
            }
            let t1 = std::time::Instant::now();
            let _ = (
                crate::editing::catalog_in(&model_root).unwrap(),
                crate::editing::addons_in(&model_root).unwrap(),
                crate::editing::step_models_in(&model_root).unwrap(),
            );
            let t2 = std::time::Instant::now();
            let _ = crate::engine_manager::snapshot_for(&state, &config, rec.clone());
            let t3 = std::time::Instant::now();
            db_ms.push((t1 - t0).as_secs_f64() * 1000.0);
            edit_ms.push((t2 - t1).as_secs_f64() * 1000.0);
            eng_ms.push((t3 - t2).as_secs_f64() * 1000.0);
        }
        let (dm, dmin, dmax) = median_ms(&db_ms);
        let (edm, edmin, edmax) = median_ms(&edit_ms);
        let (enm, enmin, enmax) = median_ms(&eng_ms);
        println!(
            "breakdown: db={dm:.2} ms ({dmin:.2}-{dmax:.2}), edit_3x={edm:.2} ms ({edmin:.2}-{edmax:.2}), engines={enm:.2} ms ({enmin:.2}-{enmax:.2})"
        );

        // 2) Preview pair with 2 zoomed region crops (original + showing)
        {
            let db = lock(&state.database).unwrap();
            let mut runtime = lock(&state.runtime).unwrap();
            let preview_url =
                crate::preview_cache::save_jpeg_bytes(&state.paths.preview_root, b"\xff\xd8pair")
                    .unwrap();
            let out_path = db.media_result_output("m00", "job_000").unwrap();
            runtime.comparison_pair = crate::types::ComparisonPair {
                media_id: "m00".into(),
                generation: 1,
                showing: crate::types::ComparisonSlot {
                    target_id: "job_000".into(),
                    output_path: out_path,
                    preview_data_url: preview_url,
                    width: 4000,
                    height: 3000,
                    preview_width: 1600,
                    preview_height: 1200,
                    ..Default::default()
                },
                ..Default::default()
            };
            let region = crate::compare::Region {
                x: 100,
                y: 100,
                width: 640,
                height: 480,
                target_width: 640,
                target_height: 480,
            };
            let crate::types::RuntimeStatus {
                comparison_pair,
                preview_original,
                last_steps,
                ..
            } = &mut *runtime;
            let requests = crate::compare::plan_pair_regions(
                &db,
                last_steps.as_ref(),
                comparison_pair,
                preview_original,
                "m00",
                1,
                &crate::compare::PairRegions {
                    original: Some(region),
                    showing: Some(region),
                    against: None,
                },
            )
            .unwrap();
            for mut req in requests {
                req["data"]["png_base64"] = serde_json::json!(png_b64);
                crate::compare::apply_pair_region(
                    &db,
                    last_steps.as_ref(),
                    comparison_pair,
                    preview_original,
                    &state.paths.preview_root,
                    &req["data"],
                    false,
                )
                .unwrap();
            }
        }
        measure("baseline_2_pair_regions");

        // 3) Compare 4-up with 4 zoomed region crops
        {
            let db = lock(&state.database).unwrap();
            let mut runtime = lock(&state.runtime).unwrap();
            runtime.preview_original = crate::types::PreviewOriginalRegion::default();
            runtime.comparison_pair = crate::types::ComparisonPair::default();
            let picks = vec![
                crate::compare::ComparePick::Original {
                    media_id: "m00".into(),
                },
                crate::compare::ComparePick::Output {
                    media_id: "m00".into(),
                    job_id: "job_000".into(),
                },
                crate::compare::ComparePick::Original {
                    media_id: "m00".into(),
                },
                crate::compare::ComparePick::Output {
                    media_id: "m00".into(),
                    job_id: "job_000".into(),
                },
            ];
            let preview_requests = crate::compare::plan(&db, &mut runtime.compare, &picks).unwrap();
            let preview_b64 = base64::engine::general_purpose::STANDARD.encode(b"\xff\xd8slot");
            for mut req in preview_requests {
                req["data"]["jpeg_base64"] = serde_json::json!(preview_b64);
                req["data"]["width"] = serde_json::json!(4000);
                req["data"]["height"] = serde_json::json!(3000);
                req["data"]["preview_width"] = serde_json::json!(1600);
                req["data"]["preview_height"] = serde_json::json!(1200);
                crate::compare::apply(
                    &db,
                    &mut runtime.compare,
                    &state.paths.preview_root,
                    &req["data"],
                    false,
                )
                .unwrap();
            }
            let region = crate::compare::Region {
                x: 100,
                y: 100,
                width: 640,
                height: 480,
                target_width: 640,
                target_height: 480,
            };
            let region_requests = crate::compare::plan_regions(
                &db,
                &mut runtime.compare,
                &[Some(region), Some(region), Some(region), Some(region)],
            )
            .unwrap();
            for mut req in region_requests {
                req["data"]["png_base64"] = serde_json::json!(png_b64);
                crate::compare::apply_region(
                    &db,
                    &mut runtime.compare,
                    &state.paths.preview_root,
                    &req["data"],
                    false,
                )
                .unwrap();
            }
        }
        measure("baseline_4_compare_regions");
    }

    #[test]
    #[ignore]
    fn benchmark_edit_catalog_o1a() {
        let (_dir, state, _png) = setup_benchmark_state();
        let model_root = state.model_root();
        let raw_catalog = include_str!("../../../src/localsr/core/edit_catalog.json");

        let legacy_3x = |root: &Path| {
            let one = || -> Vec<crate::editing::EditModel> {
                let raw_val: serde_json::Value = serde_json::from_str(raw_catalog).unwrap();
                let mut models: Vec<crate::editing::EditModel> = if raw_val.is_array() {
                    serde_json::from_value(raw_val).unwrap()
                } else {
                    serde_json::from_value(raw_val["models"].clone()).unwrap()
                };
                let root_present = root.is_dir();
                for model in &mut models {
                    model.total_size_bytes = model.files.iter().map(|f| f.size_bytes).sum();
                    model.installed = root_present
                        && model.files.iter().all(|f| {
                            root.join(&model.family)
                                .join(&f.filename)
                                .metadata()
                                .is_ok_and(|info| info.is_file() && info.len() == f.size_bytes)
                        });
                }
                models
            };
            let models: Vec<_> = one().into_iter().filter(|m| m.kind.is_none()).collect();
            let addons: Vec<_> = one()
                .into_iter()
                .filter(|m| m.kind.as_deref() == Some(crate::editing::SPEED_ADDON_KIND))
                .collect();
            let step_models: Vec<_> = one()
                .into_iter()
                .filter(|m| m.kind.as_deref() == Some(crate::editing::STEP_MODEL_KIND))
                .collect();
            (models, addons, step_models)
        };

        // Warmup
        for _ in 0..5 {
            let _ = legacy_3x(&model_root);
            let _ = crate::editing::setup_entries_in(&model_root).unwrap();
        }
        let mut before_ms = Vec::with_capacity(25);
        let mut after_ms = Vec::with_capacity(25);
        for _ in 0..25 {
            let t0 = std::time::Instant::now();
            let a = legacy_3x(&model_root);
            let t1 = std::time::Instant::now();
            let b = crate::editing::setup_entries_in(&model_root).unwrap();
            let t2 = std::time::Instant::now();
            assert_eq!(a.0.len(), b.0.len());
            assert_eq!(a.1.len(), b.1.len());
            assert_eq!(a.2.len(), b.2.len());
            before_ms.push((t1 - t0).as_secs_f64() * 1000.0);
            after_ms.push((t2 - t1).as_secs_f64() * 1000.0);
        }
        let (bm, bmin, bmax) = median_ms(&before_ms);
        let (am, amin, amax) = median_ms(&after_ms);
        println!(
            "o1a_edit_step: before_3x={bm:.3} ms ({bmin:.3}-{bmax:.3}), after_1x_cached={am:.3} ms ({amin:.3}-{amax:.3})"
        );

        // Full snapshot timing with O1a applied
        for _ in 0..2 {
            let snap = state.snapshot().unwrap();
            let _ = serde_json::to_vec(&snap).unwrap();
        }
        let mut snap_ms = Vec::with_capacity(9);
        for _ in 0..9 {
            let t0 = std::time::Instant::now();
            let snap = state.snapshot().unwrap();
            let _ = serde_json::to_vec(&snap).unwrap();
            snap_ms.push((std::time::Instant::now() - t0).as_secs_f64() * 1000.0);
        }
        let (sm, smin, smax) = median_ms(&snap_ms);
        println!("o1a_full_snapshot_no_regions: total={sm:.2} ms ({smin:.2}-{smax:.2})");
    }

    #[test]
    #[ignore]
    fn benchmark_get_snapshot_o1b() {
        use std::future::Future;
        use tauri::Manager;
        let (_dir, state, _png) = setup_benchmark_state();
        let state = Arc::new(state);
        let app = tauri::test::mock_app();
        app.manage(state.clone());

        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();

        for _ in 0..2 {
            let _ = state.snapshot().unwrap();
            let _ = rt
                .block_on(crate::commands::get_snapshot(app.state()))
                .unwrap();
        }

        let mut sync_main_ms = Vec::with_capacity(9);
        let mut async_main_ms = Vec::with_capacity(9);
        let mut async_total_ms = Vec::with_capacity(9);

        for _ in 0..9 {
            let t0 = std::time::Instant::now();
            let _ = state.snapshot().unwrap();
            sync_main_ms.push((std::time::Instant::now() - t0).as_secs_f64() * 1000.0);

            let (poll_ms, total_ms) = rt.block_on(async {
                let start = std::time::Instant::now();
                let mut fut = std::pin::pin!(crate::commands::get_snapshot(app.state()));
                let mut first_poll = None;
                let res = std::future::poll_fn(|cx| {
                    let p0 = std::time::Instant::now();
                    let poll = fut.as_mut().poll(cx);
                    if first_poll.is_none() {
                        first_poll = Some((std::time::Instant::now() - p0).as_secs_f64() * 1000.0);
                    }
                    poll
                })
                .await
                .unwrap();
                let _ = res.jobs.len();
                (
                    first_poll.unwrap(),
                    (std::time::Instant::now() - start).as_secs_f64() * 1000.0,
                )
            });
            async_main_ms.push(poll_ms);
            async_total_ms.push(total_ms);
        }

        let (sm, smin, smax) = median_ms(&sync_main_ms);
        let (am, amin, amax) = median_ms(&async_main_ms);
        let (tm, tmin, tmax) = median_ms(&async_total_ms);
        println!(
            "o1b_async: sync_caller_block={sm:.2} ms ({smin:.2}-{smax:.2}), async_caller_dispatch={am:.3} ms ({amin:.3}-{amax:.3}), async_total={tm:.2} ms ({tmin:.2}-{tmax:.2})"
        );
    }

    #[test]
    fn reopening_with_queued_jobs_records_resumed_queued_count() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        {
            let state = AppState::from_paths(paths.clone()).unwrap();
            let db = lock(&state.database).unwrap();
            for id in ["m1", "m2", "m3"] {
                db.insert_media(id, &format!("/in/{id}.png"), &format!("{id}.png"), "image")
                    .unwrap();
            }
            db.insert_job("j1", "m1", r#"{"type":"job_request","data":{}}"#)
                .unwrap();
            db.set_job_status("j1", "running").unwrap();
            db.insert_job("j2", "m2", r#"{"type":"job_request","data":{}}"#)
                .unwrap();
            db.insert_job("j3", "m3", r#"{"type":"job_request","data":{}}"#)
                .unwrap();
        }
        let reopened = AppState::from_paths(paths).unwrap();
        let snapshot = reopened.snapshot().unwrap();
        assert_eq!(snapshot.runtime.resumed_queued_jobs, 2);
        assert_eq!(
            snapshot
                .jobs
                .iter()
                .find(|job| job.id == "j1")
                .unwrap()
                .status,
            "interrupted"
        );
    }

    #[test]
    fn interrupted_v064_scratch_without_identity_column_is_swept_safely() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        std::fs::create_dir_all(&paths.next_root).unwrap();
        std::fs::create_dir_all(&paths.default_output).unwrap();

        let running_scratch = paths
            .default_output
            .join(format!(".localsr-job-{}", uuid::Uuid::new_v4()));
        let starting_scratch = paths
            .default_output
            .join(format!(".localsr-job-{}", uuid::Uuid::new_v4()));
        let bystander = paths.default_output.join("keep_folder");
        for folder in [&running_scratch, &starting_scratch, &bystander] {
            std::fs::create_dir_all(folder).unwrap();
            std::fs::write(folder.join("frame_0001.png"), b"frame").unwrap();
        }

        {
            let conn = rusqlite::Connection::open(&paths.database).unwrap();
            conn.execute_batch(
                "CREATE TABLE media (
                    id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL, kind TEXT NOT NULL,
                    width INTEGER NOT NULL DEFAULT 64, height INTEGER NOT NULL DEFAULT 48,
                    frame_count INTEGER NOT NULL DEFAULT 12, fps REAL NOT NULL DEFAULT 24.0,
                    duration_seconds REAL NOT NULL DEFAULT 0.5, preview_data_url TEXT NOT NULL DEFAULT '',
                    probe_status TEXT NOT NULL DEFAULT 'ready', error TEXT NOT NULL DEFAULT '',
                    selected INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL DEFAULT 1,
                    hdr_format TEXT NOT NULL DEFAULT '', audio_warning TEXT NOT NULL DEFAULT '',
                    has_audio INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE jobs (
                    id TEXT PRIMARY KEY, media_id TEXT NOT NULL, status TEXT NOT NULL,
                    request_json TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0,
                    output_path TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL DEFAULT 1, updated_at INTEGER NOT NULL DEFAULT 1,
                    elapsed_seconds REAL NOT NULL DEFAULT 0, ui_json TEXT NOT NULL DEFAULT '',
                    hidden INTEGER NOT NULL DEFAULT 0, scratch_path TEXT NOT NULL DEFAULT '',
                    partial_json TEXT NOT NULL DEFAULT ''
                );",
            )
            .unwrap();
            conn.execute(
                "INSERT INTO media (id, path, name, kind) VALUES ('m1', '/tmp/clip.mp4', 'clip.mp4', 'video')",
                [],
            )
            .unwrap();
            let vid_req = serde_json::json!({
                "type": "video_job_request",
                "data": {"output_video_path": paths.default_output.join("clip_out.mp4").to_string_lossy()}
            });
            let img_req = serde_json::json!({
                "type": "job_request",
                "data": {"output_path": paths.default_output.join("photo_out.png").to_string_lossy()}
            });
            conn.execute(
                "INSERT INTO jobs (id, media_id, status, request_json, scratch_path) VALUES ('j_run', 'm1', 'running', ?1, ?2)",
                rusqlite::params![vid_req.to_string(), running_scratch.to_string_lossy().as_ref()],
            )
            .unwrap();
            conn.execute(
                "INSERT INTO jobs (id, media_id, status, request_json, scratch_path) VALUES ('j_start', 'm1', 'starting', ?1, ?2)",
                rusqlite::params![img_req.to_string(), starting_scratch.to_string_lossy().as_ref()],
            )
            .unwrap();
            conn.execute(
                "INSERT INTO jobs (id, media_id, status, request_json, scratch_path) VALUES ('j_bad', 'm1', 'running', ?1, ?2)",
                rusqlite::params![img_req.to_string(), bystander.to_string_lossy().as_ref()],
            )
            .unwrap();
        }

        let _state = AppState::from_paths(paths.clone()).unwrap();
        assert!(!running_scratch.exists());
        assert!(!starting_scratch.exists());
        assert!(bystander.join("frame_0001.png").is_file());

        let conn = rusqlite::Connection::open(&paths.database).unwrap();
        let remaining: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM jobs WHERE id IN ('j_run', 'j_start') AND scratch_path != ''",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(remaining, 0);
    }

    #[test]
    fn saved_v064_faces_presets_and_settings_report_a_one_time_startup_notice() {
        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        std::fs::create_dir_all(&paths.next_root).unwrap();
        std::fs::write(
            &paths.settings,
            serde_json::json!({
                "schema_version": 2,
                "ui": {
                    "task": "upscale",
                    "selected_model_id": "hat_s_x4",
                    "enable_face_model": true,
                    "face_fidelity": 70,
                    "fixes": ["faces"]
                },
                "recipes": [
                    {
                        "id": "r-plain",
                        "name": "Quick Photo 4x",
                        "task": "upscale",
                        "model_id": "span_photo_x4",
                        "output_scale": 4,
                        "tile_size": 256,
                        "halo": 32,
                        "precision": "fp32",
                        "safe_memory": false,
                        "enable_face_model": false,
                        "face_fidelity": 70,
                        "fixes": [],
                        "stages": [{"kind": "upscale", "model_id": "span_photo_x4"}]
                    },
                    {
                        "id": "r-faces",
                        "name": "Portrait Faces 4x",
                        "task": "upscale",
                        "model_id": "hat_s_x4",
                        "output_scale": 4,
                        "tile_size": 256,
                        "halo": 32,
                        "precision": "fp32",
                        "safe_memory": false,
                        "enable_face_model": true,
                        "face_fidelity": 70,
                        "fixes": ["faces"],
                        "stages": [
                            {"kind": "upscale", "model_id": "hat_s_x4"},
                            {"kind": "face_restore", "model_id": "hat_s_x4_face", "fidelity": 0.7}
                        ]
                    }
                ]
            })
            .to_string(),
        )
        .unwrap();

        let first = AppState::from_paths(paths.clone()).unwrap();
        let notices = first.take_startup_notices();
        assert_eq!(notices.len(), 1, "{notices:?}");
        assert!(notices[0].contains("Portrait Faces 4x"), "{notices:?}");
        assert!(!notices[0].contains("Quick Photo 4x"), "{notices:?}");
        drop(first);

        let second = AppState::from_paths(paths).unwrap();
        assert!(second.take_startup_notices().is_empty());

        let clean_dir = tempfile::tempdir().unwrap();
        let clean_paths = AppPaths::under(clean_dir.path());
        std::fs::create_dir_all(&clean_paths.next_root).unwrap();
        std::fs::write(
            &clean_paths.settings,
            serde_json::json!({
                "schema_version": 2,
                "ui": { "enable_face_model": false, "face_fidelity": 70, "fixes": [] },
                "recipes": []
            })
            .to_string(),
        )
        .unwrap();
        let clean_state = AppState::from_paths(clean_paths).unwrap();
        assert!(clean_state.take_startup_notices().is_empty());
    }

    #[test]
    fn windows_cpu_gpu_download_notice_clears_after_in_app_gpu_engine_activation() {
        use crate::types::{DeviceInfo, EngineRecommendation};

        let dir = tempfile::tempdir().unwrap();
        let paths = AppPaths::under(dir.path());
        let state = AppState::from_paths(paths.clone()).unwrap();
        let win_cpu_config = crate::updates::UpdateConfig {
            public_key: crate::engine_files::test_signing::public_key(),
            feed: "https://updates.localsr.example/beta.json".into(),
            backend: "cpu".into(),
            engine_id: "windows-x86_64-cpu-080".into(),
            kind: "native".into(),
        };
        let cpu_caps = CapabilityInfo {
            devices: vec![DeviceInfo {
                id: "cpu".into(),
                device_type: "cpu".into(),
                name: "CPU".into(),
                ..DeviceInfo::default()
            }],
            ..CapabilityInfo::default()
        };

        let host_os = std::env::consts::OS;
        let host_arch = std::env::consts::ARCH;
        let install_and_activate = |backend: &str, rec: &EngineRecommendation| -> String {
            let id = format!("windows-x86_64-{backend}-080");
            let exe_name = crate::updates::worker_executable_name();
            let engine_dir = paths.next_root.join("engines").join(&id).join("engine");
            std::fs::create_dir_all(&engine_dir).unwrap();
            let payload = format!("{backend}-worker");
            std::fs::write(engine_dir.join(exe_name), payload.as_bytes()).unwrap();
            let sha = crate::engine_chunks::hex_sha256(payload.as_bytes());
            let files = vec![crate::engine_payload::InstalledEngineFile {
                path: exe_name.into(),
                size: payload.len() as u64,
                sha256: sha,
            }];
            let meta = crate::updates::EngineMeta {
                id: id.clone(),
                backend: backend.into(),
                os: host_os.into(),
                arch: host_arch.into(),
                protocol_version: PROTOCOL_VERSION,
                handshake_passed: true,
                verified_install: true,
                version: "0.8.0-beta".into(),
                files: files.clone(),
            };
            crate::updates::write_engine_meta(&paths.next_root, &meta).unwrap();
            crate::engine_files::test_signing::write_list_on(
                &paths.next_root,
                &id,
                &files,
                host_os,
                host_arch,
            );
            std::fs::write(paths.next_root.join("active-engine.txt"), &id).unwrap();
            crate::engine_manager::snapshot_for(&state, &win_cpu_config, rec.clone()).active_backend
        };

        // 1. RTX 5070 Ti on Windows CPU portable build (`update_backend == "cpu"`).
        let cuda_rec = EngineRecommendation {
            backend: "cuda".into(),
            adapter_name: Some("NVIDIA GeForce RTX 5070 Ti".into()),
            cuda_unavailable_reason: None,
        };
        let cuda_banner =
            "Your NVIDIA GeForce RTX 5070 Ti can run LocalSR much faster with the CUDA edition.";

        // While GPU probe is unsettled, notice is None and cache stays empty.
        assert_eq!(
            resolve_gpu_download_notice(
                true,
                "cpu",
                false,
                &cpu_caps,
                "cpu",
                &EngineRecommendation::default(),
                None,
                &state.gpu_download_notice_cache,
                || Some(cuda_banner.into()),
            ),
            None
        );
        assert!(state.gpu_download_notice_cache.lock().unwrap().is_none());

        // Before CUDA engine install (`active_backend == "cpu"`), notice is returned and cached.
        let initial_engines =
            crate::engine_manager::snapshot_for(&state, &win_cpu_config, cuda_rec.clone());
        assert_eq!(initial_engines.active_backend, "cpu");
        assert_eq!(
            resolve_gpu_download_notice(
                true,
                "cpu",
                false,
                &cpu_caps,
                &initial_engines.active_backend,
                &cuda_rec,
                Some(&cuda_rec),
                &state.gpu_download_notice_cache,
                || Some(cuda_banner.into()),
            )
            .as_deref(),
            Some(cuda_banner)
        );
        assert_eq!(
            state
                .gpu_download_notice_cache
                .lock()
                .unwrap()
                .as_ref()
                .and_then(|v| v.as_deref()),
            Some(cuda_banner)
        );

        // Activate CUDA engine in-app: `gpu_download_notice` MUST become None despite the
        // cached notice and compile-time `update_backend == "cpu"`.
        let active_cuda = install_and_activate("cuda", &cuda_rec);
        assert_eq!(active_cuda, "cuda");
        assert_eq!(
            resolve_gpu_download_notice(
                true,
                "cpu",
                false,
                &cpu_caps,
                &active_cuda,
                &cuda_rec,
                Some(&cuda_rec),
                &state.gpu_download_notice_cache,
                || panic!("must not probe DXGI when active engine satisfies recommendation"),
            ),
            None
        );

        // 2. AMD / Intel GPUs (`recommendation.backend == "directml"`): satisfied after
        // activating `directml`, `rocm`, or `xpu` in-app on a Windows CPU build.
        *state.gpu_download_notice_cache.lock().unwrap() = None;
        let directml_rec = EngineRecommendation {
            backend: "directml".into(),
            adapter_name: Some("AMD Radeon RX 7900 XT".into()),
            cuda_unavailable_reason: None,
        };
        let dml_banner =
            "Your AMD Radeon RX 7900 XT can run LocalSR much faster with the DirectML edition.";
        assert_eq!(
            resolve_gpu_download_notice(
                true,
                "cpu",
                false,
                &cpu_caps,
                "cpu",
                &directml_rec,
                Some(&directml_rec),
                &state.gpu_download_notice_cache,
                || Some(dml_banner.into()),
            )
            .as_deref(),
            Some(dml_banner)
        );
        for backend in ["directml", "rocm", "xpu"] {
            let active = install_and_activate(backend, &directml_rec);
            assert_eq!(active, backend);
            assert_eq!(
                resolve_gpu_download_notice(
                    true,
                    "cpu",
                    false,
                    &cpu_caps,
                    &active,
                    &directml_rec,
                    Some(&directml_rec),
                    &state.gpu_download_notice_cache,
                    || panic!("must not probe DXGI when {backend} is active"),
                ),
                None,
                "expected None after in-app {backend} activation"
            );
        }
    }
}
