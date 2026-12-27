import { convertFileSrc, invoke } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';
import { join } from '@tauri-apps/api/path';
import { demoSnapshot } from './demo';
import { systemPlatform } from './platform';
import { playbackCodecs } from './playback-codecs';
import { SnapshotTracker, type SnapshotChanges } from './snapshotChanges';
import type {
  AddFolderAdded,
  AddFolderQuestion,
  AddFolderResponse,
  AppSnapshot,
  AutopilotPlanCost,
  CustomEditModel,
  EnhanceSettings,
  EngineCatalogEntry,
  EngineDownloadStatus,
  FixKind,
  FoundMark,
  FoundStamps,
  FoundSummary,
  IntegrationStatus,
  LaunchIntent,
  ModelMoveProgress,
  Recipe,
  SequenceProxyStatus,
  StampKind,
  StartBatchInput,
  TextLines,
  TrashAllResult,
  TrashResult,
  UiSettings,
  CompareVideoSources,
  VideoComparisonSources,
  VideoComparisonProgress,
  WorkerEnvelope,
  StartEditInput,
  MediaResults,
  TrialEstimate,
  ComparePick,
  Estimate,
  ImproveEstimateScope,
  ModelTimeAnswer,
  PhotoPlanPreview,
  LeaderboardArchSpeed,
  BenchmarkPlanAnswer,
  BenchmarkSpeedRow,
  FolderScan,
  RetryJobOptions,
} from './types';
import { translate } from './i18n';
import { NO_SPEEDS, type ModelSpeedsAnswer } from './modelTime';
import type { RepairStroke } from './maskPaint';
import type { PlanStage } from './plan';

export const isTauri = (): boolean => '__TAURI_INTERNALS__' in window;

/** The host states the window holds by revision; refreshes ask only for what changed. */
const hostStates = new SnapshotTracker();

async function hostState(since: number): Promise<AppSnapshot> {
  let changes = await invoke<SnapshotChanges>('get_snapshot_changes', { since });
  // An answer whose base the window no longer holds: ask for the whole state instead.
  let state = hostStates.accept(changes);
  if (!state) {
    changes = await invoke<SnapshotChanges>('get_snapshot_changes', { since: 0 });
    state = hostStates.accept(changes);
  }
  if (!state) throw new Error(translate('api.unreadableState'));
  // A fresh top-level object: the caller may replace parts of it, never the kept state. The
  // awake clock goes on it alone, so the kept parts keep their objects.
  const fresh: AppSnapshot = { ...state };
  if (typeof changes.awake_seconds === 'number') fresh.host_awake_seconds = changes.awake_seconds;
  return fresh;
}

export async function bootstrap(): Promise<AppSnapshot> {
  if (!isTauri()) return demoSnapshot();
  hostStates.reset();
  return hostState(0);
}

/**
 * The host's current state. Parts and media and job items that did not change since the last
 * answer keep their objects, so the window can tell by identity what changed. Treat the parts
 * as read-only: they are shared with the next answer.
 */
export async function refreshSnapshot(): Promise<AppSnapshot> {
  if (!isTauri()) return demoSnapshot();
  return hostState(hostStates.latest);
}

export async function getCacheSize(): Promise<number> {
  return isTauri() ? invoke<number>('cache_size') : 0;
}

export async function clearCache(): Promise<number> {
  return isTauri() ? invoke<number>('clear_cache') : 0;
}

export async function chooseMediaFiles(): Promise<string[]> {
  if (!isTauri()) return [];
  return invoke<string[]>('choose_media_files');
}

export interface ChosenMediaFolder {
  paths?: string[];
  mediaIds?: string[];
  mode?: 'sequence' | 'photos' | string;
  outputDirectory?: string;
  resultsLeftOut?: number;
  queueRunning?: boolean;
  question?: AddFolderQuestion;
  /** The chosen folder. */
  folder?: string;
}

export async function chooseMediaFolder(): Promise<ChosenMediaFolder | null> {
  if (!isTauri()) return null;
  const selection = await invoke<string | null>('choose_media_folder');
  if (!selection) return null;
  const result = await invoke<AddFolderResponse | string[] | FolderScan>('add_folder', {
    folder: selection,
  });
  // Older hosts answer with the original array or FolderScan and have the original folder behaviour.
  if (Array.isArray(result))
    return { paths: result, outputDirectory: await join(selection, 'LocalSR Results') };
  if ('question' in result) {
    return { question: result };
  }
  if ('media_ids' in result) {
    return {
      folder: selection,
      mediaIds: result.media_ids,
      mode: result.mode,
      outputDirectory: result.output_directory,
      resultsLeftOut: result.results_left_out,
    };
  }
  return {
    paths: result.paths,
    outputDirectory: result.output_directory,
    resultsLeftOut: result.results_left_out,
    ...(result.queue_running ? { queueRunning: true } : {}),
  };
}

export async function chooseOutputDirectory(
  current: string,
  forStart = false,
): Promise<string | null> {
  if (!isTauri()) return null;
  return invoke<string | null>(
    'choose_output_directory',
    forStart ? { current, forStart: true } : { current },
  );
}

/** The bytes a job may use in a picked output folder when they are under 1 GB, else null. */
export async function outputFolderRoom(path: string): Promise<number | null> {
  if (!isTauri()) return null;
  return invoke<number | null>('output_folder_room', { path });
}

export async function chooseModelDirectory(current: string): Promise<string | null> {
  if (!isTauri()) return null;
  return invoke<string | null>('choose_model_directory', { current });
}

export const setModelDirectory = (path: string): Promise<void> =>
  invoke('set_model_directory', { path });

export const resetModelDirectory = (): Promise<void> => invoke('reset_model_directory');

export async function listenForModelMove(
  handler: (progress: ModelMoveProgress) => void,
): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  return listen<ModelMoveProgress>('model-move-progress', (event) => handler(event.payload));
}

export async function dismissGpuDownloadNotice(): Promise<void> {
  if (isTauri()) await invoke('dismiss_gpu_download_notice');
}

export async function dismissLinuxMenuPrompt(): Promise<void> {
  if (isTauri()) await invoke('dismiss_linux_menu_prompt');
}

export async function installLinuxMenu(): Promise<void> {
  if (isTauri()) await invoke('install_linux_menu');
}

export async function uninstallLinuxMenu(): Promise<void> {
  if (isTauri()) await invoke('uninstall_linux_menu');
}

export async function refreshEngineCatalog(channel?: string | null): Promise<EngineCatalogEntry[]> {
  if (!isTauri()) return [];
  return invoke<EngineCatalogEntry[]>('refresh_engine_catalog', { channel: channel ?? null });
}

export const installEngine = (backend: string): Promise<void> =>
  invoke('install_engine', { backend });

export const cancelEngineInstall = (): Promise<void> => invoke('cancel_engine_install');

export const useEngine = (backend: string): Promise<void> => invoke('use_engine', { backend });

export const verifyEngine = (id: string): Promise<void> => invoke('verify_engine', { id });

export const removeEngine = (id: string): Promise<void> => invoke('remove_engine', { id });

export async function chooseEngineManifest(): Promise<string | null> {
  if (!isTauri()) return null;
  return invoke<string | null>('choose_engine_manifest');
}

export const importEngine = (path: string): Promise<void> => invoke('import_engine', { path });

export const installMlxComponent = (): Promise<void> => invoke('install_mlx_component');

export const cancelMlxComponentInstall = (): Promise<void> =>
  invoke('cancel_mlx_component_install');

export interface NvidiaPackStatus {
  supported: boolean;
  present: boolean;
  installed: boolean;
  size: number;
  consent: string;
}

export const nvidiaPackStatus = (): Promise<NvidiaPackStatus> => invoke('nvidia_pack_status');
export const changeNvidiaPack = (action: 'install' | 'remove', consent?: string): Promise<void> =>
  invoke('change_nvidia_pack', { action, consent: consent ?? null });
export const cancelNvidiaPackInstall = (): Promise<void> => invoke('cancel_nvidia_pack_install');

export interface NvidiaPackProgress {
  downloaded: number;
  total: number;
}

export async function listenForNvidiaPackProgress(
  handler: (progress: NvidiaPackProgress) => void,
): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  return listen<NvidiaPackProgress>('nvidia-pack-progress', (event) => handler(event.payload));
}
export const openNvidiaLicence = (wheel: boolean): Promise<void> =>
  invoke('open_nvidia_licence', { wheel });

export const removeMlxComponent = (): Promise<void> => invoke('remove_mlx_component');

export async function listenForEngineStatus(
  handler: (status: EngineDownloadStatus) => void,
): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  return listen<EngineDownloadStatus>('engine-status', (event) => handler(event.payload));
}

export async function checkpointConsent(path: string, allow?: boolean): Promise<boolean> {
  if (!isTauri()) return false;
  return invoke<boolean>('checkpoint_consent', { path, allow: allow ?? null });
}

export async function chooseCustomModel(): Promise<string | null> {
  if (!isTauri()) return null;
  return invoke<string | null>('choose_custom_model');
}

/** What `add_media` answers: the ids of the items for `paths` (added or already listed), and
 *  the files it left out because LocalSR cannot read them (every name; a sentence with three
 *  names for the screen and one with all of them for Details). */
export interface AddMediaReply {
  ids: string[];
  skipped: string[];
  skipped_message: string;
  skipped_detail: string;
}

/** Adds media: the readable files of `paths` are added even when some are left out. */
export const addMedia = (paths: string[], replace: boolean): Promise<AddMediaReply> =>
  invoke('add_media', { paths, replace });
/** Adds a granted folder, or returns a sequence question when numbered frames are found (C17). */
export const addFolder = (folder: string, replace?: boolean): Promise<AddFolderResponse> =>
  invoke('add_folder', replace === undefined ? { folder } : { folder, replace });
/** Adds a granted folder explicitly as `'sequence'` or `'photos'`, optionally saving the choice (C17). */
export const addFolderAs = (
  folder: string,
  mode: 'sequence' | 'photos',
  remember: boolean,
  replace?: boolean,
): Promise<AddFolderAdded> =>
  invoke(
    'add_folder_as',
    replace === undefined ? { folder, mode, remember } : { folder, mode, remember, replace },
  );
/** Adds the files of a signed request file: photos that are regular files only. Ids as `addMedia`. */
export const addRequestMedia = (paths: string[], launchId?: string): Promise<string[]> =>
  invoke('add_request_media', launchId ? { paths, launchId } : { paths });
/** Grants and imports the candidate photos of an untrusted request file after explicit consent. */
export const approveUntrustedLaunchRequest = (requestId: string): Promise<string[]> =>
  invoke('approve_untrusted_launch_request', { requestId });
/** Drops a pending untrusted request file without granting or probing any of its paths. */
export const dismissUntrustedLaunchRequest = (requestId: string): Promise<void> =>
  invoke('dismiss_untrusted_launch_request', { requestId });
export const selectMedia = (id: string): Promise<void> => invoke('select_media', { id });
export const removeMedia = (id: string): Promise<void> => invoke('remove_media', { id });
/** Gives a photo or video its own Enhance settings, or (`null`) takes them away so it uses the shared ones again. */
export const setMediaSettings = (
  mediaId: string,
  settings: EnhanceSettings | null,
): Promise<void> => invoke('set_media_settings', { mediaId, settings });
export const clearMedia = (): Promise<void> => invoke('clear_media');
/** Looks for the dust and scratches of a photo by itself; the marks are kept apart from the paint. */
export const findMarks = (mediaId: string, sensitivity: number): Promise<FoundSummary> =>
  invoke('find_marks', { mediaId, sensitivity });
/** Stops the searches that run; each answers as failed with `Stopped.`. */
export const cancelFindMarks = (): Promise<void> => invoke('cancel_find_marks');
/** Takes the found marks off a photo and leaves the person's own paint. */
export const clearFoundMarks = (mediaId: string): Promise<void> =>
  invoke('clear_found_marks', { mediaId });
/** The boxes of the marks found on a photo, top to bottom. */
export const getFoundMarks = (mediaId: string): Promise<FoundMark[]> =>
  invoke('get_found_marks', { mediaId });
/** The found marks as a PNG data URL (white where a mark is), or null for a photo without. */
export const getFoundMask = (mediaId: string): Promise<string | null> =>
  invoke('get_found_mask', { mediaId });
/** Looks for the lines of text on a photo and returns their corners in source pixels. */
export const textDetect = (mediaId: string, sensitivity?: number): Promise<TextLines> =>
  invoke('text_detect', sensitivity === undefined ? { mediaId } : { mediaId, sensitivity });
/** Stops the text searches that run; each answers as failed with `Stopped.`. */
export const cancelTextDetect = (): Promise<void> => invoke('cancel_text_detect');
/** Looks for date stamps and text lines on a photo for Remove objects (C13). */
export const findStamps = (
  mediaId: string,
  kinds: StampKind[],
  sensitivity?: number,
): Promise<FoundStamps> =>
  invoke(
    'find_stamps',
    sensitivity === undefined ? { mediaId, kinds } : { mediaId, kinds, sensitivity },
  );
/** Stops any running `find_stamps` searches; each answers as failed (`Stopped.`). */
export const cancelFindStamps = (): Promise<void> => invoke('cancel_find_stamps');
/** The strokes the host keeps for a photo under one painted step (`repair`, `remove`, an area). */
export const getStepStrokes = (mediaId: string, step: string): Promise<RepairStroke[]> =>
  invoke('get_step_strokes', { mediaId, step });
/** Replaces a photo's whole list of strokes for one step; the host counts its marks and draws its mask. */
export const setStepStrokes = (
  mediaId: string,
  step: string,
  strokes: RepairStroke[],
): Promise<void> => invoke('set_step_strokes', { mediaId, step, strokes });
/** The strokes of Dust & scratches. */
export const getRepairStrokes = (mediaId: string): Promise<RepairStroke[]> =>
  getStepStrokes(mediaId, 'repair');
export const setRepairStrokes = (mediaId: string, strokes: RepairStroke[]): Promise<void> =>
  setStepStrokes(mediaId, 'repair', strokes);
export const clearResults = (): Promise<void> => invoke('clear_results');
/** Hides a single finished result row from Outputs without touching files on disk (C26). */
export const hideResult = (jobId: string): Promise<void> => invoke('hide_result', { jobId });
/** Moves a single recorded output to the OS Trash by job id (C26). */
export const trashResult = (jobId: string): Promise<TrashResult> =>
  invoke('trash_result', { jobId });
/** Moves the requested eligible listed results to the OS Trash (C26). */
export const trashAllResults = (jobIds: string[]): Promise<TrashAllResult> =>
  invoke('trash_all_results', { jobIds });
let pendingSave: Promise<unknown> = Promise.resolve();

export const saveSettings = (settings: UiSettings, onlyIfQueueIdle = false): Promise<void> => {
  const next = invoke<void>('save_settings', {
    settings,
    ...(onlyIfQueueIdle ? { onlyIfQueueIdle } : {}),
  });
  pendingSave = next.catch(() => undefined);
  return next;
};

export type PreferenceName =
  | 'check_updates_at_launch'
  | 'anonymous_update_count'
  | 'crash_reports'
  | 'low_priority'
  | 'show_in_menu_bar'
  | 'notify_on_finish'
  | 'completion_sound'
  | 'menu_bar_icon_monochrome'
  | 'colour_blind_palette'
  | 'contrast'
  | 'viewer_background'
  | 'accent'
  | 'accent_custom'
  | 'auto_cache_cleanup'
  | 'keep_awake'
  | 'stopped_job_result'
  | 'confirm_trash_output'
  | 'appearance'
  | 'interface_font'
  | 'folder_frames'
  | 'language'
  | 'interface_scale'
  | 'preview_patch'
  | 'preview_patch_shown'
  | 'preview_patch_size'
  | 'suggestions'
  | 'photo_recover'
  | 'photo_flash'
  | 'live_video'
  | 'expand'
  | 'hardware_video_encode'
  | 'hardware_video_decode'
  | 'auto_detect_content'
  | 'hardware_aware_presets'
  | 'video_compare_webgl'
  | 'open_output_on_finish'
  | 'auto_recipe_on_open'
  | 'festive_snow';

/** One app-wide preference, saved by the host on its own: a full settings save never changes it. */
export const setPreference = (
  name: PreferenceName,
  value:
    | boolean
    | UiSettings['appearance']
    | UiSettings['interface_scale']
    | NonNullable<UiSettings['contrast']>
    | NonNullable<UiSettings['viewer_background']>
    | NonNullable<UiSettings['preview_patch']>
    | NonNullable<UiSettings['preview_patch_size']>
    | NonNullable<UiSettings['accent']>
    | NonNullable<UiSettings['accent_custom']>
    | NonNullable<UiSettings['stopped_job_result']>
    | NonNullable<UiSettings['interface_font']>
    | NonNullable<UiSettings['folder_frames']>
    | NonNullable<UiSettings['language']>,
): Promise<void> => invoke('set_preference', { name, value });

/** Push localized labels for native menus, tray, dialogs, and notifications to the Rust host. */
export const setNativeStrings = (strings: Record<string, string>): Promise<void> =>
  isTauri() ? invoke('set_native_strings', { strings }) : Promise.resolve();

/** Asks the engine to check the photo (`Check this photo`); the answer arrives in the snapshot. */
export const requestDiagnosis = (mediaId: string): Promise<void> =>
  invoke('request_diagnosis', { mediaId });
/** Applies the plan the window showed, optionally ticking selected offers, or refuses when changed (C8). */
export const useSuggestion = (planId: string, offers?: string[]): Promise<void> =>
  invoke('use_suggestion', offers === undefined ? { planId } : { planId, offers });
/** Computes time and download cost for a suggestion plan including selected offers (C8). */
export const suggestionCost = (planId: string, offers?: string[]): Promise<AutopilotPlanCost> =>
  invoke('suggestion_cost', offers === undefined ? { planId } : { planId, offers });
/** Puts back what `useSuggestion` wrote, as far as it still stands. */
export const undoSuggestion = (): Promise<void> => invoke('undo_suggestion');

export interface SystemAccent {
  light: string;
  dark: string;
}

export async function systemAccent(): Promise<SystemAccent | null> {
  if (!isTauri()) return null;
  return invoke<SystemAccent | null>('system_accent');
}
export interface SetupChoices {
  appearance: UiSettings['appearance'];
  colourBlindPalette: boolean;
  contrast: NonNullable<UiSettings['contrast']>;
  showInMenuBar: boolean | null;
  completionSound: boolean;
  checkAtLaunch: boolean;
  anonymousCount: boolean;
  crashReports: boolean;
}

export const setPrivacyChoice = (choices: SetupChoices): Promise<void> =>
  invoke('set_privacy_choice', { choices });
export interface PlanJobOptions {
  using_temporal_video?: boolean | null;
  selected_video_model_id?: string | null;
  edit_model_id?: string | null;
  has_audio?: boolean | null;
  /** Steps that need paint, which the open photo has (`repair` for Dust & scratches). */
  masked_steps?: string[];
  /** The pixels `[width, height]` of the photos the plan is for; a target size is resolved from them. */
  source_sizes?: [number, number][];
}

export interface HostPlanStage {
  kind: PlanStage['kind'];
  role: PlanStage['role'];
  fix?: Exclude<FixKind, 'faces'>;
  remembered?: boolean;
  missing?: boolean;
  label: string;
  model_id?: string;
  video_model_id?: string;
  interpolation_model_id?: string;
  audio_model_id?: string;
  edit_model_id?: string;
  photo_model_id?: string;
  download_ids?: string[];
  custom?: string;
  installed: boolean;
  can_download: boolean;
  needs_file: boolean;
  size_bytes: number;
}

export const planJob = (
  settings: UiSettings,
  options: PlanJobOptions = {},
): Promise<HostPlanStage[]> => invoke('plan_job', { settings, options });

export const startJobs = (input: StartBatchInput, pressedAt?: number): Promise<void> =>
  invoke('start_jobs', {
    input,
    ...(pressedAt === undefined ? {} : { timingPressAgeMs: performance.now() - pressedAt }),
  });
export const reorderQueue = (jobIds: string[]): Promise<string[]> =>
  invoke('reorder_queue', { jobIds });
export const removeQueued = (jobId: string): Promise<void> => invoke('remove_queued', { jobId });
export const previewEditMemory = (
  device: string,
  candidates: import('./editing').EditPreviewCandidate[],
  runtimePath: string,
): Promise<import('./editing').EditMemoryPreviewReply> =>
  invoke('preview_edit_memory', { device, candidates, runtimePath });
export const startEdit = (input: StartEditInput): Promise<void> => invoke('start_edit', { input });
export interface AddEditReferencesResult {
  added: number;
  skipped: number;
}
export async function chooseEditReferences(): Promise<void> {
  if (!isTauri()) return;
  await invoke('choose_edit_references');
}
export const addEditReferences = (paths: string[]): Promise<AddEditReferencesResult> =>
  invoke('add_edit_references', { paths });
export const removeEditReferences = (ids: string[]): Promise<void> =>
  invoke('remove_edit_references', { ids });
export async function chooseEditUserLoras(): Promise<import('./types').AddEditUserLorasResult> {
  if (!isTauri()) return { added: [], errors: [] };
  return invoke<import('./types').AddEditUserLorasResult>('choose_edit_user_loras');
}
export const removeEditUserLora = (id: string): Promise<void> =>
  invoke('remove_edit_user_lora', { id });
export const setEditUserLoraWeight = (id: string, weight: number): Promise<void> =>
  invoke('set_edit_user_lora_weight', { id, weight });
export const openEditLink = (modelId: string, link: 'license' | 'source'): Promise<void> =>
  invoke('open_edit_link', { modelId, link });
/** The host's own file dialog for the editing runtime; the host remembers the pick. */
export async function chooseEditRuntime(): Promise<string | null> {
  if (!isTauri()) return null;
  return invoke<string | null>('choose_edit_runtime');
}
export interface EditModelFilePick {
  path: string;
  size_bytes: number;
  detected_family?: string | null;
}
export async function chooseEditModelFile(
  role: 'diffusion' | 'text_encoder' | 'vision' | 'vae',
): Promise<EditModelFilePick | null> {
  if (!isTauri()) return null;
  return invoke<EditModelFilePick | null>('choose_edit_model_file', { role });
}
export const saveCustomEditModel = (custom: CustomEditModel, runtimePath: string): Promise<void> =>
  invoke('save_custom_edit_model', { custom, runtimePath });
export const retryEngine = (): Promise<void> => invoke('retry_engine');
export const retryJobOnCpu = (jobId: string): Promise<void> =>
  invoke('retry_job_on_cpu', { jobId });
export const retryJob = (jobId: string): Promise<void> => invoke('retry_job', { jobId });
export const retryJobWith = (jobId: string, options: RetryJobOptions): Promise<void> =>
  invoke('retry_job_with', { jobId, options });
/** Low priority for this session's work, without changing the saved default. */
export const setRunLowPriority = (enabled: boolean): Promise<void> =>
  invoke('set_run_low_priority', { enabled });

export const cancelJobs = (keepPartial = false): Promise<void> =>
  invoke('cancel_jobs', { keepPartial });
export const startBenchmark = (
  device?: string,
  options?: { model_speeds: boolean; kandinsky: boolean; gpu_only?: boolean },
): Promise<void> =>
  invoke('start_benchmark', { input: { ...(device ? { device } : {}), ...options } });
export const benchmarkPlan = (): Promise<BenchmarkPlanAnswer | null> =>
  isTauri() ? invoke('benchmark_plan') : Promise.resolve(null);
export const benchmarkSpeedRows = (): Promise<BenchmarkSpeedRow[]> =>
  isTauri() ? invoke('speed_rows', { device: null }) : Promise.resolve([]);
export const forgetSpeeds = (): Promise<void> =>
  isTauri() ? invoke('forget_speeds') : Promise.resolve();
export const exportBenchmark = async (): Promise<boolean> => {
  if (!isTauri()) return false;
  const destination = await invoke<string | null>('choose_benchmark_export');
  if (!destination) return false;
  await invoke('export_benchmark', { destination });
  return true;
};

export interface LeaderboardSubmitResponse {
  status: 'uploaded';
  message: string;
  rank?: number | null;
  percentile?: number | null;
  total_entries?: number | null;
  leaderboard_url?: string | null;
  entries?: unknown;
}

export interface LeaderboardFetchResponse {
  status: 'ok';
  message: string;
  entries: unknown;
  total_runs?: number | null;
  updated_at?: string | null;
  leaderboard_url?: string | null;
}

/** Whether this build has a leaderboard address at all. Nothing is sent to find out. */
export const benchmarkLeaderboardConfigured = async (): Promise<boolean> =>
  isTauri() ? invoke<boolean>('benchmark_leaderboard_configured') : true;

/** Model speeds whose verified checkpoint matches this app's catalog. */
export const benchmarkShareModelSpeeds = async (
  completedAtUnix: number,
): Promise<LeaderboardArchSpeed[]> =>
  isTauri() ? invoke('benchmark_share_model_speeds', { completedAtUnix }) : [];

/** Both calls fail with `{ code }` (C29), see `leaderboardFailure` in lib/leaderboardShare.ts. */
export const fetchBenchmarkLeaderboard = async (): Promise<LeaderboardFetchResponse> => {
  if (!isTauri()) throw { code: 'not_configured' };
  return invoke<LeaderboardFetchResponse>('fetch_benchmark_leaderboard');
};

/** `body` is sent as it is: the text the person saw under "Show the exact data". */
export const submitBenchmarkLeaderboard = async (
  body: string,
): Promise<LeaderboardSubmitResponse> => {
  if (!isTauri()) throw { code: 'not_configured' };
  return invoke<LeaderboardSubmitResponse>('submit_benchmark_leaderboard', { body });
};
/** Suggest FFmpeg executables installed on this computer; LocalSR never bundles one. */
export async function detectExternalFFmpeg(): Promise<string[]> {
  if (!isTauri()) return [];
  return invoke<string[]>('detect_external_ffmpeg');
}

export async function openUserGuide(): Promise<void> {
  if (isTauri()) await invoke('open_user_guide');
}

/** LocalSR's download page, for the editions that use a GPU this one cannot (CUDA, DirectML, ROCm), or a C23 portable download URL. */
export async function openDownloadPage(url?: string): Promise<void> {
  if (isTauri()) await invoke('open_download_page', url ? { url } : undefined);
}

/** A portable copy's data folder in the system's file manager; the host knows the folder. */
export async function revealDataFolder(): Promise<void> {
  if (isTauri()) await invoke('reveal_data_folder');
}

/** Another copy of LocalSR was started from another place while this one runs. */
export interface SecondCopy {
  other_path: string;
  own_path: string;
}

export async function listenForSecondCopy(
  handler: (copy: SecondCopy) => void,
): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  return listen<SecondCopy>('second-copy', (event) => handler(event.payload));
}

/** In-app tutorial for loading a custom checkpoint file. */
export async function openPrivacyPage(): Promise<void> {
  if (isTauri()) await invoke('open_privacy_page');
}

export async function openLicencesPage(): Promise<void> {
  if (isTauri()) await invoke('open_licences_page');
}

export async function openSourcePage(): Promise<void> {
  if (isTauri()) await invoke('open_source_page');
}

export async function openReleaseNotesPage(): Promise<void> {
  if (isTauri()) await invoke('open_release_notes_page');
}

/** Opens the public board's own page; the host refuses any other address. */
export async function openLeaderboardPage(url: string): Promise<void> {
  if (isTauri()) await invoke('open_leaderboard_page', { url });
}

export async function openCustomModelTutorial(): Promise<void> {
  if (isTauri()) await invoke('open_custom_model_tutorial');
}

export async function openIntelMacHelp(): Promise<void> {
  if (isTauri()) await invoke('open_intel_mac_help');
}

/** Open ffmpeg.org's download page; installing FFmpeg stays the user's own action. */
export async function openFfmpegDownloadPage(): Promise<void> {
  if (isTauri()) await invoke('open_ffmpeg_download_page');
}

export interface FfmpegInstallHint {
  command: string;
  note: string;
  system: string;
}

export async function ffmpegInstallHint(): Promise<FfmpegInstallHint | null> {
  if (!isTauri()) return null;
  return invoke<FfmpegInstallHint>('ffmpeg_install_hint');
}

/** Open a terminal with the install command typed in; the user runs it. */
export async function openTerminalWithInstallCommand(command: string): Promise<void> {
  if (isTauri()) await invoke('open_terminal_with_install_command', { command });
}

export async function chooseExternalFFmpeg(current: string): Promise<string | null> {
  if (!isTauri()) return null;
  return invoke<string | null>('choose_external_ffmpeg', { current });
}

/** What an FFmpeg the host found or the user picked can do, from running it once. */
export interface FfmpegCheck {
  ok: boolean;
  path: string;
  version: string;
  h264: boolean;
  hevc: boolean;
  prores: boolean;
  error: string;
}

/** Run that FFmpeg once, on the user's click, to see whether it writes H.264 and HEVC. */
export async function checkExternalFFmpeg(path: string): Promise<FfmpegCheck> {
  return invoke<FfmpegCheck>('check_external_ffmpeg', { path });
}

interface RawCompareVideoSources {
  playback_note: string;
  video_path: string;
  video_url?: string | null;
  width: number;
  height: number;
  duration: number;
  window_start?: number | null;
  full_duration?: number | null;
  slots: {
    x: number;
    y: number;
    width: number;
    height: number;
    fps: number;
    duration: number;
    frames: number;
    audio_path: string;
    audio_url?: string | null;
  }[];
}

function resolveCompareVideoSources(result: RawCompareVideoSources): CompareVideoSources {
  const window =
    typeof result.window_start === 'number' && typeof result.full_duration === 'number'
      ? { window_start: result.window_start, full_duration: result.full_duration }
      : {};
  return {
    ...window,
    playback_note: result.playback_note,
    video_url: result.video_url ?? (result.video_path ? convertFileSrc(result.video_path) : ''),
    width: result.width,
    height: result.height,
    duration: result.duration,
    slots: result.slots.map((slot) => ({
      x: slot.x,
      y: slot.y,
      width: slot.width,
      height: slot.height,
      fps: slot.fps,
      duration: slot.duration,
      frames: slot.frames,
      audio_url: slot.audio_url ?? (slot.audio_path ? convertFileSrc(slot.audio_path) : ''),
    })),
  };
}

export const prepareVideoComparison = async (
  mediaId: string,
  requestId: string,
  forceCompatible = false,
  resultId?: string,
  deferConversion = false,
  playhead = 0,
): Promise<VideoComparisonSources> => {
  const paths = await invoke<{
    playback_note: string;
    original_path: string;
    enhanced_path: string;
    original_url?: string | null;
    enhanced_url?: string | null;
    combined?: RawCompareVideoSources | null;
    window_start?: number;
    full_duration?: number;
  }>('prepare_video_comparison', {
    mediaId,
    requestId,
    forceCompatible,
    resultId,
    deferConversion,
    // A webview needs frame callbacks as well as codec support to present
    // an exact pair from independent decoders.
    playbackCodecs:
      typeof HTMLVideoElement.prototype.requestVideoFrameCallback === 'function'
        ? playbackCodecs()
        : [],
    playhead,
  });
  return {
    playback_note: paths.playback_note,
    original_url: paths.original_url ?? convertFileSrc(paths.original_path),
    // Empty before a job finishes: the player then shows the source alone.
    enhanced_url:
      paths.enhanced_url ?? (paths.enhanced_path ? convertFileSrc(paths.enhanced_path) : ''),
    combined: paths.combined ? resolveCompareVideoSources(paths.combined) : undefined,
    window_start: paths.window_start,
    full_duration: paths.full_duration,
  };
};
/** One combined playback copy and per-side crop/audio descriptors for a Compare generation. */
export const prepareCompareVideo = async (
  generation: number,
  requestId: string,
  forceCompatible = false,
  deferConversion = false,
  playhead = 0,
): Promise<CompareVideoSources> => {
  // The host makes the 10 s window that holds the playhead.
  const result = await invoke<RawCompareVideoSources>('prepare_compare_video', {
    generation,
    requestId,
    forceCompatible,
    deferConversion,
    playhead,
  });
  return resolveCompareVideoSources(result);
};
export const cancelVideoComparison = (requestId: string): Promise<void> =>
  invoke('cancel_video_comparison', { requestId });
export const listenVideoComparisonProgress = (
  callback: (data: VideoComparisonProgress) => void,
): Promise<UnlistenFn> =>
  listen<VideoComparisonProgress>('video-comparison-progress', (event) => callback(event.payload));
export const refreshCapabilities = (): Promise<void> => invoke('refresh_capabilities');
export const clearDeviceCrash = (deviceId: string, family?: string): Promise<void> =>
  invoke('clear_device_crash', { deviceId, family: family ?? null });
/** With a pair, both targets ("original" or a job id of this image) are decoded
 * into the runtime's pair slots; without one, the newest result is decoded alone. */
export const requestImageComparison = (
  mediaId: string,
  pair?: { showing: string; against: string },
): Promise<void> =>
  pair
    ? invoke('request_image_comparison', { mediaId, showing: pair.showing, against: pair.against })
    : invoke('request_image_comparison', { mediaId });
export const listAllMediaResults = (): Promise<MediaResults[]> => invoke('list_all_media_results');
export const requestCompare = (picks: ComparePick[]): Promise<number> =>
  invoke('request_compare', { picks });
export const setCompareMenuMode = (active: boolean): Promise<void> =>
  invoke('set_compare_menu_mode', { active });
export const listMediaResults = (
  mediaId: string,
  limit = 50,
  before: string | null = null,
): Promise<MediaResults> => invoke('list_media_results', { mediaId, limit, before });
export const startModelTrials = (
  mediaId: string,
  modelIds: string[],
  baseSettings: StartBatchInput,
): Promise<string[]> => invoke('start_model_trials', { mediaId, modelIds, baseSettings });
export const estimateModelTrials = (
  mediaId: string,
  modelIds: string[],
  baseSettings: StartBatchInput,
): Promise<TrialEstimate[]> => invoke('estimate_model_trials', { mediaId, modelIds, baseSettings });
/** Seconds Start would take for these files, from earlier measured runs; null when unknown. */
export const estimateStart = (
  mediaIds: string[],
  input: StartBatchInput,
): Promise<Estimate | number | null> =>
  isTauri()
    ? invoke('estimate_start', { mediaIds, input, estimateV1: true })
    : Promise.resolve(null);
/** Seconds the edit Start would queue takes, from earlier finished edits; null when unknown. */
export const estimateEdit = (input: StartEditInput): Promise<Estimate | number | null> =>
  isTauri() ? invoke('estimate_edit', { input, estimateV1: true }) : Promise.resolve(null);
export const modelTimes = (device: string, mediaId?: string): Promise<ModelTimeAnswer[]> =>
  isTauri() ? invoke('model_times', { device, mediaId: mediaId ?? null }) : Promise.resolve([]);
export const improveEstimate = (scope: ImproveEstimateScope): Promise<string> =>
  invoke('improve_estimate', { scope });
export const cancelImproveEstimate = (): Promise<void> => invoke('cancel_improve_estimate');
export const cancelJobsForMedia = (mediaId: string, keepPartial = false): Promise<void> =>
  invoke('cancel_jobs_for_media', { mediaId, keepPartial });
export const probePath = (path: string): Promise<void> => invoke('probe_path', { path });
export const downloadModel = (modelId: string, acceptedTerms: boolean): Promise<void> =>
  invoke('download_model', { modelId, acceptedTerms });
export const removeModel = (modelId: string): Promise<void> => invoke('remove_model', { modelId });
export const cancelDownload = (modelId: string): Promise<void> =>
  invoke('cancel_download', { modelId });
export const importCatalogModel = (
  modelId: string,
  sourcePath: string,
  acceptedTerms: boolean,
): Promise<void> => invoke('import_catalog_model', { modelId, sourcePath, acceptedTerms });
export const saveRecipe = (recipe: Recipe): Promise<void> => invoke('save_recipe', { recipe });
export const deleteRecipe = (id: string): Promise<void> => invoke('delete_recipe', { id });
/**
 * Opens a numbered PNG or TIFF sequence as one video, in the host's own dialog: a folder, or
 * (with `firstFrame`) its first frame.
 */
export const importImageSequence = (firstFrame: boolean): Promise<void> =>
  invoke('import_image_sequence', { firstFrame });
/** Sets the rate of an image sequence; `null` takes the override off, back to the sequence's own. */
export const setImageSequenceFps = (mediaId: string, fps: number | null): Promise<void> =>
  invoke('set_image_sequence_fps', { mediaId, fps });
/** Starts building a low-resolution MP4 playback copy for an image sequence (C16). */
export const makeSequenceProxy = (mediaId: string): Promise<SequenceProxyStatus> =>
  invoke('make_sequence_proxy', { mediaId });
/** Cancels an in-progress image sequence playback proxy build (C16). */
export const cancelSequenceProxy = (mediaId: string): Promise<void> =>
  invoke('cancel_sequence_proxy', { mediaId });

const PLAYBACK_URL_SCHEME = /^(?:https?:\/\/|asset:|blob:|data:)/i;

/**
 * Converts a local sequence-proxy filesystem path (used on Windows) into a Tauri
 * asset-protocol URL while preserving existing HTTP, asset, blob, and data URLs.
 */
export function resolveSequenceProxyUrl(source: string): string {
  if (!source || PLAYBACK_URL_SCHEME.test(source)) return source;
  if (!isTauri()) return source;
  return convertFileSrc(source);
}
export const openResult = (path: string): Promise<void> => invoke('open_result', { path });
export const revealResult = (path: string): Promise<void> => invoke('reveal_result', { path });
export const saveResultAs = (path: string): Promise<{ name: string } | null> =>
  invoke('save_result_as', { path });
export const revealSavedCopy = (): Promise<void> => invoke('reveal_saved_copy');
/** Adds a finished result as an input and selects it; the host checks the path like Reveal does. */
export const useResultAsInput = (path: string): Promise<string> =>
  invoke('use_result_as_input', { path });
export const openBugReport = (url: string): Promise<void> => invoke('open_bug_report', { url });
export const diagnosticSummary = (localTimings = false): Promise<string> =>
  invoke('diagnostic_summary', { localTimings });
export const openOutputDirectory = (): Promise<void> => invoke('open_output_directory');
export const previewOutputName = async (
  pattern: string,
  mediaId: string | null,
): Promise<{ name: string }> => {
  await pendingSave;
  return invoke<{ name: string }>('preview_output_name', { pattern, mediaId });
};
export const takeLaunchIntents = (): Promise<LaunchIntent[]> => invoke('take_launch_intents');
export const integrationStatus = (): Promise<IntegrationStatus> => invoke('integration_status');
export const installIntegrations = (): Promise<IntegrationStatus> => invoke('install_integrations');
export const uninstallIntegrations = (): Promise<IntegrationStatus> =>
  invoke('uninstall_integrations');

export async function listenForWorker(
  handler: (message: WorkerEnvelope) => void,
): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  // The host forwards a message the engine sent without data as null.
  return listen<WorkerEnvelope>('worker-message', (event) =>
    handler({ ...event.payload, data: event.payload.data ?? {} }),
  );
}

export async function listenForStateChange(handler: () => void): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  return listen('state-changed', handler);
}

export async function listenForNativeMenu(handler: (action: string) => void): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  return listen<string>('native-menu-action', (event) => handler(event.payload));
}

export interface FileDropPosition {
  x: number;
  y: number;
}

/** Files dragged from Finder, Explorer or a file manager onto the LocalSR window. */
export async function listenForFileDrops(handlers: {
  hover: (active: boolean, position?: FileDropPosition, paths?: string[]) => void;
  drop: (paths: string[], position?: FileDropPosition) => void;
}): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  const { getCurrentWebview } = await import('@tauri-apps/api/webview');
  const toCssPosition = (position?: { x: number; y: number }): FileDropPosition | undefined => {
    if (!position || !Number.isFinite(position.x) || !Number.isFinite(position.y)) return undefined;
    // WebView2 (Windows) passes physical pixels from ScreenToClient; WKWebView (macOS) and
    // WebKitGTK (Linux) pass logical points/pixels in wry even though Tauri wraps them as PhysicalPosition.
    const scale = systemPlatform() === 'windows' ? window.devicePixelRatio || 1 : 1;
    return { x: position.x / scale, y: position.y / scale };
  };
  return getCurrentWebview().onDragDropEvent((event) => {
    const payload = event.payload;
    if (payload.type === 'enter' || payload.type === 'over') {
      handlers.hover(
        true,
        toCssPosition(payload.position),
        'paths' in payload ? payload.paths : undefined,
      );
    } else if (payload.type === 'leave') {
      handlers.hover(false);
    } else if (payload.type === 'drop') {
      handlers.hover(false);
      if (payload.paths.length) handlers.drop(payload.paths, toCssPosition(payload.position));
    }
  });
}

export async function listenForLaunchIntent(handler: () => void): Promise<UnlistenFn> {
  if (!isTauri()) return () => {};
  return listen('launch-intent-available', handler);
}

/** The licence page of a model, or of one part of a bundle (`part` names it). */
export async function openModelLicense(modelId: string, part?: string): Promise<void> {
  if (isTauri()) await invoke('open_model_license', { modelId, part });
}

export async function openModelSource(modelId: string): Promise<void> {
  if (isTauri()) await invoke('open_model_license', { modelId, source: true });
}

/** Opens the page of the source of an example picture; the host knows the pages by id. */
export async function openExampleSource(sourceId: string): Promise<void> {
  if (isTauri()) await invoke('open_example_source', { sourceId });
}

/**
 * The speeds this computer has measured for a device, and the typical time of finished video,
 * interpolation and edit jobs on it. Nothing in a browser, and nothing from an engine that
 * cannot say: the library then shows the Benchmark's times only.
 */
export async function modelSpeeds(device: string): Promise<ModelSpeedsAnswer> {
  if (!isTauri()) return NO_SPEEDS;
  try {
    const answer = await invoke<Partial<ModelSpeedsAnswer> | null>('model_speeds', { device });
    return { speeds: answer?.speeds ?? [], runs: answer?.runs ?? [] };
  } catch {
    return NO_SPEEDS;
  }
}

/**
 * Weight-free photo bundle memory admission preview answered by the worker's own planners
 * (`photo_plan_request`). Returns null in a browser or when the engine does not support it.
 */
export async function photoPlanPreview(
  device: string,
  outputWidth?: number,
  outputHeight?: number,
): Promise<PhotoPlanPreview | null> {
  if (!isTauri() || !device) return null;
  try {
    const answer = await invoke<Partial<PhotoPlanPreview> | null>('photo_plan_preview', {
      device,
      ...(outputWidth && outputWidth > 0 ? { outputWidth } : {}),
      ...(outputHeight && outputHeight > 0 ? { outputHeight } : {}),
    });
    if (!answer?.available) return null;
    return {
      available: true,
      device: answer.device ?? device,
      busy: Boolean(answer.busy),
      models: answer.models ?? [],
    };
  } catch {
    return null;
  }
}

export interface UpdateStatus {
  configured: boolean;
  managed_by_store: boolean;
  /** The .deb: apt installs new versions, the app only reports them. */
  managed_by_package_manager: boolean;
  /** A portable copy: the app only reports new versions; the new zip comes from the download page. */
  portable?: boolean;
  channel: string;
  target: string;
  stage: string;
  version: string;
  notes: string;
  discover_url?: string;
  skipped_version?: string;
  size: number;
  downloaded: number;
  message: string;
  settings_recovery: boolean;
  recovery_restart_required?: boolean;
}
export const updateStatus = (): Promise<UpdateStatus> => invoke('update_status');
export const skipUpdate = (): Promise<UpdateStatus> => invoke('skip_update');
export const openUpdateDiscover = (): Promise<void> => invoke('open_update_discover');
export const openStoreUpdates = (): Promise<void> => invoke('open_store_updates');
export const checkUpdate = (channel: string): Promise<UpdateStatus> =>
  invoke('check_update', { channel });
export const checkUpdateAtLaunch = (channel: string): Promise<UpdateStatus> =>
  invoke('check_update_at_launch', { channel });
export const downloadUpdate = (): Promise<void> => invoke('download_update');
export const installUpdate = (): Promise<void> => invoke('install_update');
export const cancelUpdate = (): Promise<void> => invoke('cancel_update');
export const discardUpdate = (): Promise<void> => invoke('discard_update');
export const setUpdateChannel = (channel: string): Promise<void> =>
  invoke('set_update_channel', { channel });
export const recoverUpdateSettings = (): Promise<void> => invoke('recover_update_settings');
export const listenForUpdates = (callback: (status: UpdateStatus) => void): Promise<UnlistenFn> =>
  listen<UpdateStatus>('update-status', (event) => callback(event.payload));

export const requestCompareRegions = (
  generation: number,
  regions: (import('./compareRegions').Region | null)[],
): Promise<void> => invoke('request_compare_regions', { generation, regions });
export const clearCompareRegions = (): Promise<void> => invoke('clear_compare_regions');
export const requestPreviewRegions = (
  mediaId: string,
  generation: number,
  regions: import('./compareRegions').PreviewRegions,
): Promise<void> => invoke('request_preview_regions', { mediaId, generation, regions });
/** @public The preview patch's request, sent by the patch view (task P6). */
export const requestPatchPreview = (request: {
  mediaId: string;
  slot: 'a' | 'b';
  region: import('./types').PatchRegion;
  frameIndex?: number | null;
  input: import('./types').StartBatchInput;
  replace?: import('./types').PatchReplace | null;
  alternative?: string | null;
  alternativeOffers?: string[] | null;
  stageLimit?: number | null;
  force?: boolean;
}): Promise<void> =>
  invoke('request_patch_preview', {
    mediaId: request.mediaId,
    slot: request.slot,
    region: request.region,
    frameIndex: request.frameIndex ?? null,
    input: request.input,
    replace: request.replace ?? null,
    alternative: request.alternative ?? null,
    ...(request.alternativeOffers?.length ? { alternativeOffers: request.alternativeOffers } : {}),
    stageLimit: request.stageLimit ?? null,
    force: request.force ?? false,
  });
/** @public The preview patch's Stop, wired by the patch view (task P6). */
export const cancelPatchPreview = (slot: 'a' | 'b'): Promise<void> =>
  invoke('cancel_patch_preview', { slot });
export const clearPreviewRegions = (): Promise<void> => invoke('clear_preview_regions');
/** A crop that did not load or did not come, for the problem report's crop trace (#230). */
export const notePreviewCrop = (
  kind: 'pane_load_failed' | 'pane_missing',
  detail: string,
): Promise<void> => invoke('note_preview_crop', { kind, detail });

export interface StoredCrashReport {
  id: string;
  report: { message: string; os: string; [key: string]: unknown };
}
export const listCrashReports = (): Promise<StoredCrashReport[]> =>
  isTauri() ? invoke('list_crash_reports') : Promise.resolve([]);
export const deleteCrashReport = (id: string): Promise<void> =>
  invoke('delete_crash_report', { id });
export const deleteAllCrashReports = (): Promise<void> => invoke('delete_all_crash_reports');
export const recordFrontendError = (message: string, stack: string): Promise<void> =>
  isTauri() ? invoke('record_frontend_error', { message, stack }) : Promise.resolve();
