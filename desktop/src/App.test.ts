// @vitest-environment jsdom

import { emptyUpdateStatus, updateDialogOpen, updateState } from './lib/updates';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';

import App from './App.svelte';
import {
  LIBRARY_LINK as LIBRARY_LINK_NOW,
  chooseContent,
  cleanUpGroup,
  footPlanTitle,
  openAdvancedSettings,
  openFixOptions,
  openPhotoPreview,
  openRestoreLibrary,
  openUpscalerLibrary,
  pickKandinskyQ8,
  pickUpscaler,
  tryUpscalerOnPhoto,
} from './testing/green1';
import {
  green2Content,
  green2CustomLine,
  green2PlanLine,
  green2PreviewButton,
  green2Upscale,
  green2UpscalerName,
  openGreen2Advanced,
  openGreen2FixLibrary,
  openGreen2UpscalerLibrary,
  queryGreen2PreviewButton,
  openGreen2FixTray,
  openGreen2PatchPreview,
  tryGreen2Candidate,
  useGreen2Upscaler,
} from './testing/green2';
import { demoSnapshot } from './lib/demo';
import { fileManagerName, systemPlatform } from './lib/platform';
import { progressBytes } from './lib/downloadProgress';
import { formatBytes } from './lib/format';
import { modelDisplayName } from './lib/modelNames';
import { PROMPT_EXAMPLES, PROMPT_EXAMPLE_FAMILIES, examplesFor } from './lib/promptExamples';
import { applyWorkerEnvelope } from './lib/workerEvents';
import type { RepairStroke } from './lib/maskPaint';
import type {
  AppSnapshot,
  ComparePick,
  DeviceInfo,
  EngineDownloadStatus,
  JobRecord,
  LaunchIntent,
  MediaItem,
  MediaResults,
  ModelMoveProgress,
  Recipe,
  ResultSummary,
  StartBatchInput,
  StartEditInput,
  TrialEstimate,
  UiSettings,
  WorkerEnvelope,
} from './lib/types';

/** One finished attempt of an image, as list_media_results reports it. */
function row(id: string, overrides: Partial<ResultSummary> = {}): ResultSummary {
  return {
    job_id: id,
    completed_at: 1_700_000_000_000,
    status: 'completed',
    kind: 'upscale',
    output_path: `/out/${id}.png`,
    output_name: `${id}.png`,
    available: true,
    model_id: id,
    model_label: id,
    scale: 4,
    prompt: '',
    max_dimension: 0,
    stages: [],
    notes: '',
    elapsed_seconds: 12,
    ui: null,
    ...overrides,
  };
}

function historyOf(mediaId: string, rows: ResultSummary[]): MediaResults {
  const saved = rows.filter((result) => result.status === 'completed');
  const available = saved.filter((result) => result.available);
  return {
    media_id: mediaId,
    results: rows,
    total_count: rows.length,
    completed_count: saved.length,
    available_count: available.length,
    default_result_id: available[0]?.job_id ?? null,
    next_before: null,
  };
}

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => true),
  bootstrap: vi.fn(),
  refreshSnapshot: vi.fn(),
  getCacheSize: vi.fn(async () => 0),
  clearCache: vi.fn(async () => 0),
  setRunLowPriority: vi.fn(async () => undefined),
  chooseMediaFiles: vi.fn(async (): Promise<string[]> => []),
  chooseMediaFolder: vi.fn(
    async (): Promise<{ paths: string[]; outputDirectory: string } | null> => null,
  ),
  chooseOutputDirectory: vi.fn(async () => null),
  chooseModelDirectory: vi.fn(async (): Promise<string | null> => null),
  setModelDirectory: vi.fn(async (_path: string): Promise<void> => undefined),
  resetModelDirectory: vi.fn(async (): Promise<void> => undefined),
  listenForModelMove: vi.fn(async (_handler: (progress: ModelMoveProgress) => void) => () => {}),
  dismissGpuDownloadNotice: vi.fn(async (): Promise<void> => undefined),
  dismissLinuxMenuPrompt: vi.fn(async (): Promise<void> => undefined),
  installLinuxMenu: vi.fn(async (): Promise<void> => undefined),
  uninstallLinuxMenu: vi.fn(async (): Promise<void> => undefined),
  refreshEngineCatalog: vi.fn(async () => []),
  installEngine: vi.fn(async (_backend: string): Promise<void> => undefined),
  cancelEngineInstall: vi.fn(async (): Promise<void> => undefined),
  useEngine: vi.fn(async (_backend: string): Promise<void> => undefined),
  removeEngine: vi.fn(async (_id: string): Promise<void> => undefined),
  chooseEngineManifest: vi.fn(async (): Promise<string | null> => null),
  importEngine: vi.fn(async (_path: string): Promise<void> => undefined),
  listenForEngineStatus: vi.fn(
    async (_handler: (status: EngineDownloadStatus) => void): Promise<() => void> =>
      () =>
        undefined,
  ),
  chooseCustomModel: vi.fn(async () => null),
  checkpointConsent: vi.fn(async (_path: string, _allow?: boolean) => false),
  addMedia: vi.fn(async (_paths: string[], _replace: boolean): Promise<string[]> => []),
  addRequestMedia: vi.fn(async (_paths: string[], _launchId?: string): Promise<string[]> => []),
  approveUntrustedLaunchRequest: vi.fn(async (_requestId: string): Promise<string[]> => []),
  dismissUntrustedLaunchRequest: vi.fn(async (_requestId: string): Promise<void> => undefined),
  selectMedia: vi.fn(async (_id: string): Promise<void> => undefined),
  getStepStrokes: vi.fn(async (_id: string, _step: string): Promise<RepairStroke[]> => []),
  setStepStrokes: vi.fn(
    async (_id: string, _step: string, _strokes: RepairStroke[]): Promise<void> => undefined,
  ),
  removeMedia: vi.fn(async () => undefined),
  clearMedia: vi.fn(async () => undefined),
  clearResults: vi.fn(async () => undefined),
  saveSettings: vi.fn(async (_settings: UiSettings): Promise<void> => undefined),
  planJob: vi.fn(async () => []),
  systemAccent: vi.fn(async () => null),
  recordFrontendError: vi.fn(async (_message: string, _stack: string): Promise<void> => undefined),
  setPreference: vi.fn(
    async (
      _name: string,
      _value:
        | boolean
        | UiSettings['appearance']
        | UiSettings['interface_scale']
        | NonNullable<UiSettings['contrast']>
        | NonNullable<UiSettings['viewer_background']>
        | NonNullable<UiSettings['preview_patch']>
        | NonNullable<UiSettings['accent']>
        | UiSettings['stopped_job_result'],
    ): Promise<void> => undefined,
  ),
  listCrashReports: vi.fn(
    async (): Promise<{ id: string; report: { message: string; os: string } }[]> => [],
  ),
  deleteCrashReport: vi.fn(async (_id: string) => {}),
  deleteAllCrashReports: vi.fn(async () => {}),
  setPrivacyChoice: vi.fn(
    async (_choices: {
      appearance: UiSettings['appearance'];
      colourBlindPalette: boolean;
      contrast: NonNullable<UiSettings['contrast']>;
      showInMenuBar: boolean | null;
      completionSound: boolean;
      checkAtLaunch: boolean;
      anonymousCount: boolean;
      crashReports: boolean;
    }): Promise<void> => undefined,
  ),
  startJobs: vi.fn(async (_input: StartBatchInput) => undefined),
  cancelJobs: vi.fn(async (_keepPartial?: boolean) => undefined),
  retryEngine: vi.fn(async (): Promise<void> => undefined),
  retryJobOnCpu: vi.fn(async (_jobId: string): Promise<void> => undefined),
  startBenchmark: vi.fn(async () => undefined),
  exportBenchmark: vi.fn(async () => true),
  fetchBenchmarkLeaderboard: vi.fn(async () => ({
    status: 'endpoint_not_configured' as const,
    message: '',
    entries: [],
  })),
  submitBenchmarkLeaderboard: vi.fn(async () => ({
    status: 'endpoint_not_configured' as const,
    message: '',
  })),
  cancelVideoComparison: vi.fn(async () => {}),
  listenVideoComparisonProgress: vi.fn(async () => () => {}),
  prepareVideoComparison: vi.fn(async () => ({
    original_url: 'asset://localhost/original.mp4',
    enhanced_url: 'asset://localhost/enhanced.mp4',
  })),
  requestImageComparison: vi.fn(
    async (_mediaId: string, _pair?: { showing: string; against: string }): Promise<void> =>
      undefined,
  ),
  listMediaResults: vi.fn(async (mediaId: string): Promise<MediaResults> => historyOf(mediaId, [])),
  listAllMediaResults: vi.fn(async (): Promise<MediaResults[]> => []),
  prepareCompareVideo: vi.fn(async () => ({
    video_url: 'asset://localhost/compare.webm',
    width: 1280,
    height: 1444,
    duration: 4,
    slots: [
      { x: 0, y: 0, width: 1280, height: 720, fps: 15, duration: 4, frames: 60, audio_url: '' },
      { x: 0, y: 724, width: 1280, height: 720, fps: 60, duration: 4, frames: 240, audio_url: '' },
    ],
  })),
  requestCompare: vi.fn(async (_picks: ComparePick[]): Promise<void> => undefined),
  requestPreviewRegions: vi.fn(async () => undefined),
  requestPatchPreview: vi.fn(async (_request: Record<string, unknown>): Promise<void> => undefined),
  cancelPatchPreview: vi.fn(async (_slot: string): Promise<void> => undefined),
  requestDiagnosis: vi.fn(async (_mediaId: string): Promise<void> => undefined),
  useSuggestion: vi.fn(async (_planId: string): Promise<void> => undefined),
  undoSuggestion: vi.fn(async (): Promise<void> => undefined),
  clearPreviewRegions: vi.fn(async () => undefined),
  startModelTrials: vi.fn(
    async (_mediaId: string, _modelIds: string[], _base: StartBatchInput): Promise<string[]> => [],
  ),
  estimateModelTrials: vi.fn(
    async (
      _mediaId: string,
      _modelIds: string[],
      _base: StartBatchInput,
    ): Promise<TrialEstimate[]> => [],
  ),
  estimateStart: vi.fn(
    async (_mediaIds: string[], _input: StartBatchInput): Promise<number | null> => null,
  ),
  estimateEdit: vi.fn(async (_input: StartEditInput): Promise<number | null> => null),
  cancelJobsForMedia: vi.fn(
    async (_mediaId: string, _keepPartial?: boolean): Promise<void> => undefined,
  ),
  refreshCapabilities: vi.fn(async () => undefined),
  probePath: vi.fn(async (_path: string): Promise<void> => undefined),
  detectExternalFFmpeg: vi.fn(async (): Promise<string[]> => []),
  chooseExternalFFmpeg: vi.fn(async (): Promise<string | null> => null),
  openFfmpegDownloadPage: vi.fn(async () => undefined),
  openDownloadPage: vi.fn(async () => undefined),
  openCustomModelTutorial: vi.fn(async () => undefined),
  ffmpegInstallHint: vi.fn(async () => null),
  openTerminalWithInstallCommand: vi.fn(async () => undefined),
  downloadModel: vi.fn(async (_id: string, _accepted: boolean) => undefined),
  cancelDownload: vi.fn(async (_id: string) => undefined),
  removeModel: vi.fn(async () => undefined),
  importCatalogModel: vi.fn(async () => undefined),
  startEdit: vi.fn(async () => undefined),
  openEditLink: vi.fn(async () => undefined),
  chooseEditRuntime: vi.fn(async (): Promise<string | null> => null),
  chooseEditModelFile: vi.fn(
    async (
      _role: 'diffusion' | 'text_encoder' | 'vision' | 'vae',
    ): Promise<{ path: string; size_bytes: number; detected_family?: string | null } | null> =>
      null,
  ),
  saveCustomEditModel: vi.fn(async () => undefined),
  saveRecipe: vi.fn(async (_recipe: Recipe) => undefined),
  deleteRecipe: vi.fn(async () => undefined),
  updateStatus: vi.fn(async () => ({
    managed_by_store: false,
    configured: false,
    channel: 'beta',
    target: '',
    stage: 'idle',
    version: '',
    notes: '',
    size: 0,
    downloaded: 0,
    message: '',
    settings_recovery: false,
  })),
  listenForUpdates: vi.fn(async () => () => {}),
  checkUpdateAtLaunch: vi.fn(async () => ({
    managed_by_store: false,
    configured: false,
    channel: 'beta',
    target: '',
    stage: 'idle',
    version: '',
    notes: '',
    size: 0,
    downloaded: 0,
    message: '',
    settings_recovery: false,
  })),
  openModelLicense: vi.fn(async () => undefined),
  openModelSource: vi.fn(async () => undefined),
  openExampleSource: vi.fn(async () => undefined),
  modelSpeeds: vi.fn(
    async () => ({ speeds: [], runs: [] }) as import('./lib/modelTime').ModelSpeedsAnswer,
  ),
  openResult: vi.fn(async () => undefined),
  importImageSequence: vi.fn(async (_firstFrame: boolean) => undefined),
  findMarks: vi.fn(
    async (_id: string, _sensitivity: number): Promise<import('./lib/types').FoundSummary> => ({
      count: 0,
      marks: [],
      seconds: 0,
      rev: 0,
      marks_per_megapixel: 0,
      many: false,
    }),
  ),
  cancelFindMarks: vi.fn(async () => undefined),
  getFoundMask: vi.fn(async (_id: string): Promise<string | null> => null),
  getFoundMarks: vi.fn(async (_id: string): Promise<import('./lib/types').FoundMark[]> => []),
  clearFoundMarks: vi.fn(async (_id: string) => undefined),
  textDetect: vi.fn(
    async (_id: string, _sensitivity?: number): Promise<import('./lib/types').TextLines> => ({
      lines: [],
      width: 640,
      height: 480,
    }),
  ),
  cancelTextDetect: vi.fn(async () => undefined),
  setImageSequenceFps: vi.fn(async (_mediaId: string, _fps: number | null) => undefined),
  openUserGuide: vi.fn(async () => undefined),
  useResultAsInput: vi.fn(async (): Promise<string> => 'new-input'),
  revealResult: vi.fn(async () => undefined),
  diagnosticSummary: vi.fn(async () => 'LocalSR diagnostics'),
  openBugReport: vi.fn(async (_url: string) => undefined),
  openOutputDirectory: vi.fn(async () => undefined),
  takeLaunchIntents: vi.fn(async (): Promise<LaunchIntent[]> => []),
  integrationStatus: vi.fn(async () => ({
    platform: 'macos',
    installed: false,
    summary: 'Optional file-manager actions are not installed.',
    command_name: 'localsr-next',
  })),
  installIntegrations: vi.fn(),
  uninstallIntegrations: vi.fn(),
  listenForWorker: vi.fn(
    async (
      _callback: (message: { type: string; data: Record<string, unknown> }) => void,
    ): Promise<() => void> =>
      () =>
        undefined,
  ),
  listenForStateChange: vi.fn(async (_callback: () => void) => () => undefined),
  listenForNativeMenu: vi.fn(async (_handler: (action: string) => void) => () => undefined),
  listenForLaunchIntent: vi.fn(async (_handler: () => void) => () => undefined),
  listenForSecondCopy: vi.fn(
    async (_handler: (copy: { other_path: string; own_path: string }) => void) => () => undefined,
  ),
  revealDataFolder: vi.fn(async () => undefined),
  listenForFileDrops: vi.fn(
    async (_handlers: { hover: (active: boolean) => void; drop: (paths: string[]) => void }) =>
      () =>
        undefined,
  ),
}));

vi.mock('./lib/api', () => api);

const planFetch = vi.hoisted(() => ({
  mock: vi.fn(),
  defaultImpl: undefined as
    | ((
        snapshot: AppSnapshot,
        settings: UiSettings,
        options?: {
          using_temporal_video?: boolean | null;
          selected_video_model_id?: string | null;
          edit_model_id?: string | null;
          has_audio?: boolean | null;
          masked_steps?: string[];
        },
      ) => Promise<import('./lib/plan').PlanStage[]>)
    | undefined,
}));

vi.mock('./lib/jobPlanClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./lib/jobPlanClient')>();
  const { isRestoreTask, resolvePlan } = await import('./lib/plan');
  const { editSpeedAddon } = await import('./lib/editing');
  const defaultFetchPlan: NonNullable<typeof planFetch.defaultImpl> = async (
    snapshot,
    settings,
    options = {},
  ) => {
    const videoId = options.selected_video_model_id ?? settings.selected_video_model_id;
    const selectedVideoModel = snapshot.catalog.video_models.find(
      (model) => model.model_id === videoId,
    );
    const editId = options.edit_model_id ?? settings.edit_model_id;
    const editModel =
      editId === '__custom__'
        ? (snapshot.edit.custom_model ?? undefined)
        : snapshot.edit.models.find((model) => model.model_id === editId);
    const editAddon = editSpeedAddon(
      editModel,
      snapshot.edit.addons,
      snapshot.engine?.features ?? [],
    );
    const usingTemporalVideo =
      options.using_temporal_video ??
      (settings.task === 'video' &&
        !isRestoreTask(settings) &&
        settings.selected_video_model_id !== 'frame_by_frame');
    return resolvePlan(snapshot, settings, {
      usingTemporalVideo,
      selectedVideoModel,
      editModel,
      editAddon,
      hasAudio: options.has_audio === null ? undefined : options.has_audio,
      maskedSteps: options.masked_steps ?? [],
      features: snapshot.engine?.features ?? [],
      stepModels: snapshot.edit.step_models ?? [],
    });
  };
  planFetch.defaultImpl = defaultFetchPlan;
  planFetch.mock.mockImplementation(defaultFetchPlan);
  return {
    ...actual,
    fetchPlan: planFetch.mock,
    createPlanClient: (fetch = planFetch.mock) => actual.createPlanClient(fetch),
  };
});

/** The link at the foot of a fix popover that opens the Model library. */
const LIBRARY_LINK = /^(All \d+ models|Open in the library)…$/;

/**
 * Opens the Model library from the Upscaler row: the row's list has `All N models…` at its
 * foot, while a video model or Same size's own file open it directly.
 */
async function openFromUpscalerRow(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(await screen.findByRole('button', { name: 'Change the upscaler' }));
  const all = screen.queryByRole('button', { name: LIBRARY_LINK });
  if (all) await user.click(all);
}

function readySnapshot(media: MediaItem[] = []): AppSnapshot {
  const snapshot = demoSnapshot();
  snapshot.media = media;
  snapshot.catalog.models.forEach((model) => (model.installed = true));
  snapshot.catalog.video_models.forEach((model) => (model.installed = true));
  snapshot.capabilities.devices = [
    {
      id: 'mps',
      type: 'mps',
      name: 'Apple GPU (Metal)',
      total_memory: 12 * 1024 ** 3,
      free_memory: 8 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [64, 128, 192],
    },
    {
      id: 'cpu',
      type: 'cpu',
      name: 'CPU',
      total_memory: 16 * 1024 ** 3,
      free_memory: 8 * 1024 ** 3,
      supports_fp16: false,
      is_integrated: false,
      recommended_tile_sizes: [64, 128],
    },
  ];
  snapshot.settings.device_id = 'mps';
  snapshot.engine = {
    protocol_version: 1,
    minimum_protocol_version: 1,
    engine_id: 'localsr.test',
    engine_version: '0.0.11-alpha',
    features: [
      'image',
      'image_multi_fix',
      'video_frame',
      'video_seedvr2',
      'video_interpolation',
      'video_audio_denoise',
    ],
    model_formats: ['.safetensors'],
    video_engines: ['spandrel_image', 'seedvr2'],
  };
  snapshot.runtime = {
    ...snapshot.runtime,
    worker: 'ready',
    status_title: 'Ready',
    status_detail: 'The isolated inference engine is ready.',
  };
  snapshot.engines = {
    ...snapshot.engines!,
    supported: false,
    active_backend: 'mps',
    active_engine_id: 'bundled',
    bundled_backend: 'mps',
    installed: [{ id: 'bundled', backend: 'mps', bundled: true, active: true, path: '' }],
    recommendation: { backend: 'mps', adapter_name: null },
    catalog: [],
  };
  return snapshot;
}

function image(id: string, selected = false): MediaItem {
  return {
    id,
    path: `/private/${id}.png`,
    name: `${id}.png`,
    kind: 'image',
    width: 640,
    height: 480,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,iVBORw0KGgo=',
    probe_status: 'ready',
    error: '',
    selected,
  };
}

function video(id: string, selected = false): MediaItem {
  return {
    ...image(id, selected),
    path: `/private/${id}.mp4`,
    name: `${id}.mp4`,
    kind: 'video',
    frame_count: 24,
    fps: 24,
    duration_seconds: 1,
  };
}

/**
 * The host answers a refresh with the settings it was last given: with Suggestions on, a settings
 * save is followed by one, and a mock that kept returning the first snapshot would undo it.
 */
function keepSavedSettings(snapshot: AppSnapshot): void {
  const live = structuredClone(snapshot);
  // What the window already saved on opening (the task it chose) is the host's by now.
  const saved = api.saveSettings.mock.calls.at(-1)?.[0];
  if (saved) live.settings = structuredClone(saved);
  api.saveSettings.mockImplementation(async (settings: UiSettings) => {
    live.settings = structuredClone(settings);
  });
  api.refreshSnapshot.mockImplementation(async () => structuredClone(live));
}

async function mountWith(snapshot: AppSnapshot): Promise<ReturnType<typeof userEvent.setup>> {
  api.bootstrap.mockResolvedValue(structuredClone(snapshot));
  api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
  render(App);
  // While idle the status bar shows what Start will produce, or the running downloads.
  await waitFor(() =>
    expect(document.querySelector('.status-copy strong')?.textContent ?? '').toMatch(
      snapshot.runtime.active_job_id ||
        !(snapshot.runtime.downloads?.length || snapshot.runtime.download_model_id)
        ? /^Ready/
        : /^Downloading /,
    ),
  );
  return userEvent.setup();
}

let nativeMenu: ((action: string) => void) | undefined;
let engineStatusHandler: ((status: EngineDownloadStatus) => void) | undefined;

/** Models and Performance live in the native menu bar; tests send its actions directly. */
async function chooseMenuItem(action: string): Promise<void> {
  await waitFor(() => expect(nativeMenu).toBeTruthy());
  nativeMenu!(action);
}

async function chooseTask(user: ReturnType<typeof userEvent.setup>, name: RegExp): Promise<void> {
  await user.click(screen.getByRole('button', { name }));
}

/** Presses the viewer's Preview button and waits until it reads pressed. */
async function openPatchPreview(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(screen.getByRole('button', { name: 'Preview on photo' }));
  // The head draws another button while the preview is on: ask again for it.
  await waitFor(() =>
    expect(
      screen.getByRole('button', { name: 'Preview on photo' }).getAttribute('aria-pressed'),
    ).toBe('true'),
  );
  // Saving the choice makes the app ask the host for its state: let that answer come first, so
  // it cannot undo what a test changes next.
  await waitFor(() => expect(api.refreshSnapshot).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 20));
}

async function openPlanSheet(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
  const trigger = document.querySelector('.foot-plan') as HTMLButtonElement;
  if (trigger.getAttribute('aria-expanded') !== 'true') {
    await user.click(trigger);
  }
  return screen.getByRole('group', { name: 'Plan' });
}

async function openFixPopover(
  user: ReturnType<typeof userEvent.setup>,
  name: string,
): Promise<HTMLElement> {
  const checkbox = screen.getByRole('checkbox', { name });
  const row = checkbox.closest('.fix-row')!;
  const trigger = within(row as HTMLElement).getByRole('button');
  if (trigger.getAttribute('aria-expanded') !== 'true') await user.click(trigger);
  return screen.getByRole('group', { name: `${name} options` });
}

async function openRestoreModel(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  const restore = screen.queryByRole('button', { name: 'Change the restore model' });
  if (restore) {
    await user.click(restore);
    return;
  }
  const selections = [
    ...screen
      .getByRole('group', { name: 'Fix' })
      .querySelectorAll<HTMLInputElement>('input:checked'),
  ];
  const name = selections.at(-1)?.closest('label')?.textContent?.trim();
  if (!name) throw new Error('No selected fix for the restore model');
  const popover = await openFixPopover(user, name);
  await user.click(within(popover).getByRole('button', { name: LIBRARY_LINK }));
}

async function openOutputSheet(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
  const trigger = document.querySelector('.foot-output') as HTMLButtonElement;
  if (trigger.getAttribute('aria-expanded') !== 'true') {
    await user.click(trigger);
  }
  return screen.getByRole('group', { name: 'Output' });
}

/** A Mac with an editing engine, the native runtime and every Qwen bundle installed. */
function editSnapshot(unifiedGb: number): AppSnapshot {
  const snapshot = readySnapshot([image('photo', true)]);
  snapshot.capabilities.system_ram_total = unifiedGb * 1024 ** 3;
  snapshot.capabilities.devices[0].total_memory = unifiedGb * 1024 ** 3;
  snapshot.engine!.features.push('image_edit');
  snapshot.edit.runtime_path = '/engine/edit/sd-cli';
  snapshot.edit.models.forEach((model) => (model.installed = true));
  return snapshot;
}

describe('Appearance from the host', () => {
  it('applies a saved menu change while processing', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.runtime.active_job_id = 'job-running';
    await mountWith(snapshot);
    // The first start saves the Quick default once; the refresh below must save nothing.
    api.saveSettings.mockClear();
    await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());
    const changed = structuredClone(snapshot);
    changed.settings.appearance = 'light';
    changed.settings.colour_blind_palette = true;
    api.refreshSnapshot.mockResolvedValue(changed);
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(
      () =>
        expect(document.documentElement.dataset).toMatchObject({
          theme: 'light',
          palette: 'colour-blind',
        }),
      { timeout: 4000 },
    );
    expect(api.saveSettings).not.toHaveBeenCalled();
  });

  it('updates viewer background from the zoom swatch and high contrast from Settings', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Viewer background: Checkerboard' }));
    await waitFor(
      () => expect(api.setPreference).toHaveBeenCalledWith('viewer_background', 'black'),
      { timeout: 4000 },
    );
    expect(document.documentElement.dataset.viewerBg).toBe('black');

    await chooseMenuItem('app.settings');
    const dialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(dialog).getByRole('tab', { name: 'Appearance' }));
    await user.click(within(dialog).getByRole('switch', { name: 'High contrast' }));
    await waitFor(() => expect(api.setPreference).toHaveBeenCalledWith('contrast', 'high'), {
      timeout: 4000,
    });
    // The theme follows once the awaited host call returns: a render wait on a busy machine.
    await waitFor(() => expect(document.documentElement.dataset.contrast).toBe('high'), {
      timeout: 4000,
    });
  });

  it('shows the system accent switch across macOS and Windows user agents', async () => {
    const uaDesc = Object.getOwnPropertyDescriptor(navigator, 'userAgent');
    onTestFinished(() => {
      if (uaDesc) Object.defineProperty(navigator, 'userAgent', uaDesc);
      else delete (navigator as unknown as Record<string, unknown>).userAgent;
    });

    Object.defineProperty(navigator, 'userAgent', {
      value: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)',
      configurable: true,
    });
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.accent = 'system';
    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const dialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(dialog).getByRole('tab', { name: 'Appearance' }));
    const accentSwitch = within(dialog).getByRole('switch', {
      name: 'Use the system accent colour',
    }) as HTMLInputElement;
    expect(accentSwitch.checked).toBe(true);
    await user.click(accentSwitch);
    await waitFor(() => expect(api.setPreference).toHaveBeenCalledWith('accent', 'localsr'), {
      timeout: 4000,
    });

    cleanup();
    Object.defineProperty(navigator, 'userAgent', {
      value: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
      configurable: true,
    });
    const winUser = await mountWith(readySnapshot([image('photo', true)]));
    await chooseMenuItem('app.settings');
    const winDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await winUser.click(within(winDialog).getByRole('tab', { name: 'Appearance' }));
    expect(
      within(winDialog).getByRole('switch', { name: 'Use the system accent colour' }),
    ).toBeTruthy();
  });

  it('keeps saved contrast and viewer background during first-run theme preview', async () => {
    const snapshot = readySnapshot();
    snapshot.settings.privacy_choice_made = false;
    snapshot.settings.contrast = 'high';
    snapshot.settings.viewer_background = 'grey';
    const user = await mountWith(snapshot);
    const dialog = await screen.findByRole('dialog', { name: 'Welcome to LocalSR' });
    await user.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await user.click(within(dialog).getByRole('radio', { name: 'Light' }));
    expect(document.documentElement.dataset).toMatchObject({
      theme: 'light',
      contrast: 'high',
      viewerBg: 'grey',
    });
  });
});

describe('Completion sound switch', () => {
  it('saves the chosen value from Settings', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const dialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(
      within(dialog).getByRole('switch', { name: 'Play a sound with the notification' }),
    );
    expect(api.setPreference).toHaveBeenCalledWith('completion_sound', true);
  });
});

describe('Update switches', () => {
  it('go to the host on their own, even during a job, and never through a full save', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.runtime.active_job_id = 'job-running';
    // A direct build with its own update feed shows the switches; no launch check runs.
    snapshot.settings.check_updates_at_launch = false;
    const unconfigured = api.updateStatus.getMockImplementation();
    onTestFinished(() => {
      if (unconfigured) api.updateStatus.mockImplementation(unconfigured);
    });
    api.updateStatus.mockResolvedValue({
      managed_by_store: false,
      configured: true,
      channel: 'beta',
      target: 'darwin-aarch64-mps-native',
      stage: 'idle',
      version: '',
      notes: '',
      size: 0,
      downloaded: 0,
      message: '',
      settings_recovery: false,
    });
    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const dialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(dialog).getByRole('tab', { name: 'Privacy & updates' }));
    await user.click(
      await within(dialog).findByRole('switch', {
        name: 'Send an anonymous count with each update check',
      }),
    );
    await user.click(
      within(dialog).getByRole('switch', { name: 'Check for updates when LocalSR starts' }),
    );
    expect(api.setPreference.mock.calls).toEqual([
      ['anonymous_update_count', true], // off until the user turns it on
      ['check_updates_at_launch', true], // it started off in this test
    ]);
    expect(api.saveSettings).not.toHaveBeenCalledWith(
      expect.objectContaining({ anonymous_update_count: true }),
    );
  });
});

describe('Edit task', () => {
  it('sits beside Upscale & restore, takes a prompt and sends one editing job', async () => {
    // 36 GB: the Qwen editor fits within the share of memory a default may use.
    const user = await mountWith(editSnapshot(36));
    await chooseTask(user, /^Edit$/);
    expect(api.saveSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({ task: 'edit', edit_model_id: 'qwen_edit_2511_q3_k_s' }),
    );
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText('Qwen Image Edit 2511')).toBeTruthy();
    expect(within(stages).getByText('Compact')).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Quality' })).toBeNull();
    const start = screen.getByRole('button', { name: 'Edit selected' }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    await user.type(screen.getByLabelText('What to change'), 'Make the sky dramatic');
    expect(start.disabled).toBe(false);
    await user.click(start);
    expect(api.startEdit).toHaveBeenCalledWith({
      media_id: 'photo',
      media_ids: ['photo'],
      model_id: 'qwen_edit_2511_q3_k_s',
      prompt: 'Make the sky dramatic',
      runtime_path: '/engine/edit/sd-cli',
      device: 'mps',
      max_dimension: 512,
      steps: 40,
      speed: 'full',
      seed: 42,
      accepted_terms: false,
      output_directory: '',
      edit_text_encoder: 'auto',
      edit_vae: 'auto',
      edit_vram_limit_mb: 0,
      edit_allow_any_size: false,
    });
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('downloads a missing bundle from the footer before the first edit', async () => {
    const snapshot = editSnapshot(36);
    snapshot.edit.models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Edit$/);
    await user.click(screen.getByRole('button', { name: /^Download [\d.]+ GB, then edit$/ }));
    expect(api.downloadModel).toHaveBeenCalledWith('qwen_edit_2511_q3_k_s', false);
    expect(api.startEdit).not.toHaveBeenCalled();
  });

  it('starts an edit with the runtime the host dialog returned when the build has none', async () => {
    const snapshot = editSnapshot(16);
    snapshot.edit.runtime_path = '';
    api.chooseEditRuntime.mockResolvedValueOnce('/chosen/sd-cli');
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Edit$/);
    await user.click(screen.getByRole('button', { name: 'Choose runtime…' }));
    expect(api.chooseEditRuntime).toHaveBeenCalledTimes(1);
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await user.click(screen.getByRole('button', { name: 'Edit selected' }));
    expect(api.startEdit).toHaveBeenCalledWith(
      expect.objectContaining({ runtime_path: '/chosen/sd-cli' }),
    );
  });

  it('starts a 16 GB Mac on FLUX.2 klein Q4_0, with its own step count', async () => {
    const user = await mountWith(editSnapshot(16));
    await chooseTask(user, /^Edit$/);
    expect(api.saveSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({
        task: 'edit',
        edit_model_id: 'flux2_klein_4b_q4_0',
        edit_steps: 0,
      }),
    );
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText('FLUX.2 klein 4B')).toBeTruthy();
    expect(within(stages).getByText('Balanced')).toBeTruthy();
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await user.click(screen.getByRole('button', { name: 'Edit selected' }));
    expect(api.startEdit).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: 'flux2_klein_4b_q4_0', steps: 4, max_dimension: 512 }),
    );
  });

  it('says plainly when no bundle fits this computer', async () => {
    const user = await mountWith(editSnapshot(8));
    await chooseTask(user, /^Edit$/);
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    expect(screen.getByRole('status').textContent?.replace(/\s+/g, ' ')).toContain(
      'FLUX.2 klein 4B · Q4_0 needs 16 GB of unified memory and this Mac has 8 GB of unified memory. No listed model fits this computer yet.',
    );
    expect(
      (screen.getByRole('button', { name: 'Edit selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('shows Expert settings on the Model line and surfaces the edit out-of-memory error', async () => {
    const snapshot = editSnapshot(36);
    snapshot.engine!.features.push('edit_placement', 'edit_expert');
    snapshot.settings.task = 'edit';
    snapshot.settings.edit_model_id = 'qwen_edit_2511_q3_k_s';
    snapshot.settings.edit_vae = 'cpu';
    await mountWith(snapshot);
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(stages.textContent).toContain('Expert settings');

    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const message =
      'Not enough memory for this size. Choose a smaller size or let LocalSR place the models automatically.';
    callback({ type: 'job_started', data: { job_id: 'edit-1' } });
    callback({ type: 'job_failed', data: { job_id: 'edit-1', error_message: message } });
    await waitFor(() =>
      expect(screen.getByRole('alert', { name: 'Last error' }).textContent).toContain(message),
    );
  });

  it('asks for license acceptance in the library before fetching a restricted bundle', async () => {
    const snapshot = editSnapshot(26);
    snapshot.edit.models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Edit$/);
    await user.click(screen.getByRole('button', { name: 'Change the edit model' }));
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(dialog).getByText('Choosing for Edit')).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: /^FLUX\.3 Image Klein/ }));
    expect(
      within(dialog).getByText(
        'Non-commercial distribution · commercial outputs under US$5M rev · review terms',
      ),
    ).toBeTruthy();
    const download = within(dialog).getByRole('button', {
      name: /^Download [\d.]+ GB$/,
    }) as HTMLButtonElement;
    expect(download.disabled).toBe(true);
    await user.click(within(dialog).getByRole('checkbox'));
    expect(download.disabled).toBe(false);
    await user.click(download);
    expect(api.downloadModel).toHaveBeenCalledWith('flux3_image_klein_q4_k_m', true);
    await user.click(within(dialog).getByRole('button', { name: 'Use for this job' }));
    expect(api.saveSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({ edit_model_id: 'flux3_image_klein_q4_k_m' }),
    );
    expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull();
  });

  it('offers no Faces group in the model library', async () => {
    await mountWith(readySnapshot([image('photo', true)]));
    await chooseMenuItem('view.models');
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(dialog).getByRole('button', { name: /^Edit with a prompt/ })).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: /^Faces/ })).toBeNull();
  });

  it('shows Mac and Windows/Linux memory needs in the library and removes a bundle', async () => {
    const user = await mountWith(editSnapshot(26));
    await chooseMenuItem('view.models');
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(dialog).getByRole('button', { name: /^Edit with a prompt/ }));
    const heavyFamily = within(dialog).getByRole('button', { name: /^Qwen Image Edit 2511/ });
    await user.click(heavyFamily);
    const quants = within(dialog).getByRole('list', { name: 'Quantisations' });
    const heavy = within(quants).getByRole('button', {
      name: /^Full detail, Q8_0, .*, needs 48 GB, too heavy/,
    }) as HTMLButtonElement;
    expect(heavy.disabled).toBe(false);
    await user.click(heavy);
    expect(within(dialog).getByText('48 GB memory')).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Remove from this computer' }));
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    expect(api.removeModel).toHaveBeenCalledWith('qwen_edit_2511_q8_0');
  });

  it('lets the user configure, check and save their own edit model with family roles and defaults', async () => {
    const snapshot = editSnapshot(32);
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Edit$/);
    await user.click(screen.getByRole('button', { name: 'Change the edit model' }));
    const library = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('button', { name: 'Use your own edit model…' }));

    const modal = screen.getByRole('dialog', { name: 'Use your own edit model' });
    expect(within(modal).getByText(/responsible for the model's licence/i)).toBeTruthy();
    expect(within(modal).queryByText(/^Defaults:/)).toBeNull();

    // Switching to FLUX.2 klein hides Vision projector and updates the Model family HelpTip to 4 steps / CFG 1.
    const familySelect = within(modal).getByLabelText('Model family') as HTMLSelectElement;
    await user.selectOptions(familySelect, 'flux2-klein');
    expect(within(modal).queryByText('Vision projector')).toBeNull();
    expect(within(modal).queryByText(/^Defaults:/)).toBeNull();
    const familyTipButton = within(modal).getByRole('button', { name: 'About Model family' });
    await user.click(familyTipButton);
    expect(within(modal).getByRole('tooltip').textContent).toBe(
      'Tells LocalSR how to run your files and sets defaults (4 steps, CFG 1).',
    );

    // Picking a Qwen 2.1 GGUF auto-detects the family and shows Vision projector + CFG 6 in the HelpTip.
    api.chooseEditModelFile
      .mockResolvedValueOnce({
        path: '/local/qwen21.gguf',
        size_bytes: 12 * 1024 ** 3,
        detected_family: 'qwen-image-2.1',
      })
      .mockResolvedValueOnce({ path: '/local/te.gguf', size_bytes: 4 * 1024 ** 3 })
      .mockResolvedValueOnce({ path: '/local/mmproj.gguf', size_bytes: 1024 ** 3 })
      .mockResolvedValueOnce({ path: '/local/vae.safetensors', size_bytes: 256 * 1024 ** 2 });

    const chooseButtons = () => within(modal).getAllByRole('button', { name: 'Choose…' });
    await user.click(chooseButtons()[0]);
    expect(familySelect.value).toBe('qwen-image-2.1');
    expect(within(modal).getByText('Detected Qwen Image 2.1 from GGUF metadata.')).toBeTruthy();
    expect(within(modal).getByText('Vision projector')).toBeTruthy();
    await user.click(familyTipButton);
    expect(within(modal).getByRole('tooltip').textContent).toBe(
      'Tells LocalSR how to run your files and sets defaults (40 steps, CFG 6).',
    );

    // Pick text encoder, vision projector, and VAE.
    for (let i = 0; i < 3; i += 1) {
      await user.click(within(modal).getAllByRole('button', { name: 'Choose…' })[0]);
    }

    // A failed sd-cli load check keeps the dialog open and refuses with a clear error.
    api.saveCustomEditModel.mockRejectedValueOnce(
      'sd-cli could not load these model files: invalid VAE',
    );
    await user.click(within(modal).getByRole('button', { name: 'Check and save' }));
    expect(within(modal).getByRole('alert').textContent).toContain('invalid VAE');
    expect(screen.getByRole('dialog', { name: 'Use your own edit model' })).toBeTruthy();

    // A passing load check saves, refreshes the snapshot, and selects the custom edit model.
    const savedSnapshot = structuredClone(snapshot);
    savedSnapshot.settings.task = 'edit';
    savedSnapshot.settings.edit_model_id = '__custom__';
    savedSnapshot.settings.edit_steps = 0;
    savedSnapshot.settings.custom_edit_model = {
      family: 'qwen-image-2.1',
      diffusion_path: '/local/qwen21.gguf',
      text_encoder_path: '/local/te.gguf',
      vision_path: '/local/mmproj.gguf',
      vae_path: '/local/vae.safetensors',
    };
    savedSnapshot.edit.custom_model = {
      model_id: '__custom__',
      name: 'Your edit model',
      family: 'qwen-image-2.1',
      quantization: 'Custom',
      files: [
        {
          role: 'diffusion',
          filename: 'diffusion',
          size_bytes: 12 * 1024 ** 3,
          sha256: '',
          download_url: '',
        },
        {
          role: 'text_encoder',
          filename: 'text_encoder',
          size_bytes: 4 * 1024 ** 3,
          sha256: '',
          download_url: '',
        },
        { role: 'vision', filename: 'vision', size_bytes: 1024 ** 3, sha256: '', download_url: '' },
        { role: 'vae', filename: 'vae', size_bytes: 256 * 1024 ** 2, sha256: '', download_url: '' },
      ],
      min_unified_memory_gb: 32,
      min_vram_gb: 16,
      default_steps: 40,
      cfg_scale: 6,
      license_name: 'Your own file',
      license_url: '',
      source_url: '',
      terms_acceptance_required: false,
      automated_download_allowed: false,
      installed: true,
      total_size_bytes: 17 * 1024 ** 3 + 256 * 1024 ** 2,
    };
    api.saveCustomEditModel.mockResolvedValueOnce(undefined);
    api.refreshSnapshot.mockResolvedValue(savedSnapshot);

    await user.click(within(modal).getByRole('button', { name: 'Check and save' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Use your own edit model' })).toBeNull(),
    );
    expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull();
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText('Qwen Image 2.1')).toBeTruthy();
    expect(within(stages).getByText('Custom')).toBeTruthy();
  });
});

/**
 * A Mac with the editing engine that lists `edit_lightning`, Qwen chosen. Nothing is
 * downloaded unless `installed` names it ('model' for the bundle, 'file' for the Lightning add-on).
 */
function qualitySnapshot(
  unifiedGb: number,
  installed: ('model' | 'file')[] = [],
  model = 'qwen_edit_2511_q2_k',
): AppSnapshot {
  const snapshot = editSnapshot(unifiedGb);
  snapshot.engine!.features.push('edit_lightning');
  snapshot.edit.models.forEach((entry) => (entry.installed = installed.includes('model')));
  snapshot.edit.addons!.forEach((entry) => (entry.installed = installed.includes('file')));
  snapshot.settings.task = 'edit';
  snapshot.settings.edit_model_id = model;
  return snapshot;
}

describe('Edit Lightning toggle', () => {
  const lightningSwitch = () =>
    screen.getByRole('switch', { name: 'Lightning' }) as HTMLInputElement;
  const footCost = () => document.querySelector('.foot-cost')?.textContent?.replace(/\s+/g, ' ');

  it('puts the Lightning switch directly under the prompt box with no Quality row, checked by default, and the measured sentence in its tip', async () => {
    const user = await mountWith(qualitySnapshot(16));
    expect(screen.queryByRole('radiogroup', { name: 'Quality' })).toBeNull();
    const promptSection = screen.getByRole('region', { name: 'Edit prompt' });
    const textarea = screen.getByLabelText('What to change');
    const sw = lightningSwitch();
    expect(promptSection.contains(sw)).toBe(true);
    expect(sw.closest('.edit-lightning-row')!.previousElementSibling).toBe(textarea);
    expect(sw.checked).toBe(true);
    await user.click(screen.getByRole('button', { name: 'About Lightning' }));
    const tip = screen.getByRole('tooltip').textContent ?? '';
    expect(tip).toContain('Lightning runs the edit in 4 steps with a small add-on');
    expect(tip).toContain(
      'On a 16 GB M1 Pro Mac at 512 px, an edit takes about 2.3 minutes with Lightning and 20.6 without it.',
    );
    expect(tip).toContain('removing an object or replacing a background follows');
    expect(tip.endsWith(' The first Lightning edit downloads 850 MB.')).toBe(true);
  });

  it('hides the Lightning switch completely for FLUX.2 klein, without the engine feature, and for your own model', async () => {
    const klein = qualitySnapshot(16, [], 'flux2_klein_4b_q4_0');
    await mountWith(klein);
    expect(screen.queryByRole('radiogroup', { name: 'Quality' })).toBeNull();
    expect(screen.queryByRole('switch', { name: 'Lightning' })).toBeNull();
    cleanup();

    const noFeature = qualitySnapshot(16);
    noFeature.engine!.features = noFeature.engine!.features.filter(
      (feature) => feature !== 'edit_lightning',
    );
    await mountWith(noFeature);
    expect(screen.queryByRole('switch', { name: 'Lightning' })).toBeNull();
    cleanup();

    const own = qualitySnapshot(32);
    own.settings.edit_model_id = '__custom__';
    own.settings.custom_edit_model = {
      family: 'qwen-image-edit-2511',
      diffusion_path: '/local/d.gguf',
      text_encoder_path: '/local/t.gguf',
      vision_path: '/local/v.gguf',
      vae_path: '/local/vae.safetensors',
    };
    const base = own.edit.models.find((entry) => entry.model_id === 'qwen_edit_2511_q4_k_m')!;
    own.edit.custom_model = { ...base, model_id: '__custom__', name: 'Your edit model' };
    await mountWith(own);
    expect(screen.queryByRole('switch', { name: 'Lightning' })).toBeNull();
  });

  it('lists one model row and never a row for Lightning', async () => {
    await mountWith(qualitySnapshot(16));
    const stages = screen.getByRole('list', { name: 'Stages' });
    const rows = await within(stages).findAllByRole('listitem');
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain('Edit');
    expect(within(stages).queryByText('Lightning')).toBeNull();
  });

  it('counts the 850 MB file on Lightning and on Start while the model is installed', async () => {
    const snapshot = qualitySnapshot(16, ['model']);
    snapshot.settings.edit_speed = 'lightning';
    const user = await mountWith(snapshot);
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    expect(lightningSwitch().title).toBe('4 steps · 850 MB download');
    const start = await screen.findByRole('button', { name: 'Download 850 MB, then edit' });
    expect(document.querySelector('.foot-cost-download')).toBeNull();
    await user.click(start);
    expect(api.downloadModel).toHaveBeenCalledWith('qwen_edit_2511_lightning_4step', false);
    expect(api.downloadModel).toHaveBeenCalledTimes(1);
  });

  it('adds the model and the file into one download when both are missing', async () => {
    const user = await mountWith(qualitySnapshot(16));
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    const start = await screen.findByRole('button', { name: 'Download 12.4 GB, then edit' });
    await user.click(start);
    expect(api.downloadModel.mock.calls.map((call) => call[0]).sort()).toEqual([
      'qwen_edit_2511_lightning_4step',
      'qwen_edit_2511_q2_k',
    ]);
  });

  it('keeps an existing install with Lightning off until the user turns it on, without a new download', async () => {
    const user = await mountWith(qualitySnapshot(16, ['model']));
    expect(lightningSwitch().checked).toBe(false);
    expect(footCost()).toBeUndefined();
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await user.click(screen.getByRole('button', { name: 'Edit selected' }));
    expect(api.startEdit).toHaveBeenCalledWith(
      expect.objectContaining({ steps: 40, speed: 'full' }),
    );
  });

  it('saves Lightning off and switches Start from Download 850 MB to Edit selected', async () => {
    const snapshot = qualitySnapshot(16, ['model']);
    snapshot.settings.edit_speed = 'lightning';
    const user = await mountWith(snapshot);
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await screen.findByRole('button', { name: 'Download 850 MB, then edit' });
    await user.click(lightningSwitch());
    expect(api.saveSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({ edit_speed: 'full' }),
    );
    expect(lightningSwitch().checked).toBe(false);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Edit selected' })).toBeTruthy());
  });

  /** Mounts a live snapshot; `change()` edits it and tells the app the host's state moved. */
  async function mountLive(snapshot: AppSnapshot) {
    const live = structuredClone(snapshot);
    api.bootstrap.mockResolvedValue(structuredClone(live));
    // The host keeps what the window saved.
    api.refreshSnapshot.mockImplementation(async () => {
      const saved = api.saveSettings.mock.calls.at(-1)?.[0];
      const next = structuredClone(live);
      if (saved?.edit_speed) next.settings.edit_speed = saved.edit_speed;
      return next;
    });
    render(App);
    await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());
    await screen.findByRole('switch', { name: 'Lightning' });
    const change = async (edit: (value: AppSnapshot) => void) => {
      edit(live);
      (api.listenForStateChange.mock.calls[0][0] as () => void)();
      await tick();
    };
    return { user: userEvent.setup(), change };
  }

  it('keeps Lightning on when the model gets installed later, and still asks for the 850 MB', async () => {
    const { user, change } = await mountLive(qualitySnapshot(16));
    expect(lightningSwitch().checked).toBe(true);
    await change((value) =>
      value.edit.models.forEach(
        (entry) => (entry.installed = entry.model_id === 'qwen_edit_2511_q2_k'),
      ),
    );
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Download 850 MB, then edit' })).toBeTruthy(),
    );
    expect(lightningSwitch().checked).toBe(true);
  });

  it('keeps Lightning on when the Lightning file is removed, and asks for the 850 MB again', async () => {
    const { user, change } = await mountLive(qualitySnapshot(16, ['model', 'file']));
    expect(lightningSwitch().checked).toBe(true);
    await change((value) => value.edit.addons!.forEach((entry) => (entry.installed = false)));
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Download 850 MB, then edit' })).toBeTruthy(),
    );
    expect(lightningSwitch().checked).toBe(true);
  });

  it('saves full speed at the first start for a 0.6 install: the model without the file, no setting', async () => {
    await mountWith(qualitySnapshot(16, ['model']));
    expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({ edit_speed: 'full' }));
    expect(lightningSwitch().checked).toBe(false);
  });

  it('saves no speed default at a start with a job running, while the host refuses saves', async () => {
    const snapshot = qualitySnapshot(16, ['model']);
    snapshot.runtime = { ...snapshot.runtime, active_job_id: 'job-running' };
    await mountWith(snapshot);
    await tick();
    expect(api.saveSettings).not.toHaveBeenCalledWith(
      expect.objectContaining({ edit_speed: expect.anything() }),
    );
  });

  it('keeps Lightning on when the 850 MB download fails during Start after the model arrived', async () => {
    const { user, change } = await mountLive(qualitySnapshot(16));
    api.downloadModel.mockImplementation(async (id: string) => {
      if (id === 'qwen_edit_2511_lightning_4step') throw new Error('network down');
      await change((value) =>
        value.edit.models.forEach((entry) => (entry.installed = entry.model_id === id)),
      );
    });
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await user.click(screen.getByRole('button', { name: 'Download 12.4 GB, then edit' }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledTimes(2));
    await tick();
    expect(lightningSwitch().checked).toBe(true);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Download 850 MB, then edit' })).toBeTruthy(),
    );
  });

  it('starts Lightning with 4 steps and full speed with the saved 30', async () => {
    const snapshot = qualitySnapshot(16, ['model', 'file']);
    snapshot.settings.edit_speed = 'lightning';
    snapshot.settings.edit_steps = 30;
    const user = await mountWith(snapshot);
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await user.click(screen.getByRole('button', { name: 'Edit selected' }));
    expect(api.startEdit).toHaveBeenLastCalledWith(
      expect.objectContaining({ model_id: 'qwen_edit_2511_q2_k', steps: 4, speed: 'lightning' }),
    );
    await user.click(lightningSwitch());
    expect(lightningSwitch().title).toBe('30 steps');
    await user.click(screen.getByRole('button', { name: 'Edit selected' }));
    expect(api.startEdit).toHaveBeenLastCalledWith(
      expect.objectContaining({ steps: 30, speed: 'full' }),
    );
  });

  it('sends the model its own 40 steps when Lightning is off and none is saved', async () => {
    const snapshot = qualitySnapshot(16, ['model', 'file']);
    snapshot.settings.edit_speed = 'full';
    const user = await mountWith(snapshot);
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    await user.click(screen.getByRole('button', { name: 'Edit selected' }));
    expect(api.startEdit).toHaveBeenLastCalledWith(
      expect.objectContaining({ steps: 40, speed: 'full' }),
    );
  });

  it('shows the engine refusal in Last error and keeps the Lightning switch usable', async () => {
    await mountWith(qualitySnapshot(16, ['model', 'file']));
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const message =
      'This edit needs about 11.2 GB of free memory, and 6.1 GB is free now. Close other apps and start again, or choose a smaller model.';
    callback({ type: 'job_started', data: { job_id: 'edit-1' } });
    callback({ type: 'job_failed', data: { job_id: 'edit-1', error_message: message } });
    await waitFor(() =>
      expect(screen.getByRole('alert', { name: 'Last error' }).textContent).toContain(message),
    );
    expect(lightningSwitch().disabled).toBe(false);
  });

  it('disables the Lightning switch while a job runs, keeping its checked state readable', async () => {
    const snapshot = qualitySnapshot(16, ['model', 'file']);
    snapshot.runtime.active_job_id = 'job-running';
    await mountWith(snapshot);
    expect(lightningSwitch().matches(':disabled')).toBe(true);
    expect(lightningSwitch().checked).toBe(true);
  });

  it('asks the host for the edit time and shows it on the cost line', async () => {
    api.estimateEdit.mockResolvedValue(140);
    const snapshot = qualitySnapshot(16, ['model', 'file']);
    snapshot.settings.edit_speed = 'lightning';
    snapshot.settings.edit_seed = 7777;
    const user = await mountWith(snapshot);
    // No instruction, no time: Start could not run yet.
    await new Promise((resolve) => setTimeout(resolve, 500));
    expect(footCost()?.trim() ?? '').not.toContain('about');
    await user.type(screen.getByLabelText('What to change'), 'Warmer light');
    await waitFor(() => expect(footCost()?.trim()).toBe('about 2:20'), { timeout: 4000 });
    // A timer left by an earlier test may also have asked; this app asked for this one.
    expect(api.estimateEdit.mock.calls.map(([input]) => input)).toContainEqual(
      expect.objectContaining({
        media_id: 'photo',
        seed: 7777,
        model_id: 'qwen_edit_2511_q2_k',
        speed: 'lightning',
        steps: 4,
        device: 'mps',
        max_dimension: 512,
      }),
    );
  });

  it('opens the licence and source of the Lightning add-on through the edit link command', async () => {
    const user = await mountWith(qualitySnapshot(16, ['model', 'file']));
    await chooseMenuItem('view.models');
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(dialog).getByRole('button', { name: /^Installed/ }));
    await user.click(within(dialog).getByRole('button', { name: /^Lightning 4-step/ }));
    await user.click(within(dialog).getByRole('button', { name: 'LightX2V · model source' }));
    await user.click(within(dialog).getByRole('button', { name: /^Apache-2\.0/ }));
    expect(api.openEditLink).toHaveBeenCalledWith('qwen_edit_2511_lightning_4step', 'source');
    expect(api.openEditLink).toHaveBeenCalledWith('qwen_edit_2511_lightning_4step', 'license');
    expect(api.openModelSource).not.toHaveBeenCalled();
    expect(api.openModelLicense).not.toHaveBeenCalled();
  });
});

it.each(['realplksr_nomoswebphoto_x4', 'realplksr_hfa2k_anime_x4'])(
  'downloads %s using its declared license and the selected model identity',
  async (modelId) => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.selected_model_id = modelId;
    snapshot.catalog.models.find((model) => model.model_id === modelId)!.installed = false;
    const user = await mountWith(snapshot);
    expect(screen.getByRole('note', { name: 'Model license' }).textContent).toContain('CC BY 4.0');
    await user.click(screen.getByRole('button', { name: /Model source/ }));
    await user.click(screen.getByRole('button', { name: /License terms/ }));
    expect(api.openModelSource).toHaveBeenCalledWith(modelId);
    expect(api.openModelLicense).toHaveBeenCalledWith(modelId);
    // One download control: the Start button.
    expect(screen.getAllByRole('button', { name: /^Download / })).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: /^Download [\d.]+ MB, then upscale$/ }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith(modelId, false));
    expect(api.importCatalogModel).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).toBeNull();
  },
);

beforeEach(() => {
  window.localStorage?.removeItem('localsr.manualContentByMedia.v1');
  vi.clearAllMocks();
  api.bootstrap.mockReset();
  api.refreshSnapshot.mockReset();
  if (planFetch.defaultImpl) planFetch.mock.mockImplementation(planFetch.defaultImpl);
  api.isTauri.mockReturnValue(true);
  api.addMedia.mockResolvedValue([]);
  api.addRequestMedia.mockReset().mockResolvedValue([]);
  api.approveUntrustedLaunchRequest.mockReset().mockResolvedValue([]);
  api.dismissUntrustedLaunchRequest.mockReset().mockResolvedValue(undefined);
  api.selectMedia.mockResolvedValue(undefined);
  api.saveSettings.mockResolvedValue(undefined);
  api.checkpointConsent.mockReset().mockResolvedValue(false);
  api.startJobs.mockResolvedValue(undefined);
  api.startBenchmark.mockReset().mockResolvedValue(undefined);
  api.downloadModel.mockReset().mockResolvedValue(undefined);
  api.listenForWorker.mockResolvedValue(() => undefined);
  api.listenForStateChange.mockResolvedValue(() => undefined);
  nativeMenu = undefined;
  engineStatusHandler = undefined;
  api.listenForNativeMenu.mockImplementation(async (handler) => {
    nativeMenu = handler;
    return () => undefined;
  });
  api.listenForEngineStatus.mockImplementation(
    async (handler: (status: EngineDownloadStatus) => void) => {
      engineStatusHandler = handler;
      return () => undefined;
    },
  );
  api.refreshEngineCatalog.mockReset().mockResolvedValue([]);
  api.installEngine.mockReset().mockResolvedValue(undefined);
  api.cancelEngineInstall.mockReset().mockResolvedValue(undefined);
  api.useEngine.mockReset().mockResolvedValue(undefined);
  api.removeEngine.mockReset().mockResolvedValue(undefined);
  api.chooseEngineManifest.mockReset().mockResolvedValue(null);
  api.importEngine.mockReset().mockResolvedValue(undefined);
  api.listenForLaunchIntent.mockResolvedValue(() => undefined);
  api.listenForFileDrops.mockResolvedValue(() => undefined);
  api.takeLaunchIntents.mockResolvedValue([]);
  api.chooseMediaFolder.mockReset().mockResolvedValue(null);
  api.importImageSequence.mockReset().mockResolvedValue(undefined);
  api.textDetect.mockReset().mockResolvedValue({ lines: [], width: 640, height: 480 });
  api.cancelTextDetect.mockReset().mockResolvedValue(undefined);
  api.cancelFindMarks.mockReset().mockResolvedValue(undefined);
  api.getFoundMask.mockReset().mockResolvedValue(null);
  api.getFoundMarks.mockReset().mockResolvedValue([]);
  api.clearFoundMarks.mockReset().mockResolvedValue(undefined);
  api.setImageSequenceFps.mockReset().mockResolvedValue(undefined);
  api.requestImageComparison.mockReset().mockResolvedValue(undefined);
  api.listMediaResults.mockReset().mockImplementation(async (id: string) => historyOf(id, []));
  api.listAllMediaResults.mockReset().mockResolvedValue([]);
  api.requestCompare.mockReset().mockResolvedValue(undefined);
  api.startModelTrials.mockReset().mockResolvedValue([]);
  api.estimateModelTrials.mockReset().mockResolvedValue([]);
  api.estimateStart.mockReset().mockResolvedValue(null);
  api.estimateEdit.mockReset().mockResolvedValue(null);
  api.cancelJobsForMedia.mockReset().mockResolvedValue(undefined);
  api.retryEngine.mockReset().mockResolvedValue(undefined);
  api.retryJobOnCpu.mockReset().mockResolvedValue(undefined);
  api.listCrashReports.mockReset().mockResolvedValue([]);
  api.deleteCrashReport.mockReset().mockResolvedValue(undefined);
  api.deleteAllCrashReports.mockReset().mockResolvedValue(undefined);
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    clearRect: vi.fn(),
    drawImage: vi.fn(),
    fillRect: vi.fn(),
    fillStyle: '',
  } as unknown as CanvasRenderingContext2D);
});

afterEach(() => {
  updateState.set(emptyUpdateStatus);
  updateDialogOpen.set(false); // the dialog's store outlives each test's window
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('Prompt examples', () => {
  const QWEN = 'qwen-image-edit-2511';
  /** Sets the shared family list for one test and puts the shipped list back afterwards. */
  const withFamilies = (families: string[]) => {
    const shipped = [...PROMPT_EXAMPLE_FAMILIES];
    PROMPT_EXAMPLE_FAMILIES.splice(0, PROMPT_EXAMPLE_FAMILIES.length, ...families);
    onTestFinished(() => {
      PROMPT_EXAMPLE_FAMILIES.splice(0, PROMPT_EXAMPLE_FAMILIES.length, ...shipped);
    });
  };
  /** Lets one entry with its own families show for the test family. */
  const unlock = (title: string) => {
    const entry = PROMPT_EXAMPLES.find((example) => example.title === title)!;
    const own = entry.families;
    entry.families = [...(own ?? []), QWEN];
    onTestFinished(() => {
      entry.families = own;
    });
  };
  const open = async (user: ReturnType<typeof userEvent.setup>) => {
    await chooseTask(user, /^Edit$/);
    await user.click(screen.getByRole('button', { name: 'Examples' }));
    return screen.getByRole('group', { name: 'Prompt examples' });
  };

  it('ships FLUX.2 klein and Qwen Image Edit 2511 with Colour only', () => {
    expect(PROMPT_EXAMPLE_FAMILIES).toEqual([
      'flux2-klein-4b',
      'flux2-klein',
      'flux-3-image-klein',
      'flux3-klein',
      QWEN,
      'mage-flow-edit-turbo',
    ]);
    const titles = PROMPT_EXAMPLES.map((example) => example.title);
    expect(examplesFor('flux2-klein-4b').map((example) => example.title)).toEqual(titles);
    expect(examplesFor(QWEN).map((example) => example.title)).toEqual(titles);
    expect(examplesFor('unknown-family')).toEqual([]);
  });

  it('shows the link with the entries that passed on the listed family', async () => {
    withFamilies([QWEN]);
    const user = await mountWith(editSnapshot(36));
    const list = await open(user);
    expect(
      within(list)
        .getAllByRole('tab')
        .map((tab) => tab.textContent),
    ).toEqual(['All', 'Restore', 'Light', 'Scene', 'Subject']);
    const buttons = within(list).getAllByRole('button');
    expect(buttons).toHaveLength(PROMPT_EXAMPLES.length);
    expect(buttons.some((button) => /^Colourise B&W/.test(button.textContent ?? ''))).toBe(true);
    expect(
      within(list).getByText('Repaints the photo. To only add colour, use Fix \u203a Colour.'),
    );
  });

  it('shows no link when the list is empty', async () => {
    withFamilies([]);
    const user = await mountWith(editSnapshot(36));
    await chooseTask(user, /^Edit$/);
    expect(screen.queryByRole('button', { name: 'Examples' })).toBeNull();
  });

  it('shows no link for a family that is not listed', async () => {
    withFamilies(['flux2-klein-4b']);
    const user = await mountWith(editSnapshot(36));
    await chooseTask(user, /^Edit$/);
    expect(screen.queryByRole('button', { name: 'Examples' })).toBeNull();
  });

  it('inserts Remove something without brackets and selects the slot', async () => {
    withFamilies([QWEN]);
    const user = await mountWith(editSnapshot(36));
    const list = await open(user);
    await user.click(within(list).getByRole('button', { name: /^Remove object/ }));
    const field = screen.getByLabelText('What to change') as HTMLTextAreaElement;
    expect(field.value).toBe(
      'Remove the person on the left and fill the gap with what is behind. Keep everyone and everything else unchanged.',
    );
    expect(field.value.slice(field.selectionStart, field.selectionEnd)).toBe(
      'the person on the left',
    );
    expect(document.activeElement).toBe(field);
  });

  it('warns about own text and undo gives it back', async () => {
    withFamilies([QWEN]);
    unlock('Film look');
    const user = await mountWith(editSnapshot(36));
    await chooseTask(user, /^Edit$/);
    const field = screen.getByLabelText('What to change') as HTMLTextAreaElement;
    await user.type(field, 'My own words');
    await user.click(screen.getByRole('button', { name: 'Examples' }));
    expect(screen.getByText(/^Replaces your text\./)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: /^Film look/ }));
    expect(field.value).toMatch(/^Give the photo a subtle colour-film look/);
    await user.keyboard('{Control>}z{/Control}');
    expect(field.value).toBe('My own words');
  });
});

describe('Job activity', () => {
  const mountRunning = async (snapshot: AppSnapshot) => {
    api.bootstrap.mockResolvedValue(structuredClone(snapshot));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    render(App);
    await screen.findByRole('button', { name: 'Cancel' });
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toMatch(/^Editing/),
    );
  };
  const running = () => {
    const snapshot = editSnapshot(26);
    snapshot.settings.task = 'edit';
    snapshot.settings.edit_model_id = 'flux2_klein_4b_q4_0';
    snapshot.runtime.active_job_id = 'job-1';
    snapshot.runtime.status_title = 'Editing';
    snapshot.runtime.status_detail = 'Loading the model';
    snapshot.runtime.progress = 5;
    snapshot.jobs = [
      {
        id: 'job-1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        progress: 5,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    return snapshot;
  };

  it('has one progress display for a running edit and names the model in the status bar', async () => {
    await mountRunning(running());
    expect(document.querySelector('.model-activity')).toBeNull();
    const bars = screen.getAllByRole('progressbar').filter((bar) => !bar.closest('.media-list'));
    expect(bars).toHaveLength(1);
    expect(bars[0].getAttribute('aria-valuenow')).toBe('5');
    const bar = document.querySelector('.status-bar')!;
    expect(bar.querySelector('strong')?.textContent).toBe('Editing · 5%');
    const detail = bar.querySelector('.status-detail')!;
    expect(detail.textContent).toMatch(/^FLUX\.2 klein 4B.* · Loading the model$/);
    expect(detail.getAttribute('title')).toBe(detail.textContent);
    expect(detail.getAttribute('role')).toBe('status');
    expect(screen.getAllByRole('status').filter((node) => bar.contains(node))).toHaveLength(1);
  });

  it('says Saving the result from 100 % on, with the model and no percentage or time left', async () => {
    const snapshot = running();
    snapshot.runtime.progress = 100;
    snapshot.runtime.status_title = 'Editing';
    snapshot.runtime.status_detail = 'PULSE runs on the Neural Engine';
    snapshot.runtime.estimated_remaining_seconds = 3;
    snapshot.jobs[0].progress = 100;
    api.bootstrap.mockResolvedValue(structuredClone(snapshot));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    render(App);
    await screen.findByRole('button', { name: 'Cancel' });
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Saving the result'),
    );
    const bar = document.querySelector('.status-bar')!;
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    callback({
      type: 'engine_status',
      data: { job_id: 'job-1', message: 'Writing a 15,104 \u00d7 10,080 PNG (152 MP).' },
    });
    await waitFor(() =>
      expect(bar.querySelector('.status-detail')?.textContent).toContain(
        'Writing a 15,104 \u00d7 10,080 PNG (152 MP).',
      ),
    );
    expect(bar.textContent).not.toContain('PULSE runs on the Neural Engine');
    expect(bar.textContent).not.toMatch(/ETA|≈|100%/);
    expect(document.querySelector('.media-pane')!.textContent).toContain('Saving…');
    expect(document.querySelector('.media-pane')!.textContent).not.toContain('100 %');
  });

  it('offers no Add to queue button while the running picture is the selected one', async () => {
    await mountRunning(running());
    expect(screen.queryByRole('button', { name: /to queue$/ })).toBeNull();
  });
});

describe('Cancel buttons while work runs', () => {
  const job = (n: number, status: JobRecord['status']): JobRecord => ({
    id: `job-${n}`,
    media_id: `p${n}`,
    media_name: `p${n}.png`,
    media_kind: 'image',
    status,
    progress: 0,
    output_path: '',
    error: '',
    created_at: 1_000,
  });
  const mount = async (jobs: JobRecord[], lanes: string[] = []) => {
    const snapshot = readySnapshot([1, 2, 3, 4].map((n) => image(`p${n}`, n === 1)));
    snapshot.settings.task = 'upscale';
    snapshot.runtime.active_job_id = 'job-1';
    snapshot.runtime.active_batch_job_ids = lanes;
    snapshot.jobs = jobs;
    api.bootstrap.mockResolvedValue(structuredClone(snapshot));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    render(App);
    await screen.findAllByRole('button', { name: /^Cancel/ });
  };
  const cancels = () =>
    [...document.querySelectorAll('.status-actions .button')]
      .map((button) => button.textContent)
      .filter((text) => /^Cancel/.test(text ?? ''));

  it('says Cancel for the one job, with no queue and no per-image button', async () => {
    await mount([job(1, 'running')]);
    expect(cancels()).toEqual(['Cancel']);
  });

  it('says Cancel queue when jobs wait behind the running one', async () => {
    await mount([job(1, 'running'), job(2, 'queued'), job(3, 'queued'), job(4, 'queued')]);
    expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
  });

  it('says Cancel queue for two lanes with nothing queued', async () => {
    await mount([job(1, 'running'), job(2, 'running')], ['job-1', 'job-2']);
    expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy();
  });

  it('changes to Cancel when the queue drains to its last job', async () => {
    const current = readySnapshot([image('p1', true), image('p2')]);
    current.settings.task = 'upscale';
    current.runtime.active_job_id = 'job-2';
    current.jobs = [job(2, 'running'), job(1, 'completed')];
    current.jobs.push(job(3, 'queued'));
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    render(App);
    await screen.findByRole('button', { name: 'Cancel queue' });
    current.jobs = current.jobs.filter((entry) => entry.id !== 'job-3');
    await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await screen.findByRole('button', { name: 'Cancel' });
    expect(screen.queryByRole('button', { name: 'Cancel queue' })).toBeNull();
  });
});

describe('LocalSR desktop interface', () => {
  it('puts an imported folder batch in a LocalSR Results subfolder', async () => {
    const snapshot = readySnapshot();
    const user = await mountWith(snapshot);
    api.chooseMediaFolder.mockResolvedValueOnce({
      paths: ['/Scans/a.png', '/Scans/b.png'],
      outputDirectory: '/Scans/LocalSR Results',
    });
    await user.click(screen.getByRole('button', { name: 'Add folder…' }));
    await waitFor(() =>
      expect(api.addMedia).toHaveBeenCalledWith(['/Scans/a.png', '/Scans/b.png'], false),
    );
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenCalledWith(
        expect.objectContaining({ batch_mode: true, output_directory: '/Scans/LocalSR Results' }),
      ),
    );
  });

  it('keeps the current destination when the folder picker is cancelled', async () => {
    const snapshot = readySnapshot();
    const user = await mountWith(snapshot);
    api.saveSettings.mockClear();
    await user.click(screen.getByRole('button', { name: 'Add folder…' }));
    expect(api.addMedia).not.toHaveBeenCalled();
    expect(api.saveSettings).not.toHaveBeenCalled();
  });

  it('loads an earlier batch result and keeps its slider while a different image runs', async () => {
    const snapshot = readySnapshot([image('first', true), image('second')]);
    snapshot.jobs = [
      {
        id: 'later-job',
        media_id: 'second',
        media_name: 'second.png',
        media_kind: 'image',
        status: 'running',
        progress: 20,
        output_path: '',
        error: '',
        created_at: 2,
      },
      {
        id: 'earlier-job',
        media_id: 'first',
        media_name: 'first.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/results/first-denoised.png',
        error: '',
        created_at: 1,
      },
    ];
    snapshot.runtime.active_job_id = 'later-job';
    api.requestImageComparison.mockImplementationOnce(async () => {
      snapshot.runtime.comparison_media_id = 'first';
      snapshot.runtime.comparison_output_path = '/results/first-denoised.png';
      snapshot.runtime.comparison_preview_data_url = 'data:image/jpeg;base64,denoised-first';
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    await mountWith(snapshot);
    await waitFor(() => expect(api.requestImageComparison).toHaveBeenCalledWith('first'));
    const slider = await screen.findByRole('slider', { name: 'Before and after comparison' });
    await fireEvent.keyDown(slider, { key: 'End' });
    expect(slider.getAttribute('aria-valuenow')).toBe('100');
    expect(document.querySelector('.result-image')?.getAttribute('src')).toContain(
      'denoised-first',
    );
  });

  it('does not register native listeners if bootstrap finishes after the window closes', async () => {
    let finishBootstrap!: (snapshot: AppSnapshot) => void;
    api.bootstrap.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishBootstrap = resolve;
        }),
    );
    const app = render(App);
    app.unmount();
    finishBootstrap(readySnapshot());
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(api.listenForWorker).not.toHaveBeenCalled();
    expect(api.listenForStateChange).not.toHaveBeenCalled();
    expect(api.takeLaunchIntents).not.toHaveBeenCalled();
  });

  it('releases a native listener that finishes registering after the window closes', async () => {
    let finishRegistration!: (unlisten: () => void) => void;
    const unlisten = vi.fn();
    api.bootstrap.mockResolvedValue(readySnapshot());
    api.listenForWorker.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishRegistration = resolve;
        }),
    );
    const app = render(App);
    await waitFor(() => expect(api.listenForWorker).toHaveBeenCalledOnce());
    app.unmount();
    finishRegistration(unlisten);
    await waitFor(() => expect(unlisten).toHaveBeenCalledOnce());
    expect(api.listenForStateChange).not.toHaveBeenCalled();
    expect(api.listenForNativeMenu).not.toHaveBeenCalled();
    expect(api.listenForLaunchIntent).not.toHaveBeenCalled();
    expect(api.listenForFileDrops).not.toHaveBeenCalled();
  });

  it('finishes booting and registers file drops and launch intents without awaiting the launch update check', async () => {
    const originalStatus = api.updateStatus.getMockImplementation();
    onTestFinished(() => {
      if (originalStatus) api.updateStatus.mockImplementation(originalStatus);
    });
    api.updateStatus.mockResolvedValue({
      managed_by_store: false,
      configured: true,
      channel: 'beta',
      target: 'darwin-aarch64-mps-native',
      stage: 'idle',
      version: '',
      notes: '',
      size: 0,
      downloaded: 0,
      message: '',
      settings_recovery: false,
    });
    api.checkUpdateAtLaunch.mockImplementationOnce(() => new Promise(() => undefined));
    api.bootstrap.mockResolvedValue(readySnapshot());
    render(App);
    await waitFor(() => {
      expect(document.querySelector('.status-copy strong')?.textContent ?? '').toMatch(/^Ready/);
      expect(api.listenForFileDrops).toHaveBeenCalledOnce();
      expect(api.takeLaunchIntents).toHaveBeenCalledOnce();
    });
    expect(api.checkUpdateAtLaunch).toHaveBeenCalledWith('beta');
  });

  it('mounts the complete three-pane workspace after native bootstrap', async () => {
    await mountWith(readySnapshot());

    expect(screen.getByRole('tablist', { name: 'Media' })).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Enhance' })).toBeTruthy();
    expect(screen.getByText('Drop photos or videos here')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Add files…' })).toHaveLength(1);
    expect(
      screen.getByRole('button', { name: /drop them here or click to choose files/ }),
    ).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Add Media…' })).toBeNull();
    expect(document.querySelector('.empty-stage .shot canvas')).toBeTruthy();
  });

  it('heads the Media pane with its Inputs and Outputs tabs, each with its count', async () => {
    api.listAllMediaResults.mockResolvedValue([
      {
        media_id: 'photo',
        results: [],
        total_count: 1,
        completed_count: 1,
        available_count: 1,
        default_result_id: 'done',
        next_before: null,
      },
    ]);
    const snapshot = readySnapshot([image('photo', true), image('other')]);
    snapshot.jobs = [
      {
        id: 'done',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/done.png',
        error: '',
        created_at: 1,
      },
    ];
    await mountWith(snapshot);
    const heading = document.querySelector<HTMLElement>('.media-pane .pane-heading')!;
    const tabs = within(heading).getByRole('tablist', { name: 'Media' });
    expect(within(tabs).getByRole('tab', { name: 'Inputs 2' })).toBeTruthy();
    expect(within(heading).getByRole('button', { name: 'Add Media…' })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Media' })).toBeNull();
    expect(screen.queryByText('2 inputs')).toBeNull();
    cleanup();

    await mountWith(readySnapshot());
    expect(
      within(screen.getByRole('tablist', { name: 'Media' }))
        .getAllByRole('tab')
        .map((tab) => tab.textContent?.trim()),
    ).toEqual(['Inputs', 'Outputs']);
  });

  it('names the narrow window pages Media, Viewer and Enhance, apart from the Preview tab', async () => {
    await mountWith(readySnapshot([image('photo', true)]));
    const pages = within(screen.getByRole('navigation', { name: 'Workspace' }));
    expect(pages.getAllByRole('button').map((button) => button.textContent?.trim())).toEqual([
      'Media 1',
      'Viewer',
      'Enhance',
    ]);
    expect(pages.queryByRole('button', { name: 'Preview' })).toBeNull();
  });

  it('makes the real benchmark discoverable and starts it across all devices from the View menu', async () => {
    const user = await mountWith(readySnapshot());

    await chooseMenuItem('view.performance');

    expect(await screen.findByRole('heading', { name: 'Performance & Diagnostics' })).toBeTruthy();
    expect(screen.getByText('Apple GPU (Metal)')).toBeTruthy();
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Run Benchmark' }),
    );
    await waitFor(() => expect(api.startBenchmark).toHaveBeenCalledTimes(1));
    expect(api.downloadModel).not.toHaveBeenCalled();
  });

  it('notes missing preset models and never triggers a download from the benchmark panel', async () => {
    const snapshot = readySnapshot();
    snapshot.catalog.models.find(
      (model) => model.model_id === 'realplksr_nomoswebphoto_x4',
    )!.installed = false;
    const user = await mountWith(snapshot);
    await chooseMenuItem('view.performance');
    const dialog = within(screen.getByRole('dialog'));
    expect(
      dialog.getByText(/Missing preset model:.*Only downloaded models take part/i),
    ).toBeTruthy();
    expect(dialog.queryByRole('button', { name: /Download/i })).toBeNull();
    await user.click(dialog.getByRole('button', { name: 'Run Benchmark' }));
    await waitFor(() => expect(api.startBenchmark).toHaveBeenCalledTimes(1));
    expect(api.downloadModel).not.toHaveBeenCalled();
  });

  it('blocks benchmark start when neither preset model is downloaded without offering downloads', async () => {
    const snapshot = readySnapshot();
    snapshot.catalog.models.find((model) => model.model_id === 'localsr_quick_x4_v1')!.installed =
      false;
    snapshot.catalog.models.find(
      (model) => model.model_id === 'realplksr_nomoswebphoto_x4',
    )!.installed = false;
    await mountWith(snapshot);
    await chooseMenuItem('view.performance');
    const dialog = within(screen.getByRole('dialog'));
    const runBtn = dialog.getByRole('button', { name: 'Run Benchmark' }) as HTMLButtonElement;
    expect(runBtn.disabled).toBe(true);
    expect(
      dialog.getByText(/Missing preset models:.*Download at least one preset model/i),
    ).toBeTruthy();
    expect(dialog.queryByRole('button', { name: /Download/i })).toBeNull();
    expect(api.downloadModel).not.toHaveBeenCalled();
  });

  it('shows one title and one progress bar for all model downloads', async () => {
    const snapshot = demoSnapshot();
    const [first, second] = snapshot.catalog.models;
    snapshot.runtime.downloads = [
      {
        model_id: first.model_id,
        status: 'downloading',
        progress: 50,
        downloaded_bytes: first.size_bytes / 2,
        total_bytes: first.size_bytes,
      },
      { model_id: second.model_id, status: 'queued', progress: 0 },
    ];
    await mountWith(snapshot);
    const expected = Math.round(
      (first.size_bytes / 2 / (first.size_bytes + second.size_bytes)) * 100,
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe(
      `Downloading 2 models · ${expected}%`,
    );
    expect(document.querySelector('.status-detail')?.textContent).toBe(
      progressBytes(first.size_bytes / 2, first.size_bytes + second.size_bytes),
    );
    const detailTitle = document.querySelector('.status-detail')?.getAttribute('title') ?? '';
    expect(detailTitle).toContain(modelDisplayName(snapshot, first.model_id));
    expect(detailTitle).toContain(modelDisplayName(snapshot, second.model_id));
    const bar = screen.getByRole('progressbar', { name: 'Download progress' });
    expect(bar.getAttribute('aria-valuenow')).toBe(String(expected));
  });

  it('explains why benchmark startup waits for another model download', async () => {
    const snapshot = readySnapshot();
    snapshot.runtime.download_model_id = 'seedvr2_3b_fp8';
    const user = await mountWith(snapshot);
    await chooseMenuItem('view.performance');
    const dialog = within(screen.getByRole('dialog'));
    expect(
      dialog.getByText('Wait for the current model download to finish before benchmarking.'),
    ).toBeTruthy();
    await user.click(dialog.getByRole('button', { name: 'Run Benchmark' }));
    expect(api.startBenchmark).not.toHaveBeenCalled();
    expect(api.downloadModel).not.toHaveBeenCalled();
    expect(api.cancelDownload).not.toHaveBeenCalled();
  });

  it('keeps benchmark launch errors visible beside a retryable button', async () => {
    api.startBenchmark.mockRejectedValueOnce(new Error('selected device unavailable'));
    const user = await mountWith(readySnapshot());
    await chooseMenuItem('view.performance');
    const dialog = within(screen.getByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Run Benchmark' }));
    expect((await dialog.findByRole('alert')).textContent).toContain('selected device unavailable');
    expect(
      (dialog.getByRole('button', { name: 'Run Benchmark' }) as HTMLButtonElement).disabled,
    ).toBe(false);
    expect(api.downloadModel).not.toHaveBeenCalled();
  });

  it('shows benchmark progress and keeps local results copyable and exportable', async () => {
    const user = await mountWith(readySnapshot());
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText: vi.fn(async () => undefined) },
    });
    await chooseMenuItem('view.performance');
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    callback({
      type: 'benchmark_started',
      data: { job_id: 'benchmark-1', warmup_count: 1, measured_frame_count: 5 },
    });
    expect(
      await within(screen.getByRole('dialog')).findByText(
        'Warming up 1 iteration · then measuring 5 frames',
      ),
    ).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Cancel Benchmark' })).toBeTruthy();

    callback({
      type: 'benchmark_progress',
      data: { job_id: 'benchmark-1', completed_frames: 3, total_frames: 5, percentage: 60 },
    });
    expect(
      await within(screen.getByRole('dialog')).findByText('Measured 3 of 5 frames'),
    ).toBeTruthy();

    callback({
      type: 'benchmark_completed',
      data: {
        job_id: 'benchmark-1',
        result: {
          workload_version: 'localsr-benchmark-v1',
          backend: 'mps',
          device: 'mps',
          model_id: 'span_photo_x4',
          model_name: 'SPAN Quick',
          scale: 4,
          input_width: 128,
          input_height: 128,
          warmup_count: 1,
          measured_frame_count: 5,
          median_inference_ms: 18.81,
          p95_inference_ms: 19.044,
          end_to_end_fps: 53.0308,
          processed_megapixels_per_second: 0.8689,
          total_elapsed_seconds: 0.0943,
          peak_memory_bytes: 448413696,
          score: 868.86,
        },
      },
    });
    expect(await screen.findByText('868.86')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Copy JSON' }));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      expect.stringContaining('"workload_version": "localsr-benchmark-v1"'),
    );
    await user.click(screen.getByRole('button', { name: 'Export JSON…' }));
    expect(api.exportBenchmark).toHaveBeenCalledTimes(1);
  });

  it('makes the v2 score, confidence, reference, and device results visually prominent', async () => {
    const snapshot = readySnapshot();
    snapshot.latest_benchmark = {
      workload_version: 'localsr-benchmark-v2',
      backend: 'mps',
      device: 'mps',
      model_id: 'span_photo_x4',
      model_name: 'SPAN Quick',
      scale: 4,
      input_width: 512,
      input_height: 512,
      warmup_count: 7,
      measured_frame_count: 18,
      median_inference_ms: 0,
      p95_inference_ms: 0,
      end_to_end_fps: 0,
      processed_megapixels_per_second: 22.86,
      total_elapsed_seconds: 191.87,
      peak_memory_bytes: 512 * 1024 ** 2,
      score: 22.86,
      system_score: 22.86,
      cpu_score: 4.07,
      stable: true,
      cv_percent: 2.4,
      result_elapsed_seconds: 191.87,
      thermal_state: 'nominal',
      reference_label: 'Apple M1 Pro (16-core GPU)',
      reference_ratio: 1.07,
      device_results: [
        {
          device: 'mps',
          device_type: 'mps',
          device_name: 'Apple GPU (Metal)',
          thermal_state: 'nominal',
          warmup_iterations: 7,
          peak_memory_bytes: 512 * 1024 ** 2,
          peak_device_memory_bytes: 256 * 1024 ** 2,
          stable: true,
          cv_percent: 2.4,
          score: 22.86,
          scenes: [
            {
              scene_id: 's1-classroom',
              purpose: 'compute',
              input_width: 512,
              input_height: 512,
              output_width: 2048,
              output_height: 2048,
              iterations: 8,
              median_ms: 165.2,
              p05_ms: 162.1,
              p95_ms: 170.3,
              cv_percent: 2.1,
              megapixels_per_second: 25.4,
              encode_ms: null,
            },
          ],
        },
        {
          device: 'cpu',
          device_type: 'cpu',
          device_name: 'CPU',
          thermal_state: 'nominal',
          warmup_iterations: 5,
          peak_memory_bytes: 384 * 1024 ** 2,
          peak_device_memory_bytes: null,
          stable: true,
          cv_percent: 2.2,
          score: 4.07,
          scenes: [],
        },
      ],
    };
    const user = await mountWith(snapshot);

    await chooseMenuItem('view.performance');
    const dialog = await screen.findByRole('dialog');

    expect(dialog.classList.contains('performance-modal')).toBe(true);
    expect(dialog.querySelector('.benchmark-score-value strong')?.textContent).toBe('22.86');
    expect(within(dialog).getByText('● Stable result')).toBeTruthy();
    expect(within(dialog).getByText('1.07×')).toBeTruthy();
    expect(within(dialog).getByText('Apple M1 Pro (16-core GPU)')).toBeTruthy();
    expect(
      within(dialog).getByRole('article', { name: 'Apple GPU (Metal) benchmark result' }),
    ).toBeTruthy();
    expect(within(dialog).getByRole('article', { name: 'CPU benchmark result' })).toBeTruthy();
    expect(
      dialog.querySelector('.benchmark-device .file-name[title="Apple GPU (Metal)"]'),
    ).toBeTruthy();
    expect(within(dialog).getByText('Hardware results')).toBeTruthy();
    expect(within(dialog).getAllByText(/Older v2 benchmark/).length).toBeGreaterThan(0);
  });

  it('renders v3 multi-device benchmark results, 1 MP example, CPU threads, and failed correctness check', async () => {
    const snapshot = readySnapshot();
    snapshot.latest_benchmark = {
      workload_version: 'localsr-benchmark-v3',
      backend: 'cpu',
      device: 'cpu',
      model_id: 'localsr_quick_x4_v1',
      model_name: 'LocalSR Photo S',
      scale: 4,
      input_width: 256,
      input_height: 256,
      warmup_count: 3,
      measured_frame_count: 10,
      median_inference_ms: 200,
      p95_inference_ms: 210,
      end_to_end_fps: 5,
      processed_megapixels_per_second: 0.3,
      total_elapsed_seconds: 32.0,
      peak_memory_bytes: 256 * 1024 ** 2,
      score: 1.76,
      recommended_device: 'cpu',
      recommended_device_name: 'CPU',
      recommended_device_seconds_per_input_mp: 9.1,
      recommended_cpu_threads: 4,
      cpu_threads: {
        physical_cores: 4,
        logical_cores: 8,
        recommended_threads: 4,
        tested: true,
        physical_seconds_per_input_mp: 9.1,
        logical_seconds_per_input_mp: 11.4,
      },
      cpu_avx2: false,
      cpu_memory_format: 'nchw',
      stable: true,
      cv_percent: 2.0,
      result_elapsed_seconds: 32.0,
      thermal_state: 'nominal',
      benchmarked_models: [
        {
          preset: 'quick',
          preset_label: 'Quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Photo S',
          scale: 4,
          recommended_device: 'cpu',
          recommended_device_name: 'CPU',
          recommended_seconds_per_input_mp: 9.1,
        },
      ],
      device_results: [
        {
          device: 'cpu',
          device_type: 'cpu',
          device_name: 'CPU',
          preset: 'quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Photo S',
          thermal_state: 'nominal',
          warmup_iterations: 2,
          stable: true,
          cv_percent: 1.8,
          score: 1.76,
          seconds_per_input_mp: 9.1,
          matched_cpu: true,
          status: 'ok',
          recommended: true,
          scenes: [],
        },
        {
          device: 'directml:0',
          device_type: 'directml',
          device_name: 'Intel UHD 620 (DirectML)',
          preset: 'quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Photo S',
          thermal_state: 'nominal',
          warmup_iterations: 2,
          stable: true,
          cv_percent: 2.0,
          score: 1.07,
          seconds_per_input_mp: 15.0,
          matched_cpu: true,
          psnr_db: 95.2,
          status: 'ok',
          recommended: false,
          scenes: [],
        },
        {
          device: 'cuda:0',
          device_type: 'cuda',
          device_name: 'Broken GPU (CUDA)',
          preset: 'quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Photo S',
          thermal_state: 'nominal',
          warmup_iterations: 0,
          stable: false,
          cv_percent: null,
          score: 0,
          seconds_per_input_mp: null,
          matched_cpu: false,
          psnr_db: 28.4,
          status: 'mismatch',
          status_note: 'did not match the CPU',
          recommended: false,
          scenes: [],
        },
      ],
    };
    await mountWith(snapshot);
    await chooseMenuItem('view.performance');
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getAllByText('9.1').length).toBeGreaterThan(0);
    expect(
      within(dialog).getAllByText(/a 1 MP photo to 16 MP takes about 9 s/i).length,
    ).toBeGreaterThan(0);
    expect(within(dialog).getByText('NCHW (pre-AVX2)')).toBeTruthy();
    expect(within(dialog).getByText('Recommended CPU threads')).toBeTruthy();
    expect(within(dialog).getByText('4')).toBeTruthy();
    expect(within(dialog).getAllByText('did not match the CPU').length).toBeGreaterThan(0);
  });

  it('keeps advanced controls in a dedicated scroll region', async () => {
    const user = await mountWith(readySnapshot([image('first', true)]));

    const inspector = screen.getByRole('region', { name: 'Enhancement settings' });
    expect(inspector.classList.contains('inspector-scroll')).toBe(true);
    await openOutputSheet(user);
    expect(screen.getByLabelText('Format')).toBeTruthy();
    expect(
      screen.getByRole('checkbox', { name: /Preserve safe metadata and colour profile/i }),
    ).toBeTruthy();
    await openAdvancedSettings(user);
    expect(screen.getByRole('checkbox', { name: /Safe memory mode/i })).toBeTruthy();
  });

  it.each([false, true])(
    'keeps pending and failed videos out of processing (batch=%s)',
    async (batch) => {
      const media = video('portrait', true);
      media.width = media.height = 0;
      media.preview_data_url = '';
      media.probe_status = 'pending';
      const snapshot = readySnapshot([media]);
      snapshot.settings.batch_mode = batch;
      await mountWith(snapshot);
      expect(screen.getByRole('heading', { name: 'Preparing preview…' })).toBeTruthy();
      expect(screen.getAllByText('Preparing preview…').length).toBe(2);
      expect(screen.queryByText('Inspecting…')).toBeNull();
      // One item is not counted as a batch, whichever mode is on.
      const button = screen.getByRole('button', { name: 'Start selected video' });
      expect(button.hasAttribute('disabled')).toBe(true);

      const failed = structuredClone(snapshot);
      failed.media[0].probe_status = 'failed';
      failed.media[0].error = 'Cannot decode this video.';
      api.refreshSnapshot.mockResolvedValue(failed);
      const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
      callback({
        type: 'media_probe_failed',
        data: { media_path: media.path, error_message: failed.media[0].error },
      });
      expect(await screen.findByRole('heading', { name: 'Preview unavailable' })).toBeTruthy();
      expect(
        screen.getByRole('button', { name: 'Start selected video' }).hasAttribute('disabled'),
      ).toBe(true);
      expect(api.startJobs).not.toHaveBeenCalled();
    },
  );

  it('shows preview encoding failures as non-fatal warnings', async () => {
    await mountWith(readySnapshot([image('first', true)]));
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    callback({
      type: 'live_preview_warning',
      data: { job_id: 'job-1', message: 'JPEG encoder unavailable' },
    });

    expect(await screen.findByText(/Preview warning: JPEG encoder unavailable/)).toBeTruthy();
    expect(screen.getByText(/Processing continues normally/)).toBeTruthy();
  });

  it('shows real import phases, survives refresh and labels HDR output before Start', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
    const media = video('portrait', true);
    media.probe_status = 'pending';
    media.preview_data_url = '';
    const snapshot = readySnapshot([media]);
    snapshot.settings.task = 'video';
    snapshot.settings.batch_mode = true;
    const user = await mountWith(snapshot);
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    callback({
      type: 'media_probe_progress',
      data: { media_path: media.path, stage: 'decoding_video' },
    });
    expect(await screen.findByText('Reading the first video frame')).toBeTruthy();
    expect(document.querySelector('[aria-busy="true"]')).toBeTruthy();
    // Keep the display at a known second even if a busy CI VM renders slowly.
    clock.mockReturnValue(1_001_250);
    expect(await screen.findByText('1 s elapsed', {}, { timeout: 2500 })).toBeTruthy();
    callback({
      type: 'media_probe_progress',
      data: { media_path: media.path, stage: 'converting_hdr' },
    });
    expect(await screen.findByText('Converting HDR to an SDR preview')).toBeTruthy();
    const refresh = api.listenForStateChange.mock.calls[0][0] as () => void;
    refresh();
    await waitFor(() => expect(api.refreshSnapshot).toHaveBeenCalled());
    expect(screen.getByText('Converting HDR to an SDR preview')).toBeTruthy();
    const ready = structuredClone(snapshot);
    Object.assign(ready.media[0], {
      probe_status: 'ready',
      hdr_format: 'HLG',
      audio_warning: 'Standard audio will be kept. The extra track will be omitted.',
      preview_data_url: 'data:image/jpeg;base64,test',
    });
    api.refreshSnapshot.mockResolvedValue(ready);
    callback({
      type: 'media_info',
      data: {
        media_path: media.path,
        width: 2160,
        height: 3840,
        hdr_format: 'HLG',
        audio_warning: 'Standard audio will be kept. The extra track will be omitted.',
        jpeg_base64: 'test',
      },
    });
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: 'Start selected video' }).hasAttribute('disabled'),
      ).toBe(false),
    );
    expect(screen.queryByText('Converting HDR to an SDR preview')).toBeNull();
    const output = await openOutputSheet(user);
    expect(within(output).getByLabelText('Colour output')).toBeTruthy();
    const hdrTip = within(output).getByRole('button', { name: 'About Colour output' });
    expect(
      document.getElementById(hdrTip.getAttribute('aria-describedby') ?? '')?.textContent,
    ).toMatch(/Converts this HLG video to 8-bit SDR before enhancing/);
    // The note about this video's audio is a warning mark on Audio noise in Clean up & detail.
    expect(screen.queryByRole('region', { name: 'Audio compatibility' })).toBeNull();
    const audioTip = screen.getByRole('button', {
      name: 'Warning: Audio noise',
    });
    expect(
      document.getElementById(audioTip.getAttribute('aria-describedby') ?? '')?.textContent,
    ).toContain('Standard audio will be kept. The extra track will be omitted.');
  });

  async function pickUpscalerInLibrary(
    user: ReturnType<typeof userEvent.setup>,
    rowName: RegExp,
  ): Promise<void> {
    await openFromUpscalerRow(user);
    const library = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('button', { name: rowName }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
  }

  it('switches SeedVR2 to SDR, preserves the custom HDR option, and submits the chosen resolution', async () => {
    const media = { ...video('hdr', true), width: 2160, height: 3840, hdr_format: 'HLG' as const };
    const snapshot = readySnapshot([media]);
    Object.assign(snapshot.settings, {
      task: 'video',
      selected_model_id: 'hat_s_x4',
      selected_video_model_id: 'frame_by_frame',
      video_hdr_mode: 'preserve',
    });
    snapshot.settings.device_id = 'cuda:0';
    snapshot.capabilities.devices[0] = {
      ...snapshot.capabilities.devices[0],
      id: 'cuda:0',
      type: 'rocm',
      name: 'AMD GPU',
    };
    const user = await mountWith(snapshot);
    let output = await openOutputSheet(user);
    expect((within(output).getByLabelText('Colour output') as HTMLSelectElement).value).toBe(
      'preserve',
    );
    await useGreen2Upscaler(user, /^SeedVR2-3B\d quantisations/);
    output = await openOutputSheet(user);
    const hdrAfterSeed = within(output).getByLabelText('Colour output') as HTMLSelectElement;
    expect(hdrAfterSeed.value).toBe('tone_map');
    expect(
      hdrAfterSeed.querySelector<HTMLOptionElement>('option[value="preserve"]')!.disabled,
    ).toBe(true);
    expect(screen.getByText('SDR output selected. This model cannot preserve HDR.')).toBeTruthy();
    // The output resolution is set in Size: 4× is checked, and Target holds the shorter edges.
    const size = screen.getByRole('radiogroup', { name: 'Size' });
    expect(within(size).getByRole('radio', { name: '4×' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    await user.click(within(size).getByRole('radio', { name: /^Target/ }));
    await user.click(
      within(screen.getByRole('group', { name: 'Target resolution' })).getByRole('button', {
        name: '512p',
      }),
    );
    expect(screen.getAllByText('512 × 910 · SDR').length).toBeGreaterThan(0);
    const memory = screen.getByRole('checkbox', { name: 'Reduce GPU memory' }) as HTMLInputElement;
    expect(memory.checked).toBe(true);
    await user.click(memory);
    await user.click(screen.getByRole('button', { name: 'Start selected video' }));
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({
        // The row takes its default quantisation.
        video_model_id: 'seedvr2_3b_q4',
        video_hdr_mode: 'tone_map',
        video_target_resolution: 512,
        video_low_memory: false,
      }),
    );
    await useGreen2Upscaler(user, /^HAT-S ×4/);
    output = await openOutputSheet(user);
    expect((within(output).getByLabelText('Colour output') as HTMLSelectElement).value).toBe(
      'preserve',
    );
    api.chooseCustomModel.mockResolvedValueOnce('/models/mine.safetensors' as never);
    await openGreen2UpscalerLibrary(user);
    await user.click(screen.getByRole('button', { name: /Your own file/ }));
    await user.click(screen.getByRole('button', { name: 'Choose checkpoint…' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
    output = await openOutputSheet(user);
    const hdrCustom = within(output).getByLabelText('Colour output') as HTMLSelectElement;
    expect(hdrCustom.querySelector<HTMLOptionElement>('option[value="preserve"]')!.disabled).toBe(
      false,
    );
    await user.selectOptions(hdrCustom, 'preserve');
    expect(hdrCustom.value).toBe('preserve');
    expect(screen.getByText(/Custom checkpoints need a HAT model/)).toBeTruthy();
  });

  it('keeps a saved HDR preference when reopening SeedVR2', async () => {
    const snapshot = readySnapshot([{ ...video('hdr', true), hdr_format: 'HLG' }]);
    Object.assign(snapshot.settings, {
      task: 'video',
      selected_video_model_id: 'seedvr2_3b',
      video_hdr_mode: 'preserve',
    });
    const user = await mountWith(snapshot);
    const output = await openOutputSheet(user);
    expect((within(output).getByLabelText('Colour output') as HTMLSelectElement).value).toBe(
      'tone_map',
    );
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenCalledWith(
        expect.objectContaining({ video_hdr_mode: 'preserve' }),
      ),
    );
  });

  it('saves the current setup as a named recipe beside the built-in recipes', async () => {
    const snapshot = readySnapshot([image('first', true)]);
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    const name = screen.getByRole('textbox', { name: 'Recipe name' });
    expect(document.activeElement).toBe(name);
    await user.type(name, 'Portrait cleanup');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    expect(api.saveRecipe).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'Portrait cleanup', task: 'upscale', output_bit_depth: 8 }),
    );
  }, 20_000);

  it('keeps a 16-bit output in a saved recipe', async () => {
    const snapshot = readySnapshot([image('first', true)]);
    snapshot.settings = { ...snapshot.settings, output_format: 'png', output_bit_depth: 16 };
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Archive');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    expect(api.saveRecipe).toHaveBeenCalledWith(
      expect.objectContaining({ output_format: 'png', output_bit_depth: 16 }),
    );
  }, 20_000);

  it('offers Edit recipe saving only once there is an instruction', async () => {
    const snapshot = readySnapshot([image('first', true)]);
    snapshot.settings = { ...snapshot.settings, task: 'edit' };
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    const save = screen.getByRole('button', { name: 'Save current as recipe…' });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    expect(save.getAttribute('title')).toBe('Write what to change first.');
  }, 20_000);

  it('lights up a saved recipe while its settings are applied', async () => {
    const snapshot = readySnapshot([image('first', true)]);
    const model = snapshot.catalog.models.find((entry) => entry.native_scale === 4)!;
    snapshot.recipes = [
      {
        id: 'jens67',
        name: 'Jens67',
        task: 'upscale',
        model_id: model.model_id,
        output_scale: 4,
        tile_size: 256,
        halo: 32,
        precision: 'fp32',
        safe_memory: true,
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    const recipe = screen.getByRole('button', { name: /^Jens67/ });
    expect(recipe.getAttribute('aria-pressed')).toBe('false');
    await user.click(recipe);
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull());
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(screen.getByRole('button', { name: /^Jens67/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    expect(screen.getByRole('button', { name: /^Jens67/ }).classList.contains('active')).toBe(true);
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /^Jens67/ }).getAttribute('aria-pressed')).toBe(
        'false',
      ),
    );
  });

  it('offers Update for the applied recipe once Size changes, saving under the same id and name', async () => {
    const snapshot = readySnapshot([image('first', true)]);
    const model = snapshot.catalog.models.find((entry) => entry.native_scale === 4)!;
    snapshot.recipes = [
      {
        id: 'phone',
        name: 'Phone photos',
        task: 'upscale',
        model_id: model.model_id,
        output_scale: 4,
        tile_size: 256,
        halo: 32,
        precision: 'fp32',
        safe_memory: true,
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(screen.queryByRole('button', { name: /^Update/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: /^Phone photos/ }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull());
    await user.click(
      within(screen.getByRole('radiogroup', { name: 'Size' })).getByRole('radio', { name: '2×' }),
    );
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Update “Phone photos”' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    expect(api.saveRecipe).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'phone', name: 'Phone photos', output_scale: 2 }),
    );
  }, 20_000);

  describe('Edit recipes', () => {
    const instruction =
      'Add natural colour to this black-and-white photo. Keep the faces, the lighting and every detail unchanged.';
    const colourise = (overrides: Partial<Recipe> = {}): Recipe => ({
      id: 'colourise',
      name: 'Colourise prints',
      task: 'edit',
      model_id: '',
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'fp32',
      safe_memory: false,
      output_format: 'png',
      edit_prompt: instruction,
      edit_model_id: 'qwen_edit_2511_q2_k',
      edit_speed: 'lightning',
      edit_steps: 0,
      edit_max_dimension: 512,
      edit_seed: 42,
      ...overrides,
    });
    const editHost = (recipes: Recipe[] = []) => {
      const snapshot = qualitySnapshot(16, ['model', 'file']);
      snapshot.settings.edit_speed = 'lightning';
      snapshot.settings.edit_seed = 9;
      snapshot.settings.edit_steps = 0;
      snapshot.recipes = recipes;
      return snapshot;
    };
    const field = () => screen.getByLabelText('What to change') as HTMLTextAreaElement;
    const menuRow = (name: string) => screen.getByRole('button', { name: new RegExp(`^${name}`) });
    const openMenu = (user: ReturnType<typeof userEvent.setup>) =>
      user.click(screen.getByRole('button', { name: 'Recipes' }));
    const applyFromMenu = async (user: ReturnType<typeof userEvent.setup>, name: string) => {
      await openMenu(user);
      await user.click(menuRow(name));
      await waitFor(() => expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull());
    };

    it('a plugin launch that runs an Edit recipe names its launch in the edit start', async () => {
      const current = editHost([colourise()]);
      api.bootstrap.mockResolvedValue(structuredClone(current));
      api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
      api.addMedia.mockImplementation(async () => {
        current.media.push(image('plugin-photo'));
        return ['plugin-photo'];
      });
      api.selectMedia.mockImplementation(async (id: string) => {
        current.media.forEach((item) => (item.selected = item.id === id));
      });
      api.saveSettings.mockImplementation(async (settings: UiSettings) => {
        current.settings = structuredClone(settings);
      });
      api.takeLaunchIntents
        .mockResolvedValueOnce([
          {
            files: ['/tmp/plugin-photo.tif'],
            preset: null,
            recipe: 'Colourise prints',
            auto_start: true,
            launch_id: 'L-edit',
          },
        ])
        .mockResolvedValueOnce([]);

      render(App);

      await waitFor(() => expect(api.startEdit).toHaveBeenCalledTimes(1), { timeout: 3_000 });
      expect(api.startEdit).toHaveBeenCalledWith(
        expect.objectContaining({ media_ids: ['plugin-photo'], launch_ids: ['L-edit'] }),
      );
    });

    it('keeps each staged Edit recipe prompt isolated when two launches arrive back-to-back', async () => {
      const firstRecipe = colourise();
      const secondRecipe: Recipe = {
        ...colourise(),
        id: 'recipe-brighten',
        name: 'Brighten daylight',
        edit_prompt: 'Brighten shadows gently in warm daylight',
      };
      const current = editHost([firstRecipe, secondRecipe]);
      api.bootstrap.mockResolvedValue(structuredClone(current));
      api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
      api.addRequestMedia.mockImplementation(async (paths: string[]) =>
        paths.map((path) => {
          const id = path.split('/').at(-1)!.replace('.tif', '');
          current.media.push(image(id));
          return id;
        }),
      );
      api.selectMedia.mockImplementation(async (id: string) => {
        current.media.forEach((item) => (item.selected = item.id === id));
      });
      api.saveSettings.mockImplementation(async (settings: UiSettings) => {
        current.settings = structuredClone(settings);
      });
      api.takeLaunchIntents
        .mockResolvedValueOnce([
          {
            files: ['/tmp/first.tif'],
            preset: null,
            recipe: 'Colourise prints',
            auto_start: true,
            from_request_file: true,
            launch_id: 'L-edit-1',
          },
          {
            files: ['/tmp/second.tif'],
            preset: null,
            recipe: 'Brighten daylight',
            auto_start: true,
            from_request_file: true,
            launch_id: 'L-edit-2',
          },
        ])
        .mockResolvedValueOnce([]);

      render(App);

      await waitFor(() => expect(api.startEdit).toHaveBeenCalledTimes(2), { timeout: 3_000 });
      expect(api.startEdit).toHaveBeenNthCalledWith(
        1,
        expect.objectContaining({
          media_ids: ['first'],
          launch_ids: ['L-edit-1'],
          prompt: firstRecipe.edit_prompt,
        }),
      );
      expect(api.startEdit).toHaveBeenNthCalledWith(
        2,
        expect.objectContaining({
          media_ids: ['second'],
          launch_ids: ['L-edit-2'],
          prompt: secondRecipe.edit_prompt,
        }),
      );
    });

    it('saves the instruction and the six settings, and the row is active', async () => {
      const snapshot = editHost();
      const user = await mountWith(snapshot);
      api.saveRecipe.mockImplementationOnce(async (recipe: Recipe) => {
        api.refreshSnapshot.mockResolvedValue({
          ...structuredClone(snapshot),
          recipes: [recipe],
        });
      });
      await user.type(field(), `  ${instruction}`);
      await openMenu(user);
      await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
      await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Colourise prints');
      await user.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
      const saved = api.saveRecipe.mock.calls[0][0] as Recipe;
      expect(saved).toMatchObject({
        name: 'Colourise prints',
        task: 'edit',
        model_id: '',
        precision: 'fp32',
        tile_size: 256,
        edit_prompt: instruction,
        edit_model_id: 'qwen_edit_2511_q2_k',
        edit_speed: 'lightning',
        edit_steps: 0,
        edit_max_dimension: 512,
        edit_seed: 9,
      });
      for (const key of [
        'edit_text_encoder',
        'edit_vae',
        'edit_vram_limit_mb',
        'edit_allow_any_size',
        'output_directory',
        'device_id',
      ]) {
        expect(saved).not.toHaveProperty(key);
      }
      await waitFor(() => expect(api.refreshSnapshot).toHaveBeenCalled());
      // The menu stays open after Save.
      if (!screen.queryByRole('group', { name: 'Recipes' })) await openMenu(user);
      const row = await screen.findByRole('button', { name: /^Colourise prints/ });
      expect(row.getAttribute('aria-pressed')).toBe('true');
      expect(row.textContent).toContain('Edit · Add natural colour to this black-and-white photo…');
    }, 20_000);

    it('switches from Upscale & restore to Edit, fills the field and saves the settings once', async () => {
      const snapshot = editHost([colourise()]);
      snapshot.settings.task = 'upscale';
      const user = await mountWith(snapshot);
      api.saveSettings.mockClear();
      await applyFromMenu(user, 'Colourise prints');
      await waitFor(() => expect(field().value).toBe(instruction));
      expect(api.saveSettings).toHaveBeenCalledTimes(1);
      expect(api.saveSettings).toHaveBeenCalledWith(
        expect.objectContaining({
          task: 'edit',
          edit_model_id: 'qwen_edit_2511_q2_k',
          edit_speed: 'lightning',
          edit_steps: 0,
          edit_max_dimension: 512,
          edit_seed: 42,
          recipe_recent: ['colourise'],
        }),
      );
      await openMenu(user);
      expect(menuRow('Colourise prints').getAttribute('aria-pressed')).toBe('true');
    }, 20_000);

    it('replaces typed text so that undo in the field brings it back', async () => {
      const user = await mountWith(editHost([colourise({ edit_prompt: 'Remove [the stamp].' })]));
      await user.type(field(), 'My own words');
      await applyFromMenu(user, 'Colourise prints');
      // The brackets are the user's words, not a slot.
      expect(field().value).toBe('Remove [the stamp].');
      expect(field().selectionStart).toBe(field().selectionEnd);
      await user.keyboard('{Control>}z{/Control}');
      expect(field().value).toBe('My own words');
    }, 20_000);

    it('offers Update after the seed changes and saves it under the same id', async () => {
      const user = await mountWith(editHost([colourise()]));
      await applyFromMenu(user, 'Colourise prints');
      await user.click(screen.getByRole('button', { name: /Advanced.*Size, steps, seed/ }));
      await fireEvent.change(screen.getByLabelText('Seed'), { target: { value: '43' } });
      await openMenu(user);
      await user.click(screen.getByRole('button', { name: 'Update “Colourise prints”' }));
      await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
      expect(api.saveRecipe).toHaveBeenCalledWith(
        expect.objectContaining({
          id: 'colourise',
          name: 'Colourise prints',
          task: 'edit',
          edit_prompt: instruction,
          edit_seed: 43,
        }),
      );
    }, 20_000);

    it('keeps the model when the catalog no longer has the bundle, and sets the instruction', async () => {
      const user = await mountWith(editHost([colourise({ edit_model_id: 'qwen_edit_2509_q4' })]));
      api.saveSettings.mockClear();
      await applyFromMenu(user, 'Colourise prints');
      await waitFor(() => expect(field().value).toBe(instruction));
      expect(api.saveSettings).toHaveBeenCalledTimes(1);
      expect(api.saveSettings).toHaveBeenCalledWith(
        expect.objectContaining({ edit_model_id: 'qwen_edit_2511_q2_k', edit_seed: 42 }),
      );
    }, 20_000);
  });

  it('exposes image recipes, hardware controls, and installed face companions', async () => {
    const user = await mountWith(readySnapshot());
    await chooseTask(user, /^Upscale & restore$/);

    expect(screen.getByRole('button', { name: /^Quick$/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Best$/i })).toBeTruthy();
    const sheet = await openAdvancedSettings(user);
    expect(screen.getByRole('list', { name: 'Stages' })).toBeTruthy();
    // The upscaler is chosen from the sheet's model list, or from Choose others… on the model line.
    expect(within(sheet).getByRole('combobox', { name: 'Upscale model' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Choose others…' })).toBeTruthy();

    const hardware = screen.getByLabelText('Hardware');
    expect(within(hardware).getByRole('option', { name: 'Apple GPU (Metal)' })).toBeTruthy();
    expect(within(hardware).getByRole('option', { name: 'CPU' })).toBeTruthy();

    // Faces need a primary model with a companion; the default Best (RealPLKSR)
    // has none, so the row is not offered until such a model is chosen.
    expect(screen.queryByRole('checkbox', { name: 'Faces' })).toBeNull();
  });

  it.each([['hat_s_x4'], ['hat_l_x4_imagenet']])(
    'does not offer the Faces chip or companion UI for %s',
    async (primaryId) => {
      const snapshot = readySnapshot([image('portrait', true)]);
      snapshot.engine!.features.push('face_aware');
      snapshot.settings.task = 'upscale';
      snapshot.settings.selected_model_id = primaryId;
      snapshot.settings.quality = 'custom';
      await mountWith(snapshot);
      expect(screen.queryByRole('checkbox', { name: 'Faces' })).toBeNull();
      expect(
        screen.queryByRole('button', { name: 'Choose externally downloaded face checkpoint…' }),
      ).toBeNull();
      expect(screen.queryByLabelText(/Face fidelity/)).toBeNull();
      expect(
        screen.getByRole('button', { name: 'Upscale selected' }).hasAttribute('disabled'),
      ).toBe(false);
    },
  );

  it('chooses temporal video models from the library and keeps frame-by-frame options hidden', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    const user = await mountWith(snapshot);

    expect(screen.queryByLabelText('Video engine')).toBeNull();
    expect(document.querySelectorAll('.model-output-note')).toHaveLength(0);
    const oldModelId = (api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings).selected_model_id;

    expect(screen.getByRole('checkbox', { name: 'De-flicker' })).toBeTruthy();
    await openOutputSheet(user);
    expect(screen.getByLabelText('Container')).toBeTruthy();
    expect(screen.getByLabelText(/Video quality · CRF/i)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start selected video' })).toBeTruthy();

    await useGreen2Upscaler(user, /^SeedVR2-3B\d quantisations/);
    expect(api.saveSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({
        selected_video_model_id: 'seedvr2_3b_q4',
        // SeedVR2-3B is Quick's own video model, so Quick stays pressed.
        quality: 'quick',
        selected_model_id: oldModelId,
      }),
    );
    await openGreen2Advanced(user);
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText('SeedVR2-3B Q4')).toBeTruthy();
    expect(within(stages).getByText('Labs · several frames at once')).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Upscale' })).toBeTruthy();
    expect(screen.queryByRole('combobox', { name: 'Content' })).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'De-flicker' })).toBeNull();
    expect(screen.queryByRole('checkbox', { name: /Safe memory mode/i })).toBeNull();
  });

  it.each([false, true])(
    'preserves video options across engine switches with de-flicker %s',
    async (deflicker) => {
      const snapshot = readySnapshot([video('clip', true)]);
      snapshot.engine!.features.push('face_aware');
      Object.assign(snapshot.settings, {
        task: 'video',
        quality: 'custom',
        selected_model_id: 'hat_l_x4_imagenet',
        fixes: [],
        deflicker,
        video_interpolation: 'x2',
      });
      const user = await mountWith(snapshot);
      await useGreen2Upscaler(user, /^SeedVR2-3B\d quantisations/);
      await useGreen2Upscaler(user, /^HAT-L ×4 ImageNet/);
      expect(
        (screen.getByRole('checkbox', { name: 'De-flicker' }) as HTMLInputElement).checked,
      ).toBe(deflicker);
      expect((screen.getByLabelText('Frames') as HTMLSelectElement).value).toBe('x2:after_upscale');
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          selected_video_model_id: 'frame_by_frame',
          deflicker,
          video_interpolation: 'x2',
        }),
      );
      await user.click(screen.getByRole('button', { name: /^Quick/ }));
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ selected_video_model_id: 'frame_by_frame' }),
      );
      expect(screen.getByRole('button', { name: /^Quick/ }).getAttribute('aria-pressed')).toBe(
        'true',
      );
    },
  );

  it('disables interpolation when the engine does not advertise it', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    snapshot.engine!.features = ['video_frame'];
    await mountWith(snapshot);
    expect((screen.getByLabelText('Frames') as HTMLSelectElement).disabled).toBe(true);
  });

  it('allows interpolation for SDR with a saved HDR preference', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    snapshot.settings.video_hdr_mode = 'preserve';
    snapshot.settings.selected_model_id = 'hat_s_x4';
    const user = await mountWith(snapshot);
    const rate = screen.getByLabelText('Frames') as HTMLSelectElement;
    expect(rate.disabled).toBe(false);
    await user.selectOptions(rate, 'x2:after_upscale');
    expect(rate.value).toBe('x2:after_upscale');
  });

  it('distinguishes video recipes by interpolation target and order', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    const model = snapshot.catalog.models.find((entry) => entry.native_scale === 4)!;
    snapshot.recipes = [
      {
        id: 'one',
        name: 'Original recipe',
        task: 'video',
        model_id: model.model_id,
        output_scale: 4,
        tile_size: 256,
        halo: 32,
        precision: 'fp32',
        safe_memory: true,
        video_interpolation: 'off',
        video_interpolation_order: 'after_upscale',
      },
      {
        id: 'two',
        name: 'Motion recipe',
        task: 'video',
        model_id: model.model_id,
        output_scale: 4,
        tile_size: 256,
        halo: 32,
        precision: 'fp32',
        safe_memory: true,
        video_interpolation: 'fps120',
        video_interpolation_order: 'before_upscale',
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: /^Motion recipe/ }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull());
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(
      screen.getByRole('button', { name: /^Motion recipe/ }).getAttribute('aria-pressed'),
    ).toBe('true');
    expect(
      screen.getByRole('button', { name: /^Original recipe/ }).getAttribute('aria-pressed'),
    ).toBe('false');
  });

  it('offers frame interpolation for video, off by default, and sends it with Start', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.catalog.interpolation_models.forEach((model) => (model.installed = true));
    const user = await mountWith(snapshot);
    const rate = screen.getByLabelText('Frames') as HTMLSelectElement;
    expect(rate.value).toBe('off');
    expect(screen.queryByLabelText('Interpolate')).toBeNull();
    expect(screen.queryByRole('list', { name: 'Stages' })).toBeNull();

    await user.selectOptions(rate, 'fps60:before_upscale');
    expect(rate.value).toBe('fps60:before_upscale');
    await openAdvancedSettings(user);
    expect(within(screen.getByRole('list', { name: 'Stages' })).getByText('60 fps')).toBeTruthy();
    expect(screen.getByText(/24 → 60 fps/)).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Start selected video' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({
        task: 'video',
        video_interpolation: 'fps60',
        video_interpolation_order: 'before_upscale',
      }),
    );
  });

  it('moves interpolation before or after upscaling from the plan list', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    snapshot.settings.video_interpolation = 'x2';
    snapshot.settings.video_interpolation_order = 'after_upscale';
    snapshot.catalog.interpolation_models.forEach((model) => (model.installed = true));
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText(/after upscaling/)).toBeTruthy();
    expect(
      within(stages).queryByRole('button', { name: 'Interpolate after upscaling' }),
    ).toBeNull();
    await user.click(within(stages).getByRole('button', { name: 'Interpolate before upscaling' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ video_interpolation_order: 'before_upscale' }),
      ),
    );
    await waitFor(() => expect(within(stages).getByText(/before upscaling/)).toBeTruthy());
    const rows = within(stages).getAllByRole('listitem');
    const order = rows.map((row) => row.textContent ?? '');
    expect(order.findIndex((text) => text.includes('RIFE'))).toBeLessThan(
      order.findIndex((text) => /Upscale/.test(text)),
    );
    expect(
      within(stages).getByRole('button', { name: 'Interpolate after upscaling' }),
    ).toBeTruthy();
  });

  it('downloads the interpolation model when Start needs it', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    snapshot.settings.video_interpolation = 'x2';
    snapshot.catalog.interpolation_models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Download 25 MB, then start video' }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith('rife_4_26', false));
  });

  it('keeps interpolation out of SeedVR2 jobs and HDR preservation', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    snapshot.settings.video_interpolation = 'x2';
    snapshot.catalog.interpolation_models.forEach((model) => (model.installed = true));
    const user = await mountWith(snapshot);
    await useGreen2Upscaler(user, /^SeedVR2-3B\d quantisations/);
    expect(screen.queryByLabelText('Frames')).toBeNull();
    expect(screen.queryByText('Interpolate 2×')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Start selected video' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({
        video_model_id: 'seedvr2_3b_q4',
        video_interpolation: 'off',
        deflicker: false,
      }),
    );
  });

  it.each(['incompatible-runtime', 'directml:0', 'xpu:0', 'openvino:80d1d11eb738'])(
    'blocks unavailable SeedVR2 recipes and downloads on %s',
    async (backend) => {
      const snapshot = readySnapshot([video('clip', true)]);
      snapshot.settings.task = 'video';
      snapshot.settings.selected_video_model_id = 'seedvr2_3b';
      if (backend === 'incompatible-runtime') snapshot.engine!.video_engines = ['spandrel_image'];
      else {
        snapshot.settings.device_id = backend;
        snapshot.capabilities.devices.push(gpu(backend, backend.split(':')[0], 'Test GPU'));
      }
      snapshot.catalog.video_models.forEach((model) => {
        model.installed = false;
      });
      const user = await mountWith(snapshot);
      expect(document.querySelector('.inline-warning')?.textContent).toMatch(/SeedVR2/);
      expect(
        screen.getByRole('button', { name: 'Start selected video' }).matches(':disabled'),
      ).toBe(true);
      expect(screen.queryByRole('button', { name: /^Download / })).toBeNull();
      await useGreen2Upscaler(user, /^SPAN ×4/);
      expect(
        screen.getByRole('button', { name: 'Start selected video' }).matches(':disabled'),
      ).toBe(false);
      expect(api.downloadModel).not.toHaveBeenCalled();
    },
  );

  /** A Mac whose engine also lists FlashVSR, with this much unified memory. */
  function flashSnapshot(unifiedGb: number): AppSnapshot {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    snapshot.engine!.video_engines.push('flashvsr');
    snapshot.capabilities.system_ram_total = unifiedGb * 1024 ** 3;
    return snapshot;
  }

  it('runs FlashVSR on the Apple GPU of a 16 GB Mac and describes it in its own terms', async () => {
    const user = await mountWith(flashSnapshot(16));
    expect(document.querySelectorAll('.model-output-note')).toHaveLength(0);

    const library = await openUpscalerLibrary(user);
    await user.click(within(library).getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ }));
    expect(
      (within(library).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
        .disabled,
    ).toBe(false);
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());

    const memory = screen.getByLabelText('FlashVSR memory');
    expect(memory.textContent).toMatch(
      /windows of 37 frames; each starts with 8\s+frames of run-up/,
    );
    expect(memory.textContent).not.toMatch(/SeedVR2|VAE|per clip|offload/);
    expect(screen.queryByRole('checkbox', { name: 'Reduce GPU memory' })).toBeNull();
    // The Size row picks 2× to 4× or a target resolution, instead of the Output resolution list.
    const size = screen.getByRole('radiogroup', { name: 'Size' });
    expect(
      within(size)
        .getAllByRole('radio')
        .map((radio) => radio.textContent?.trim()),
    ).toEqual(['2×', '3×', '4×', 'Target ▾']);
    expect(screen.getByText(/Above 4×, FlashVSR runs at 4× and resizes the rest/)).toBeTruthy();
    // The only Advanced control is the foot's Advanced settings sheet.
    expect(
      screen
        .queryAllByRole('button', { name: /^Advanced/ })
        .filter((button) => !button.classList.contains('foot-plan')),
    ).toEqual([]);
    expect(screen.queryByRole('checkbox', { name: /De-flicker · Labs/i })).toBeNull();

    // SeedVR2 keeps its own panel and description; the library lists it as one family row.
    await pickUpscaler(user, /^SeedVR2-3B/);
    expect(screen.getByLabelText('SeedVR2 memory').textContent).toMatch(
      /Up to 5 frames per clip · 128 px VAE tiles\./,
    );
    expect(screen.getByText(/Smaller output needs less time and memory/)).toBeTruthy();

    await pickUpscaler(user, /^FlashVSR v1\.1 — Labs/);
    await user.click(screen.getByRole('button', { name: 'Start selected video' }));
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({
        video_model_id: 'flashvsr_v11',
        fix_stages: [],
        deflicker: false,
        video_interpolation: 'off',
        video_hdr_mode: 'tone_map',
      }),
    );
  });

  it.each([
    ['the CPU', 'cpu', 16, true, 'Unavailable', /^FlashVSR cannot run on this device\./],
    [
      'an 8 GB CUDA GPU',
      'cuda:0',
      16,
      true,
      'Needs 12 GB',
      /^FlashVSR needs 12 GB of GPU memory\. This GPU has 8 GB\.$/,
    ],
    [
      'a Mac with 8 GB',
      'mps',
      8,
      true,
      'Needs 16 GB',
      /^FlashVSR needs 16 GB of memory\. This Mac has 8 GB\.$/,
    ],
    [
      'an engine that does not list it',
      'mps',
      16,
      false,
      'Unavailable',
      /^FlashVSR needs the MLX runtime/,
    ],
  ] as const)(
    'keeps FlashVSR unavailable on %s without taking SeedVR2 with it',
    async (_name, deviceId, unifiedGb, listed, tag, reason) => {
      const snapshot = flashSnapshot(unifiedGb);
      if (!listed) snapshot.engine!.video_engines = ['spandrel_image', 'seedvr2'];
      if (deviceId === 'cuda:0') {
        snapshot.capabilities.devices.push({
          ...gpu('cuda:0', 'cuda', 'GPU'),
          total_memory: 8 * 1024 ** 3,
        });
      }
      snapshot.settings.device_id = deviceId;
      snapshot.settings.selected_video_model_id = 'flashvsr_v11';
      const user = await mountWith(snapshot);
      // A saved FlashVSR choice cannot start and says why; the panel that describes this Mac
      // stays away.
      const warning = document.querySelector('.inline-warning');
      expect(warning?.textContent?.trim()).toMatch(reason);
      expect(
        screen.getByRole('button', { name: 'Start selected video' }).matches(':disabled'),
      ).toBe(true);
      expect(screen.queryByLabelText('FlashVSR memory')).toBeNull();

      const library = await openGreen2UpscalerLibrary(user);
      const flashRow = within(library).getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ });
      expect(within(flashRow).getByText(tag)).toBeTruthy();
      expect(within(library).getByText(reason)).toBeTruthy();
      expect(
        (within(library).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
          .disabled,
      ).toBe(true);

      await user.click(
        within(library).getByRole('button', { name: /^SeedVR2-3B\d quantisations/ }),
      );
      const useButton = within(library).getByRole('button', {
        name: 'Use for this job',
      }) as HTMLButtonElement;
      expect(useButton.disabled).toBe(false);
      await user.click(useButton);
      await waitFor(() =>
        expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull(),
      );
      expect(
        screen.getByRole('button', { name: 'Start selected video' }).matches(':disabled'),
      ).toBe(false);
      expect(document.querySelector('.inline-warning')).toBeNull();
    },
  );

  it('shows old temporal settings with quality quick as Quick', async () => {
    const oldSettingsSnapshot = flashSnapshot(16);
    oldSettingsSnapshot.settings.quality = 'quick';
    oldSettingsSnapshot.settings.selected_video_model_id = 'seedvr2_3b';
    const user = await mountWith(oldSettingsSnapshot);
    expect(screen.getByRole('button', { name: 'Recipes' })).toBeTruthy();
    // The saved quality comes first now, also for a video model (as for an image model): Quick
    // stays pressed and nothing says Chosen by you.
    expect(screen.queryAllByTitle(/Chosen by you/)).toHaveLength(0);
    expect(screen.getByRole('button', { name: /^Quick/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    await openGreen2Advanced(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('SeedVR2-3B'),
    ).toBeTruthy();
  });

  it('selects the active video model and marks it Chosen when opening the library', async () => {
    const flashJob = flashSnapshot(16);
    flashJob.settings.selected_video_model_id = 'flashvsr_v11';
    // One video model has finished jobs on this computer, the other none: a time or no time.
    api.modelSpeeds.mockResolvedValueOnce({
      speeds: [],
      runs: [
        {
          model_id: 'flashvsr_v11',
          unit: 'frame',
          seconds: 1.4,
          detail: { width: 480, height: 270, target_resolution: 1080 },
        },
      ],
    });
    const user = await mountWith(flashJob);
    const library = await openUpscalerLibrary(user);
    const flashRow = within(library).getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ });
    expect(flashRow.getAttribute('aria-pressed')).toBe('true');
    expect(within(flashRow).getByText('Chosen')).toBeTruthy();
    await waitFor(() => expect(flashRow.textContent).toContain('≈ 1.4 s'));
    expect(flashRow.textContent).toContain('per frame');
    expect(flashRow.textContent).not.toMatch(/Quality|Speed/);
    // SeedVR2's sizes share one family row.
    const seedRow = within(library).getByRole('button', { name: /^SeedVR2-3B/ });
    // A model without jobs here shows the hardware estimate, marked as one, never a measured time.
    expect(flashRow.textContent).not.toContain('estimate');
    expect(seedRow.textContent).toContain('estimate per frame');
    expect(seedRow.textContent).not.toMatch(/Quality|Speed/);
    await user.click(within(library).getByRole('button', { name: 'Close model library' }));

    // Video Same size has no video rows in For this job and no Use for this job in Video (Labs).
    // Quick keeps Video AI now (it picks FlashVSR there); Per frame leaves it.
    await user.click(screen.getByRole('radio', { name: 'Per frame' }));
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    const restoreLib = await openRestoreLibrary(user);
    expect(within(restoreLib).queryByText('Several frames at once · Labs')).toBeNull();
    await user.click(within(restoreLib).getByRole('button', { name: /Video \(Labs\)/ }));
    await user.click(within(restoreLib).getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ }));
    expect(within(restoreLib).queryByRole('button', { name: 'Use for this job' })).toBeNull();
  });

  it('omits video rows from For this job and Use for this job in Photo upscale', async () => {
    const photoSnap = readySnapshot([image('photo', true)]);
    photoSnap.settings.task = 'upscale';
    const photoUser = await mountWith(photoSnap);
    const photoLib = await openUpscalerLibrary(photoUser);
    expect(within(photoLib).queryByText('Several frames at once · Labs')).toBeNull();
    await photoUser.click(within(photoLib).getByRole('button', { name: /Video \(Labs\)/ }));
    // SeedVR2's sizes share one family row.
    await photoUser.click(within(photoLib).getByRole('button', { name: /^SeedVR2-3B/ }));
    expect(within(photoLib).queryByRole('button', { name: 'Use for this job' })).toBeNull();
  });

  it('lists runnable video models in the model library', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
    snapshot.engine!.video_engines.push('flashvsr');
    const user = await mountWith(snapshot);
    const library = await openGreen2UpscalerLibrary(user);
    expect(
      within(library).getByRole('button', { name: /^SeedVR2-3B\d quantisations/ }),
    ).toBeTruthy();
    expect(within(library).getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ })).toBeTruthy();
  });

  it('marks an unavailable video model in the library and says why', async () => {
    const snapshot = flashSnapshot(8);
    snapshot.catalog.video_models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    expect(document.querySelectorAll('.model-output-note')).toHaveLength(0);
    await chooseMenuItem('view.models');
    const library = await screen.findByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('button', { name: /Video \(Labs\)/ }));
    // FlashVSR has a head of its own now, and SeedVR2 counts its families (3B and 7B).
    expect(within(library).getByText('2 models · multi-frame detail')).toBeTruthy();
    expect(within(library).queryByText('SeedVR2 engines')).toBeNull();
    const row = within(library).getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ });
    expect(within(row).getByText('Needs 16 GB')).toBeTruthy();
    expect(within(library).getAllByText(/^Needs 16 GB$|^Unavailable$/)).toHaveLength(1);
    await user.click(row);
    expect(
      within(library).getByText('FlashVSR needs 16 GB of memory. This Mac has 8 GB.'),
    ).toBeTruthy();
    expect(within(library).getByText('FlashVSR')).toBeTruthy();
  });

  it('shows the precision of the CPU for a model the selected NPU does not run', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.capabilities.devices = [
      {
        id: 'openvino:80d1',
        type: 'npu',
        name: 'Intel(R) AI Boost (NPU)',
        total_memory: 16 * 1024 ** 3,
        free_memory: 8 * 1024 ** 3,
        supports_fp16: false,
        is_integrated: true,
        recommended_tile_sizes: [128, 256],
      },
      ...snapshot.capabilities.devices.filter((device) => device.id === 'cpu'),
    ];
    snapshot.settings.device_id = 'openvino:80d1';
    snapshot.settings.selected_model_id = 'hat_l_x4_imagenet';
    snapshot.settings.precision = 'fp32';
    snapshot.settings.quality = 'custom';
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    const precision = screen.getByLabelText('Precision') as HTMLSelectElement;
    expect(precision.value).toBe('fp32');
  });

  it('keeps processing settings locked while another media item is selected', async () => {
    const snapshot = readySnapshot([image('active-image'), video('next-video', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.runtime.active_job_id = 'image-job';
    const user = await mountWith(snapshot);
    api.saveSettings.mockClear(); // the first start's one-time Quick default
    expect(screen.getByRole('group', { name: 'Processing settings' }).matches(':disabled')).toBe(
      true,
    );
    expect(screen.getByRole('button', { name: 'Add Media…' }).matches(':disabled')).toBe(true);
    // The selected video cannot join an upscale queue: no button, not a disabled one.
    expect(screen.queryByRole('button', { name: 'Add selected to queue' })).toBeNull();
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    expect(api.saveSettings).not.toHaveBeenCalled();
    expect(api.startJobs).not.toHaveBeenCalled();
    // The header says it once, with the explanation as its tooltip; no second line under it.
    const note = screen.getByText('Locked while running');
    expect(note.getAttribute('title')).toBe('Finish or cancel the run to change settings.');
    expect((screen.getByRole('button', { name: 'Recipes' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect(screen.queryByText(/Finish or cancel the queue/)).toBeNull();
    expect(document.querySelector('.settings-lock')).toBeNull();
    const region = screen.getByRole('region', { name: 'Enhancement settings' });
    const described = document.getElementById(region.getAttribute('aria-describedby') ?? '');
    expect(described?.textContent).toBe('Finish or cancel the run to change settings.');
    expect(described?.getAttribute('role')).toBe('status');
  });

  it('disables every control of the Enhance pane while a job runs, help tips apart', async () => {
    const snapshot = readySnapshot([image('active-image')]);
    snapshot.settings.task = 'upscale';
    snapshot.runtime.active_job_id = 'image-job';
    await mountWith(snapshot);
    const region = screen.getByRole('region', { name: 'Enhancement settings' });
    const interactive = [
      ...region.querySelectorAll(
        'button, select, input, textarea, a[href], [role=button], [tabindex]',
      ),
    ].filter((item) => !item.classList.contains('help-tip'));
    expect(interactive.length).toBeGreaterThan(10);
    const open = interactive.filter((item) => !item.matches(':disabled'));
    expect(open.map((item) => item.outerHTML.slice(0, 80))).toEqual([]);
    expect(region.querySelectorAll('.help-tip').length).toBeGreaterThan(0);
  });

  it('shows the same two tasks for photos, videos and no media; a video greys out Edit', async () => {
    const tasks = (): HTMLButtonElement[] =>
      Array.from(screen.getByRole('group', { name: 'Task' }).querySelectorAll('button'));
    const shown = (): unknown[] =>
      tasks().map((b) => [b.textContent, b.getAttribute('aria-pressed'), b.disabled]);

    const user = await mountWith(readySnapshot([image('photo', true)]));
    expect(document.querySelector('.task-caption')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'About Task' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Upscale & restore enlarges photos and artwork, cleans them up, or both. Edit changes a photo from a written prompt.',
    );
    expect(shown()).toEqual([
      ['Upscale & restore', 'true', false],
      ['Edit', 'false', false],
    ]);
    expect(screen.queryByRole('button', { name: /^Restore$/ })).toBeNull();

    cleanup();
    const videoUser = await mountWith(readySnapshot([video('clip', true)]));
    expect(shown()).toEqual([
      ['Upscale & restore', 'true', false],
      ['Edit', 'false', true],
    ]);
    expect(document.querySelector('.task-caption')).toBeNull();
    await videoUser.click(screen.getByRole('button', { name: 'About Task' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Upscale & restore enlarges videos, cleans them up, or both. Edit is for photos.',
    );
    expect(screen.getByRole('group', { name: 'Clean up & detail' })).toBeTruthy();
    expect(screen.getByRole('radiogroup', { name: 'Size' })).toBeTruthy();
    // Pressing the task a video already has changes nothing.
    api.saveSettings.mockClear();
    await videoUser.click(tasks()[0]);
    expect(api.saveSettings).not.toHaveBeenCalled();
    expect(shown()[0]).toEqual(['Upscale & restore', 'true', false]);

    // With the video removed the row stays, and Edit can be chosen again.
    cleanup();
    const empty = readySnapshot([]);
    empty.settings.task = 'video';
    const emptyUser = await mountWith(empty);
    expect(shown()).toEqual([
      ['Upscale & restore', 'true', false],
      ['Edit', 'false', false],
    ]);
    await emptyUser.click(tasks()[1]);
    await waitFor(() => expect(tasks()[1].getAttribute('aria-pressed')).toBe('true'));
  });

  it.each([
    [
      { name: 'Intel(R) UHD Graphics 620', download: 'DirectML' },
      /Runs on the CPU\. This computer has Intel UHD Graphics 620, which the DirectML download of LocalSR can use\./,
      true,
    ],
    [
      { name: 'Intel graphics', download: 'intel-driver' },
      /Runs on the CPU\. Intel graphics can run models once Intel's compute driver, the intel-opencl-icd package, is installed\./,
      false,
    ],
  ] as const)(
    'names the download or driver for a GPU this edition cannot use in the idle status line',
    async (suggestion, text, downloads) => {
      const snapshot = readySnapshot([image('photo', true)]);
      snapshot.settings.device_id = 'cpu';
      snapshot.capabilities.gpu_suggestion = suggestion;
      const user = await mountWith(snapshot);
      const status = document.querySelector('.status-copy') as HTMLElement;
      expect(within(status).getByText(text)).toBeTruthy();
      // Another download of LocalSR gets a link; Intel's driver is a system package, named instead.
      const link = within(status).queryByRole('button', { name: 'Download page' });
      expect(Boolean(link)).toBe(downloads);
      if (link) {
        await user.click(link);
        expect(api.openDownloadPage).toHaveBeenCalledTimes(1);
      }
      // The hint moved: the Plan sheet does not repeat it.
      await chooseTask(user, /^Upscale & restore$/);
      await openAdvancedSettings(user);
      expect(screen.getAllByText(text)).toHaveLength(1);
    },
  );

  it('keeps the CPU hint out of the status line while a job runs or after a failure', async () => {
    const running = readySnapshot([image('photo', true)]);
    running.settings.device_id = 'cpu';
    running.capabilities.gpu_suggestion = { name: 'an NVIDIA GPU', download: 'CUDA' };
    await mountWith(running);
    expect(screen.getByText(/the CUDA download of LocalSR can use/)).toBeTruthy();
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    callback({ type: 'job_started', data: { job_id: 'job-1' } });
    await waitFor(() =>
      expect(screen.queryByText(/the CUDA download of LocalSR can use/)).toBeNull(),
    );
    callback({
      type: 'job_failed',
      data: { job_id: 'job-1', error_message: 'The output folder is not writable.' },
    });
    await waitFor(() =>
      expect(screen.getByRole('alert', { name: 'Last error' }).textContent).toContain(
        'The output folder is not writable.',
      ),
    );
    expect(screen.queryByText(/the CUDA download of LocalSR can use/)).toBeNull();
  });

  it('preserves every executable backend id from worker discovery to job settings', async () => {
    const snapshot = readySnapshot();
    snapshot.capabilities.devices = [
      ...snapshot.capabilities.devices,
      {
        id: 'cuda:0',
        type: 'cuda',
        name: 'NVIDIA GPU (CUDA)',
        total_memory: 12,
        free_memory: 8,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [64, 128],
      },
      {
        id: 'cuda:1',
        type: 'rocm',
        name: 'AMD GPU (ROCm)',
        total_memory: 12,
        free_memory: 8,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [64, 128],
      },
      {
        id: 'xpu:0',
        type: 'xpu',
        name: 'Intel GPU (XPU)',
        total_memory: 8,
        free_memory: 6,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [64, 128],
      },
      {
        id: 'directml:0',
        type: 'directml',
        name: 'Intel(R) Iris(R) Xe Graphics (DirectML)',
        total_memory: 8,
        free_memory: 6,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [64, 128],
      },
      {
        id: 'openvino:8680677d060000000002000000000000',
        type: 'openvino',
        name: 'Intel(R) Graphics (iGPU) (OpenVINO)',
        total_memory: 8,
        free_memory: 6,
        supports_fp16: false,
        is_integrated: true,
        recommended_tile_sizes: [64, 128],
      },
    ];
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Upscale & restore$/);
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Appearance' }));
    // The saved scale is a number; the menu must still show the matching option.
    expect(
      (within(settingsDialog).getByLabelText('Interface text') as HTMLSelectElement).selectedIndex,
    ).toBe(0);

    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    const hardware = within(settingsDialog).getByLabelText('Hardware');

    for (const name of [
      'Apple GPU (Metal)',
      'CPU',
      'NVIDIA GPU (CUDA)',
      'AMD GPU (ROCm)',
      'Intel GPU (XPU)',
      // Adapter names lose the trademark marks, OpenVINO's (iGPU) and a single route's tag.
      'Intel Iris Xe Graphics',
      'Intel Graphics',
    ]) {
      expect(within(hardware).getByRole('option', { name })).toBeTruthy();
    }

    await user.selectOptions(hardware, 'directml:0');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ device_id: 'directml:0' }),
      ),
    );
    expect(
      within(settingsDialog).getByText(/DirectML has not been tested on real hardware yet/),
    ).toBeTruthy();
    expect(
      within(settingsDialog).getByText(/checks once that it gives the same result as the CPU/),
    ).toBeTruthy();
    // ONNX Runtime GPU routes always run FP32: the control says so and cannot change it.
    await openAdvancedSettings(user);
    const precision = screen.getByLabelText('Precision') as HTMLSelectElement;
    expect(precision.disabled).toBe(true);
    expect(precision.value).toBe('fp32');

    await user.selectOptions(hardware, 'openvino:8680677d060000000002000000000000');
    await waitFor(() =>
      expect(within(settingsDialog).queryByText(/DirectML has not been tested/)).toBeNull(),
    );
    expect(
      within(settingsDialog).getByText(/checks once that it gives the same result as the CPU/),
    ).toBeTruthy();
    await openAdvancedSettings(user);
    expect((screen.getByLabelText('Precision') as HTMLSelectElement).disabled).toBe(true);
  });

  it('shows the CPU and starts on it when the saved GPU is no longer listed', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.device_id = 'cuda:7';
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Upscale & restore$/);
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    const hardware = within(settingsDialog).getByLabelText('Hardware') as HTMLSelectElement;
    expect(hardware.selectedOptions[0]?.textContent).toBe('CPU');
    await user.click(within(settingsDialog).getByRole('button', { name: 'Done' }));
    await user.click(screen.getByRole('button', { name: 'Upscale selected' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs).toHaveBeenCalledWith(expect.objectContaining({ device: 'cpu' }));
    // The saved choice stays until the user makes another: the GPU may be plugged in again.
    expect(api.saveSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({ device_id: 'cuda:7' }),
    );
  });

  function gpu(id: string, type: string, name: string): DeviceInfo {
    return {
      id,
      type,
      name,
      total_memory: 8 * 1024 ** 3,
      free_memory: 6 * 1024 ** 3,
      supports_fp16: false,
      is_integrated: true,
      recommended_tile_sizes: [64, 128],
    };
  }

  it('groups a GPU reached through DirectML and OpenVINO under its name, with its routes as options', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.capabilities.devices = [
      ...snapshot.capabilities.devices.filter((device) => device.id === 'cpu'),
      gpu('directml:0', 'directml', 'Intel(R) UHD Graphics 620 (DirectML)'),
      // OpenVINO names the same GPU with its own (iGPU) tag.
      gpu('openvino:8680', 'openvino', 'Intel(R) UHD Graphics 620 (iGPU) (OpenVINO)'),
      gpu('openvino:80d1', 'npu', 'Intel(R) AI Boost (NPU)'),
      gpu('directml:1', 'directml', 'NVIDIA GeForce RTX 3060 (DirectML)'),
    ];
    snapshot.settings.device_id = 'directml:0';
    snapshot.settings.selected_model_id = 'span_photo_x4';
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Upscale & restore$/);
    // The status line ends in the same short tag as the Preset line.
    expect(document.querySelector('.status-detail')?.textContent).toMatch(/· UHD Graphics 620$/);

    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    const hardware = within(settingsDialog).getByLabelText('Hardware') as HTMLSelectElement;

    const groups = [...hardware.querySelectorAll('optgroup')];
    expect(groups.map((group) => group.label)).toEqual(['Intel UHD Graphics 620']);
    expect([...groups[0].querySelectorAll('option')].map((option) => option.textContent)).toEqual([
      'Intel UHD Graphics 620 · DirectML',
      'Intel UHD Graphics 620 · OpenVINO',
    ]);
    // A device reached one way is one entry; the NPU keeps its tag.
    for (const name of ['CPU', 'NVIDIA GeForce RTX 3060', 'Intel AI Boost (NPU)']) {
      expect(within(hardware).getByRole('option', { name })).toBeTruthy();
    }
    expect(hardware.selectedOptions[0].textContent).toBe('Intel UHD Graphics 620 · DirectML');
    expect(hardware.title).toBe('Intel UHD Graphics 620 · DirectML');

    await user.selectOptions(hardware, 'openvino:8680');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ device_id: 'openvino:8680' }),
      ),
    );
    expect(hardware.title).toBe('Intel UHD Graphics 620 · OpenVINO');
    await user.selectOptions(hardware, 'openvino:80d1');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ device_id: 'openvino:80d1' }),
      ),
    );
    expect(within(settingsDialog).getByText(/compiles a model once for the NPU/)).toBeTruthy();
  });

  it('keeps short Hardware entries without optgroups in Settings', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    const hardware = within(settingsDialog).getByLabelText('Hardware') as HTMLSelectElement;
    expect(hardware.querySelector('optgroup')).toBeNull();
  });

  it('keeps the engine route note for the whole job, through a snapshot refresh', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    await mountWith(snapshot);
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const rawNote =
      'RealESRGAN runs on Intel UHD Graphics 620 (DirectML), but slower than on the CPU here (412 ms against 288 ms per tile).';
    const note =
      'this model runs on Intel UHD Graphics 620 (DirectML), but slower than on the CPU here (412 ms against 288 ms per tile).';
    callback({ type: 'job_started', data: { job_id: 'job-1' } });
    callback({ type: 'engine_status', data: { job_id: 'job-1', message: rawNote } });
    expect(await screen.findByText(note)).toBeTruthy();
    callback({
      type: 'progress',
      data: { job_id: 'job-1', percentage: 12, completed_tiles: 3, total_tiles: 25 },
    });
    await waitFor(() =>
      expect(document.querySelector('.status-detail')?.textContent).toContain('3 of 25 tiles'),
    );
    expect(document.querySelector('.status-note')?.textContent).toBe(note);

    // The host keeps the note in its snapshot (worker.rs), so a refresh does not drop it.
    const running = structuredClone(snapshot);
    Object.assign(running.runtime, {
      active_job_id: 'job-1',
      status_title: 'Enhancing',
      status_detail: '4 of 25 tiles',
      progress: 16,
      hardware_note: rawNote,
    });
    api.refreshSnapshot.mockResolvedValue(running);
    const refresh = api.listenForStateChange.mock.calls[0][0] as () => void;
    refresh();
    await waitFor(() =>
      expect(document.querySelector('.status-detail')?.textContent).toContain('4 of 25 tiles'),
    );
    expect(document.querySelector('.status-note')?.textContent).toBe(note);

    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    callback({ type: 'job_completed', data: { job_id: 'job-1', output_path: '/out.png' } });
    await waitFor(() => expect(document.querySelector('.status-note')).toBeNull());
  });

  it('shows the last failure above Advanced and offers Retry on CPU when a GPU caused it', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.capabilities.devices.push(
      gpu('directml:0', 'directml', 'Intel(R) UHD Graphics 620 (DirectML)'),
    );
    snapshot.settings.device_id = 'directml:0';
    const user = await mountWith(snapshot);
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    callback({ type: 'job_started', data: { job_id: 'job-1' } });
    callback({
      type: 'job_failed',
      data: { job_id: 'job-1', error_message: 'The output folder is not writable.' },
    });
    let failure = await screen.findByRole('alert', { name: 'Last error' });
    expect(failure.textContent).toContain('The output folder is not writable.');
    // Not a GPU's fault: the CPU would not help.
    expect(within(failure).queryByRole('button', { name: 'Retry on CPU' })).toBeNull();

    const rejection =
      'RealESRGAN gives different results on Intel UHD Graphics 620 (DirectML) than on the CPU, so LocalSR does not use that GPU for this model. Select the CPU for it.';
    callback({ type: 'job_started', data: { job_id: 'job-2' } });
    await waitFor(() => expect(screen.queryByRole('alert', { name: 'Last error' })).toBeNull());
    callback({ type: 'job_failed', data: { job_id: 'job-2', error_message: rejection } });
    failure = await screen.findByRole('alert', { name: 'Last error' });
    expect(failure.textContent).toContain('Select the CPU for it.');
    await user.click(within(failure).getByRole('button', { name: 'Retry on CPU' }));
    await waitFor(() => expect(api.retryJobOnCpu).toHaveBeenCalledWith('job-2'));
    // Must NOT change the app-wide hardware default or open Settings.
    expect(api.saveSettings).not.toHaveBeenCalledWith(
      expect.objectContaining({ device_id: 'cpu' }),
    );
    expect(screen.queryByRole('dialog', { name: 'Settings' })).toBeNull();
    await waitFor(() => expect(screen.queryByRole('alert', { name: 'Last error' })).toBeNull());
  });

  const driverReset =
    'The graphics driver stopped Intel UHD Graphics 620 (DirectML) while it ran RealESRGAN (device removed or reset). The engine restarts with a fresh device; if this repeats, choose a smaller tile or the CPU.';

  async function failOnTheGpu(): Promise<(message: WorkerEnvelope) => void> {
    // The newest mount's listener.
    const callback = api.listenForWorker.mock.lastCall![0] as (message: WorkerEnvelope) => void;
    callback({ type: 'job_started', data: { job_id: 'job-1' } });
    callback({
      type: 'job_failed',
      data: { job_id: 'job-1', error_message: driverReset, restart_required: true },
    });
    await screen.findByRole('alert', { name: 'Last error' });
    return callback;
  }

  function onTheGpu(): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.capabilities.devices.push(
      gpu('directml:0', 'directml', 'Intel(R) UHD Graphics 620 (DirectML)'),
    );
    snapshot.settings.device_id = 'directml:0';
    snapshot.settings.task = 'upscale';
    return snapshot;
  }

  it('keeps a GPU failure and its Retry on CPU button while the engine restarts after it', async () => {
    const snapshot = onTheGpu();
    await mountWith(snapshot);
    const callback = await failOnTheGpu();
    // The host restarts the engine for a driver reset: its snapshot says so, then Ready.
    const refresh = api.listenForStateChange.mock.calls[0][0] as () => void;
    for (const [worker, title, detail] of [
      ['starting', 'Starting engine', 'The inference process is loading.'],
      ['ready', 'Ready', 'The isolated inference engine is ready.'],
    ]) {
      const restarted = structuredClone(snapshot);
      Object.assign(restarted.runtime, { worker, status_title: title, status_detail: detail });
      api.refreshSnapshot.mockResolvedValue(restarted);
      refresh();
      await waitFor(() =>
        expect(document.querySelector('.status-copy strong')?.textContent ?? '').toMatch(
          new RegExp(`^${title}`),
        ),
      );
    }
    const failure = screen.getByRole('alert', { name: 'Last error' });
    expect(failure.textContent).toContain('device removed or reset');
    expect(within(failure).getByRole('button', { name: 'Retry on CPU' })).toBeTruthy();
    // The next job starts without it.
    callback({ type: 'job_started', data: { job_id: 'job-2' } });
    await waitFor(() => expect(screen.queryByRole('alert', { name: 'Last error' })).toBeNull());
  });

  it('re-queues only the failed job on Retry on CPU without changing device_id or opening anything else', async () => {
    const open = await mountWith(onTheGpu());
    await chooseTask(open, /^Upscale & restore$/);
    await failOnTheGpu();
    const failure = screen.getByRole('alert', { name: 'Last error' });
    await open.click(within(failure).getByRole('button', { name: 'Retry on CPU' }));
    await waitFor(() => expect(api.retryJobOnCpu).toHaveBeenCalledWith('job-1'));
    expect(api.saveSettings).not.toHaveBeenCalledWith(
      expect.objectContaining({ device_id: 'cpu' }),
    );
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  describe('Try again for an engine the host gave up on', () => {
    async function mountStatus(snapshot: AppSnapshot): Promise<ReturnType<typeof userEvent.setup>> {
      api.bootstrap.mockResolvedValue(structuredClone(snapshot));
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
      render(App);
      await waitFor(() =>
        expect(document.querySelector('.status-copy strong')?.textContent).toBe(
          snapshot.runtime.status_title,
        ),
      );
      return userEvent.setup();
    }

    function givenUp(): AppSnapshot {
      const snapshot = readySnapshot([image('photo', true)]);
      Object.assign(snapshot.runtime, {
        worker: 'failed',
        status_title: 'Engine unavailable',
        status_detail: 'The inference engine repeatedly stopped. Try again, or restart LocalSR.',
        engine_retry: true,
      });
      return snapshot;
    }

    it('offers one button beside the disabled primary action and calls the command', async () => {
      const user = await mountStatus(givenUp());
      const bar = within(document.querySelector('footer.status-bar') as HTMLElement);
      expect(bar.getByText(/Try again, or restart LocalSR\./)).toBeTruthy();
      expect(
        (bar.getByRole('button', { name: /^Upscale selected/ }) as HTMLButtonElement).disabled,
      ).toBe(true);
      const button = bar.getByRole('button', { name: 'Try again' }) as HTMLButtonElement;
      expect(button.className).toBe('button');
      let finish: () => void = () => {};
      api.retryEngine.mockReturnValueOnce(new Promise<void>((resolve) => (finish = resolve)));
      await user.click(button);
      expect(api.retryEngine).toHaveBeenCalledTimes(1);
      expect(button.disabled).toBe(true);
      finish();
      await waitFor(() => expect(button.disabled).toBe(false));
    });

    it('is not offered for any other failed or stopped engine', async () => {
      for (const [worker, title] of [
        ['failed', 'Engine incompatible'],
        ['failed', 'Engine unavailable'],
        ['unavailable', 'Engine stopped'],
        ['starting', 'Starting engine'],
      ]) {
        const snapshot = givenUp();
        Object.assign(snapshot.runtime, { worker, status_title: title, engine_retry: false });
        await mountStatus(snapshot);
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
        cleanup();
      }
      await mountWith(readySnapshot([image('photo', true)]));
      expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it("shows the host's refusal in the dialog", async () => {
      const user = await mountStatus(givenUp());
      api.retryEngine.mockRejectedValueOnce(
        'the inference engine is not waiting to be tried again',
      );
      await user.click(screen.getByRole('button', { name: 'Try again' }));
      const dialog = await screen.findByRole('dialog');
      expect(within(dialog).getByText('Could not restart the engine')).toBeTruthy();
      expect(within(dialog).getByText(/not waiting to be tried again/)).toBeTruthy();
    });
  });

  it('shows the CPU hint only for a task the CPU runs, with the engine ready', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.device_id = 'cpu';
    snapshot.settings.task = 'upscale';
    snapshot.capabilities.npu_hint = { name: 'Intel(R) AI Boost', missing: 'compiler' };
    await mountWith(snapshot);
    expect(screen.getByText(/Runs on the CPU\. The NPU \(Intel AI Boost\)/)).toBeTruthy();
    // The engine stopped: no hint beside its status.
    const refresh = api.listenForStateChange.mock.calls[0][0] as () => void;
    const stopped = structuredClone(snapshot);
    Object.assign(stopped.runtime, {
      worker: 'unavailable',
      status_title: 'Engine unavailable',
      status_detail: 'The inference engine could not start.',
    });
    api.refreshSnapshot.mockResolvedValue(stopped);
    refresh();
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Engine unavailable'),
    );
    expect(screen.queryByText(/Runs on the CPU/)).toBeNull();
    cleanup();

    // Editing needs a GPU: neither the CPU nor this NPU runs it.
    const editing = structuredClone(snapshot);
    editing.settings.task = 'edit';
    await mountWith(editing);
    expect(screen.queryByText(/Runs on the CPU/)).toBeNull();
  });

  it("drops an ended job's route note before a benchmark, even after a forced stop", async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    await mountWith(snapshot);
    const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const rawNote =
      'RealESRGAN runs on Intel UHD Graphics 620 (DirectML), but slower than on the CPU here.';
    const note =
      'this model runs on Intel UHD Graphics 620 (DirectML), but slower than on the CPU here.';
    callback({ type: 'job_started', data: { job_id: 'job-1' } });
    callback({ type: 'engine_status', data: { job_id: 'job-1', message: rawNote } });
    expect(await screen.findByText(note)).toBeTruthy();
    // A forced cancellation kills the engine: the host's snapshot no longer has the job.
    const stopped = structuredClone(snapshot);
    // It still carried the old job's note (worker.rs did not clear it on that path).
    Object.assign(stopped.runtime, {
      status_title: 'Cancelled',
      status_detail: 'Work stopped; temporary output removed. Restarting engine…',
      hardware_note: rawNote,
    });
    api.refreshSnapshot.mockResolvedValue(stopped);
    const refresh = api.listenForStateChange.mock.calls[0][0] as () => void;
    refresh();
    await waitFor(() => expect(screen.queryByText(note)).toBeNull());
    callback({
      type: 'benchmark_started',
      data: {
        job_id: 'bench-1',
        workload_version: 'localsr-benchmark-v2',
        measured_frame_count: 3,
      },
    });
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toMatch(/^Benchmark/),
    );
    expect(screen.queryByText(note)).toBeNull();
  });

  it('says in its row that a queue item could not finish, until a later run finishes', async () => {
    const snapshot = readySnapshot([image('photo', true), image('other')]);
    const failed: JobRecord = {
      id: 'job-1',
      media_id: 'photo',
      media_name: 'photo.png',
      media_kind: 'image',
      status: 'failed',
      progress: 0,
      output_path: '',
      error: 'The graphics driver stopped Intel UHD Graphics 620 (DirectML).',
      created_at: 100,
    };
    snapshot.jobs = [failed];
    await mountWith(snapshot);
    const label = screen.getByText('Could not finish');
    expect(label.getAttribute('title')).toBe(failed.error);
    // Sentence case: the row's state style capitalises single words, not this.
    expect(label.classList.contains('failed')).toBe(true);
    expect(screen.getAllByText('Could not finish')).toHaveLength(1);

    const later = structuredClone(snapshot);
    later.jobs = [
      {
        ...failed,
        id: 'job-2',
        status: 'completed',
        error: '',
        output_path: '/out.png',
        created_at: 200,
      },
      failed,
    ];
    api.refreshSnapshot.mockResolvedValue(later);
    const refresh = api.listenForStateChange.mock.calls[0][0] as () => void;
    refresh();
    await waitFor(() => expect(screen.queryByText('Could not finish')).toBeNull());
  });

  it.each(['mps', 'directml:1', 'xpu:0'])(
    'submits one image with the selected %s backend',
    async (device) => {
      const snapshot = readySnapshot([image('first', true)]);
      if (device !== 'mps') {
        snapshot.capabilities.devices = [
          snapshot.capabilities.devices[1],
          {
            ...snapshot.capabilities.devices[0],
            id: device,
            type: device.split(':')[0],
            name: device.startsWith('directml')
              ? 'Intel(R) Iris(R) Xe Graphics (DirectML)'
              : 'Intel GPU (XPU)',
          },
        ];
      }
      snapshot.settings.device_id = device;
      const user = await mountWith(snapshot);
      await chooseTask(user, /^Upscale & restore$/);

      const start = screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement;
      expect(start.disabled).toBe(false);
      await user.click(start);

      await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
      expect(api.startJobs).toHaveBeenCalledWith(
        expect.objectContaining({
          media_ids: ['first'],
          batch_mode: false,
          task: 'upscale',
          device,
        }),
      );
    },
  );

  describe('start buttons with several inputs', () => {
    const startButtons = () =>
      [...document.querySelectorAll('.status-actions .start')] as HTMLButtonElement[];

    it('offers Only this one, then the primary for all, and starts the chosen scope', async () => {
      const snapshot = readySnapshot([image('first', true), image('second'), image('third')]);
      snapshot.settings.task = 'upscale';
      snapshot.settings.batch_mode = true;
      const user = await mountWith(snapshot);

      expect(startButtons().map((b) => b.textContent?.trim())).toEqual([
        'Only this one',
        'Upscale all 3',
      ]);
      expect(startButtons()[0].classList).not.toContain('primary');
      expect(startButtons()[1].classList).toContain('primary');
      expect(screen.getByRole('button', { name: 'Upscale all 3' }).hasAttribute('title')).toBe(
        false,
      );

      await user.click(screen.getByRole('button', { name: 'Only this one' }));
      await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
      expect(api.startJobs).toHaveBeenLastCalledWith(
        expect.objectContaining({ media_ids: ['first'], batch_mode: false }),
      );
      // The scope used is the one File > Start and automatic starts follow afterwards.
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ batch_mode: false }),
      );
    });

    it('starts every compatible item from the primary and stores the scope', async () => {
      const snapshot = readySnapshot([image('first', true), image('second')]);
      snapshot.settings.task = 'upscale';
      snapshot.settings.batch_mode = false;
      const user = await mountWith(snapshot);

      await user.click(screen.getByRole('button', { name: 'Upscale all 2' }));
      await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
      expect(api.startJobs).toHaveBeenCalledWith(
        expect.objectContaining({ media_ids: ['first', 'second'], batch_mode: true }),
      );
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ batch_mode: true }),
      );
    });

    it('tabs from Only this one to the primary, and the primary is the last button', async () => {
      const snapshot = readySnapshot([image('first', true), image('second')]);
      snapshot.settings.task = 'upscale';
      await mountWith(snapshot);
      const buttons = [...document.querySelectorAll('.status-actions button')];
      expect(buttons.at(-1)!.textContent?.trim()).toBe('Upscale all 2');
      expect(buttons.at(-2)!.textContent?.trim()).toBe('Only this one');
    });

    it.each([
      ['denoise', 'Restore all 2', 'Restore selected'],
      ['video', 'Start all 2 videos', 'Start selected video'],
    ] as const)('names the %s task in the primary', async (task, all, single) => {
      const make = task === 'video' ? video : image;
      const snapshot = readySnapshot([make('first', true), make('second')]);
      snapshot.settings.task = task;
      await mountWith(snapshot);
      expect(startButtons().map((b) => b.textContent?.trim())).toEqual(['Only this one', all]);
      cleanup();
      const lone = readySnapshot([make('only', true)]);
      lone.settings.task = task;
      await mountWith(lone);
      expect(startButtons().map((b) => b.textContent?.trim())).toEqual([single]);
    });

    it('says how many inputs are left out and why on the primary', async () => {
      const snapshot = readySnapshot([image('selected', true), image('second'), video('clip')]);
      snapshot.settings.task = 'upscale';
      await mountWith(snapshot);
      const primary = screen.getByRole('button', { name: 'Upscale all 2' });
      expect(primary.getAttribute('title')).toBe(
        '2 image items can be queued with this setup; select the other media type to configure it separately.',
      );
    });

    it('skips unreadable files in the batch count and run, and states visibly how many are skipped', async () => {
      const broken = (id: string, selected = false): MediaItem => ({
        ...image(id, selected),
        probe_status: 'failed',
        error: 'Truncated file.',
        width: 0,
        height: 0,
      });
      const snapshot = readySnapshot([
        broken('broken-a', true),
        image('first'),
        image('second'),
        broken('broken-b'),
      ]);
      snapshot.settings.task = 'upscale';
      const user = await mountWith(snapshot);

      const one = screen.getByRole('button', { name: 'Only this one' }) as HTMLButtonElement;
      expect(one.disabled).toBe(true);
      const all = screen.getByRole('button', { name: 'Upscale all 2' }) as HTMLButtonElement;
      expect(all.disabled).toBe(false);
      expect(screen.getByText("2 files can't be read and are skipped.")).toBeTruthy();

      await user.click(all);
      await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
      expect(api.startJobs).toHaveBeenCalledWith(
        expect.objectContaining({ media_ids: ['first', 'second'], batch_mode: true }),
      );

      cleanup();
      const singleSkip = readySnapshot([image('first', true), image('second'), broken('broken-a')]);
      singleSkip.settings.task = 'upscale';
      await mountWith(singleSkip);
      expect(screen.getByText("1 file can't be read and is skipped.")).toBeTruthy();
    });

    it('gives one primary button with the explanation when only one item can run', async () => {
      const snapshot = readySnapshot([
        video('selected-video', true),
        image('first-image'),
        image('second-image'),
      ]);
      snapshot.settings.batch_mode = true;
      snapshot.settings.task = 'upscale';
      const user = await mountWith(snapshot);

      expect(startButtons().map((b) => b.textContent?.trim())).toEqual(['Start selected video']);
      const why =
        '1 video item can be queued with this setup; select the other media type to configure it separately.';
      const start = screen.getByRole('button', { name: 'Start selected video' });
      expect(start.getAttribute('title')).toBe(why);
      expect((screen.getByRole('button', { name: 'Edit' }) as HTMLButtonElement).disabled).toBe(
        true,
      );
      expect((screen.getByRole('radio', { name: 'Same size' }) as HTMLButtonElement).disabled).toBe(
        false,
      );
      await user.click(start);
      await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
      expect(api.startJobs).toHaveBeenCalledWith(
        expect.objectContaining({ media_ids: ['selected-video'], task: 'video' }),
      );
    });

    describe('Edit batch', () => {
      const batch = (media: MediaItem[], installed: ('model' | 'file')[] = ['model', 'file']) => {
        const snapshot = qualitySnapshot(16, installed);
        snapshot.settings.edit_speed = 'lightning';
        snapshot.media = media;
        return snapshot;
      };
      const two = () => [image('photo', true), image('other')];
      const typeInstruction = (user: ReturnType<typeof userEvent.setup>) =>
        user.type(screen.getByLabelText('What to change'), 'Add natural colour');
      const footCost = () =>
        document.querySelector('.foot-cost')?.textContent?.replace(/\s+/g, ' ').trim() ?? '';

      it('offers Only this one and Edit all 2, the second primary and last', async () => {
        const user = await mountWith(batch(two()));
        await typeInstruction(user);
        expect(startButtons().map((b) => b.textContent?.trim())).toEqual([
          'Only this one',
          'Edit all 2',
        ]);
        expect(startButtons()[0].classList).not.toContain('primary');
        expect(startButtons()[1].classList).toContain('primary');
        expect(startButtons()[1].getAttribute('title')).toBe(
          'Edits 2 photos one after another, each with this instruction and seed 42.',
        );
      });

      it('sends one start_edit with every photo for Edit all and remembers the scope', async () => {
        const snapshot = batch(two());
        snapshot.settings.batch_mode = false;
        const user = await mountWith(snapshot);
        await typeInstruction(user);
        await user.click(screen.getByRole('button', { name: 'Edit all 2' }));
        await waitFor(() => expect(api.startEdit).toHaveBeenCalledTimes(1));
        expect(api.startEdit).toHaveBeenCalledWith(
          expect.objectContaining({
            media_ids: ['photo', 'other'],
            prompt: 'Add natural colour',
            seed: 42,
          }),
        );
        expect(api.saveSettings).toHaveBeenCalledWith(
          expect.objectContaining({ batch_mode: true }),
        );
        expect(api.startJobs).not.toHaveBeenCalled();
      });

      it('sends only the open photo for Only this one', async () => {
        const snapshot = batch(two());
        snapshot.settings.batch_mode = true;
        const user = await mountWith(snapshot);
        await typeInstruction(user);
        await user.click(screen.getByRole('button', { name: 'Only this one' }));
        await waitFor(() => expect(api.startEdit).toHaveBeenCalledTimes(1));
        expect(api.startEdit).toHaveBeenCalledWith(
          expect.objectContaining({ media_id: 'photo', media_ids: ['photo'] }),
        );
      });

      it('disables both buttons until there is an instruction', async () => {
        await mountWith(batch(two()));
        const [one, all] = startButtons();
        expect([one.textContent?.trim(), all.textContent?.trim()]).toEqual([
          'Only this one',
          'Edit all 2',
        ]);
        for (const button of [one, all]) {
          expect(button.disabled).toBe(true);
          expect(button.getAttribute('title')).toBe('Write what to change first.');
        }
      });

      it('downloads the Lightning file first when it is missing', async () => {
        const user = await mountWith(batch(two(), ['model']));
        await typeInstruction(user);
        const [one, all] = startButtons();
        expect(one.getAttribute('title')).toBe('Downloads 850 MB first.');
        expect(all.textContent?.trim()).toBe('Download 850 MB, then edit all 2');
        await user.click(all);
        await waitFor(() =>
          expect(api.downloadModel).toHaveBeenCalledWith('qwen_edit_2511_lightning_4step', false),
        );
      });

      it('counts only the photos when videos are in the list', async () => {
        const user = await mountWith(batch([image('photo', true), video('clip'), image('other')]));
        await typeInstruction(user);
        const all = screen.getByRole('button', { name: 'Edit all 2' });
        expect(all.getAttribute('title')).toBe(
          '2 image items can be queued with this setup; select the other media type to configure it separately.',
        );
      });

      it('gives the real block reason on the batch button when editing is unavailable and a video is listed', async () => {
        const snapshot = batch([image('photo', true), video('clip'), image('other')]);
        snapshot.capabilities.devices = snapshot.capabilities.devices.filter(
          (device) => device.id === 'cpu',
        );
        snapshot.settings.device_id = 'cpu';
        const user = await mountWith(snapshot);
        await typeInstruction(user);
        const [one, all] = startButtons();
        expect([one.textContent?.trim(), all.textContent?.trim()]).toEqual([
          'Only this one',
          'Edit all 2',
        ]);
        for (const button of [one, all]) {
          expect(button.disabled).toBe(true);
          expect(button.getAttribute('title')).toBe(
            'Editing needs Apple Silicon or a CUDA/ROCm GPU; none was detected.',
          );
        }
      });

      it('puts the count on the cost line for a batch, and not after Only this one', async () => {
        api.estimateEdit.mockImplementation(
          async (input: StartEditInput) => 140 * (input.media_ids?.length ?? 1),
        );
        const snapshot = batch(two());
        snapshot.settings.batch_mode = true;
        const user = await mountWith(snapshot);
        // The host keeps what the window saved.
        api.refreshSnapshot.mockImplementation(async () => ({
          ...structuredClone(snapshot),
          settings: structuredClone(api.saveSettings.mock.lastCall?.[0] ?? snapshot.settings),
        }));
        await typeInstruction(user);
        await waitFor(() => expect(footCost()).toBe('about 4:40 for 2 edits'), { timeout: 4000 });
        expect(api.estimateEdit).toHaveBeenCalledWith(
          expect.objectContaining({ media_ids: ['photo', 'other'] }),
        );
        await user.click(screen.getByRole('button', { name: 'Only this one' }));
        await waitFor(() => expect(footCost()).toBe('about 2:20'), { timeout: 4000 });
      });

      it('offers no start and nothing to add while a queue of edits runs', async () => {
        const running = (media: string, status: JobRecord['status']): JobRecord => ({
          id: `job-${media}`,
          media_id: media,
          media_name: `${media}.png`,
          media_kind: 'image',
          status,
          progress: 0,
          output_path: '',
          error: '',
          created_at: 1,
        });
        const snapshot = batch([image('photo', true), image('other'), image('third')]);
        snapshot.settings.batch_mode = true;
        snapshot.runtime.active_job_id = 'job-photo';
        snapshot.jobs = [running('photo', 'running'), running('other', 'queued')];
        await mountWith(snapshot);
        expect(startButtons()).toEqual([]);
        expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy();
        const add = screen.queryByRole('button', { name: /^Add .* to queue$/ });
        expect(add === null || (add as HTMLButtonElement).disabled).toBe(true);
      });

      it('after a stop, edits the other 3 of 5 with the same settings until something changes', async () => {
        const photos = [1, 2, 3, 4, 5].map((n) => image(`p${n}`, n === 1));
        const snapshot = batch(photos);
        snapshot.settings.batch_mode = true;
        const ended = (n: number, status: JobRecord['status']): JobRecord => ({
          id: `edit-${n}`,
          media_id: `p${n}`,
          media_name: `p${n}.png`,
          media_kind: 'image',
          status,
          progress: status === 'completed' ? 100 : 0,
          output_path: status === 'completed' ? `/out/p${n}_localsr_edit_0000000${n}.png` : '',
          error: '',
          created_at: n,
          model_id: 'qwen_edit_2511_q2_k',
        });
        const user = await mountWith(snapshot);
        await typeInstruction(user);
        // The batch ran two edits, then Cancel queue stopped it.
        const stopped = structuredClone(snapshot);
        stopped.jobs = [
          ended(1, 'completed'),
          ended(2, 'completed'),
          ended(3, 'cancelled'),
          ended(4, 'cancelled'),
          ended(5, 'cancelled'),
        ];
        api.refreshSnapshot.mockResolvedValue(structuredClone(stopped));
        await user.click(screen.getByRole('button', { name: 'Edit all 5' }));
        await waitFor(() => expect(api.startEdit).toHaveBeenCalledTimes(1));
        const rest = await screen.findByRole('button', { name: 'Edit the other 3' });
        expect(startButtons().map((b) => b.textContent?.trim())).toEqual([
          'Only this one',
          'Edit all 5',
          'Edit the other 3',
        ]);
        expect(rest.classList).toContain('primary');
        expect(startButtons()[1].classList).not.toContain('primary');
        expect(rest.getAttribute('title')).toBe(
          'Edits the 3 photos of the last batch that have no result yet, with this instruction and seed 42.',
        );
        await user.click(rest);
        await waitFor(() => expect(api.startEdit).toHaveBeenCalledTimes(2));
        expect(api.startEdit).toHaveBeenLastCalledWith(
          expect.objectContaining({
            media_ids: ['p3', 'p4', 'p5'],
            prompt: 'Add natural colour',
            seed: 42,
          }),
        );
        // Another seed is another batch: the offer goes.
        await screen.findByRole('button', { name: 'Edit the other 3' });
        await user.click(screen.getByRole('button', { name: /Advanced.*Size, steps, seed/ }));
        const seed = screen.getByLabelText('Seed') as HTMLInputElement;
        await fireEvent.change(seed, { target: { value: '43' } });
        await waitFor(() =>
          expect(screen.queryByRole('button', { name: 'Edit the other 3' })).toBeNull(),
        );
        await fireEvent.change(seed, { target: { value: '42' } });
        await screen.findByRole('button', { name: 'Edit the other 3' });
        // So does a changed list.
        const shorter = structuredClone(stopped);
        shorter.media = shorter.media.filter((media) => media.id !== 'p5');
        api.refreshSnapshot.mockResolvedValue(shorter);
        (api.listenForStateChange.mock.calls[0][0] as () => void)();
        await waitFor(() =>
          expect(screen.queryByRole('button', { name: /^Edit the other/ })).toBeNull(),
        );
      });
    });

    it('puts the scope after the download note and the note in the tooltip of Only this one', async () => {
      const snapshot = readySnapshot([image('first', true), image('second')]);
      snapshot.settings.task = 'upscale';
      snapshot.settings.quality = 'best';
      snapshot.settings.selected_model_id = 'realplksr_nomoswebphoto_x4';
      snapshot.catalog.models.find(
        (model) => model.model_id === 'realplksr_nomoswebphoto_x4',
      )!.installed = false;
      const user = await mountWith(snapshot);
      const [one, all] = startButtons();
      expect(one.textContent?.trim()).toBe('Only this one');
      expect(one.getAttribute('title')).toMatch(/^Downloads [\d.]+ MB first/);
      expect(all.textContent?.trim()).toMatch(/^Download [\d.]+ MB, then upscale all 2$/);
      await user.click(all);
      await waitFor(() =>
        expect(api.downloadModel).toHaveBeenCalledWith('realplksr_nomoswebphoto_x4', false),
      );
    });

    it('leaves the buttons to the one input as before', async () => {
      await mountWith(readySnapshot([image('only', true)]));
      expect(startButtons().map((b) => b.textContent?.trim())).toEqual(['Upscale selected']);
    });
  });

  it('reconciles a native photo launch with a persisted video task without requiring a preset', async () => {
    const current = readySnapshot();
    current.settings.task = 'video';
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async () => {
      current.media.push(image('opened-photo', true));
      return ['opened-photo'];
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockImplementation(async (settings: UiSettings) => {
      current.settings = structuredClone(settings);
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/opened-photo.png'], preset: null, recipe: null, auto_start: false },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await screen.findAllByText('opened-photo.png');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({ task: 'upscale' })),
    );
    expect(screen.getByRole('button', { name: /^Upscale & restore$/ }).classList).toContain(
      'active',
    );
    expect((screen.getByRole('radio', { name: 'Same size' }) as HTMLButtonElement).disabled).toBe(
      false,
    );
    expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({ task: 'upscale' }));
  });

  it('hides a status bar button whose count would be 0 and keeps no room for it', async () => {
    const queued = (id: string, status: JobRecord['status']): JobRecord => ({
      id: `job-${id}`,
      media_id: id,
      media_name: `${id}.png`,
      media_kind: 'image',
      status,
      progress: 0,
      output_path: '',
      error: '',
      created_at: 1,
    });
    const snapshot = readySnapshot([image('first', true), image('second')]);
    snapshot.settings.batch_mode = true;
    snapshot.settings.task = 'upscale';
    snapshot.runtime.active_job_id = 'job-first';
    snapshot.jobs = [queued('first', 'running'), queued('second', 'queued')];
    await mountWith(snapshot);
    expect(screen.queryByRole('button', { name: /^Add \d+ to queue$/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy();
    expect(
      [...document.querySelectorAll('.status-actions .button')].map((b) => b.textContent),
    ).toEqual(['Cancel runs for this photo', 'Cancel queue']);
    cleanup();

    // Between two jobs of a queue every item is queued: there is nothing to start.
    snapshot.runtime.active_job_id = '';
    snapshot.jobs = [queued('first', 'queued'), queued('second', 'queued')];
    await mountWith(snapshot);
    expect(screen.queryByRole('button', { name: /^Start \d+ items?$/ })).toBeNull();
  });

  describe('adding to a running queue', () => {
    const job = (n: number, status: JobRecord['status']): JobRecord => ({
      id: `job-${n}`,
      media_id: `p${n}`,
      media_name: `p${n}.png`,
      media_kind: 'image',
      status,
      progress: status === 'running' ? 40 : 0,
      output_path: '',
      error: status === 'failed' ? 'broke' : '',
      created_at: 1_000, // one enqueue: the jobs of a batch are created together
    });
    // p1-p3 finished, p4 runs, p5-p7 wait: the queue of one run.
    const running = (extra: MediaItem[] = [], selected = 'p4', batch = true) => {
      const media = [1, 2, 3, 4, 5, 6, 7].map((n) => image(`p${n}`, `p${n}` === selected));
      const snapshot = readySnapshot([...media, ...extra]);
      for (const item of snapshot.media) item.selected = item.id === selected;
      snapshot.settings.batch_mode = batch;
      snapshot.settings.task = 'upscale';
      snapshot.runtime.active_job_id = 'job-4';
      snapshot.jobs = [
        job(7, 'queued'),
        job(6, 'queued'),
        job(5, 'queued'),
        job(4, 'running'),
        job(3, 'completed'),
        job(2, 'completed'),
        job(1, 'completed'),
      ];
      return snapshot;
    };
    const addButton = () => screen.queryByRole('button', { name: /^Add (selected|\d+) to queue$/ });

    it('offers nothing while every input has a job in this run', async () => {
      await mountWith(running());
      expect(addButton()).toBeNull();
    });

    it('counts only the inputs added after the queue started', async () => {
      await mountWith(running([image('n1'), image('n2')]));
      expect(addButton()?.textContent).toBe('Add 2 to queue');
    });

    it('does not count an input whose job in this run failed or was cancelled', async () => {
      const snapshot = running([image('n1'), image('n2')]);
      snapshot.jobs[6] = job(1, 'failed');
      snapshot.jobs[5] = job(2, 'cancelled');
      await mountWith(snapshot);
      expect(addButton()?.textContent).toBe('Add 2 to queue');
    });

    it('counts a finished picture from an earlier run as old, but not as new input once it ran', async () => {
      const snapshot = running([image('n1')]);
      snapshot.jobs.push({ ...job(8, 'completed'), media_id: 'n1', created_at: 10 });
      await mountWith(snapshot);
      // The earlier run's job is not part of this run, so the picture is still offered.
      expect(addButton()?.textContent).toBe('Add 1 to queue');
    });

    it('offers Add selected to queue only for a selected input that is new', async () => {
      await mountWith(running([image('n1')], 'p2', false));
      expect(addButton()).toBeNull();
      cleanup();
      await mountWith(running([image('n1')], 'p4', false));
      expect(addButton()).toBeNull();
      cleanup();
      await mountWith(running([image('n1')], 'p6', false));
      expect(addButton()).toBeNull();
      cleanup();
      await mountWith(running([image('n1')], 'n1', false));
      expect(addButton()?.textContent).toBe('Add selected to queue');
    });

    it('shows the button when new inputs arrive while the queue runs', async () => {
      const current = running();
      api.bootstrap.mockResolvedValue(structuredClone(current));
      api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
      render(App);
      await screen.findByRole('button', { name: 'Cancel queue' });
      expect(addButton()).toBeNull();
      current.media.push(image('n1'), image('n2'));
      await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());
      (api.listenForStateChange.mock.calls[0][0] as () => void)();
      await waitFor(() => expect(addButton()?.textContent).toBe('Add 2 to queue'));
    });

    it('leaves the idle counts alone once the queue has ended', async () => {
      const snapshot = running();
      snapshot.runtime.active_job_id = '';
      snapshot.jobs = snapshot.jobs.map((entry) => ({ ...entry, status: 'completed' }));
      await mountWith(snapshot);
      expect(screen.getByRole('button', { name: 'Only this one' })).toBeTruthy();
      expect(screen.getByRole('button', { name: /all 7/i })).toBeTruthy();
    });
  });

  it('has no Process line and keeps the scope buttons out of the Media pane', async () => {
    const snapshot = readySnapshot([image('first', true), image('second')]);
    snapshot.settings.task = 'upscale';
    await mountWith(snapshot);
    expect(document.querySelector('.process-scope')).toBeNull();
    expect(document.querySelector('.media-pane')!.textContent).not.toMatch(/Process|All 2/);
    expect(screen.queryByRole('button', { name: 'Selected' })).toBeNull();
  });

  it('shows no scope buttons while a queue runs', async () => {
    const snapshot = readySnapshot([image('first', true), image('second')]);
    snapshot.settings.task = 'upscale';
    snapshot.runtime.active_job_id = 'running-job';
    await mountWith(snapshot);
    expect(screen.queryByRole('button', { name: 'Only this one' })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Upscale all/ })).toBeNull();
  });

  it('keeps controls locked through cancellation and unlocks after the worker stops', async () => {
    const current = readySnapshot([video('clip', true)]);
    current.settings.task = 'video';
    current.settings.selected_model_id = 'span_photo_x4';
    current.runtime.active_job_id = 'running-video';
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.cancelJobs.mockImplementation(async () => {
      current.runtime.status_title = 'Cancelling';
    });
    render(App);
    const user = userEvent.setup();
    const cancel = await screen.findByRole('button', { name: 'Cancel' });
    await user.click(cancel);
    expect(screen.getByRole('button', { name: 'Stopping…' }).matches(':disabled')).toBe(true);
    const sheet = await openAdvancedSettings(user);
    const upscalerControls = () => [
      screen.getByRole('button', { name: 'Choose others…' }).matches(':disabled'),
      within(sheet).getByRole('combobox', { name: 'Upscale model' }).matches(':disabled'),
    ];
    expect(upscalerControls()).toEqual([true, true]);
    current.runtime.active_job_id = '';
    current.runtime.status_title = 'Cancelled';
    const refresh = api.listenForStateChange.mock.calls[0][0] as () => void;
    refresh();
    await waitFor(() => expect(upscalerControls()).toEqual([false, false]));
    expect(api.cancelJobs).toHaveBeenCalledTimes(1);
  });

  it('keeps the settings locked while the next queued job has not shown up yet', async () => {
    const current = readySnapshot([image('first', true), image('second')]);
    current.settings.task = 'upscale';
    const queued = (id: string, media: string, status: 'running' | 'queued') => ({
      id,
      media_id: media,
      media_name: `${media}.png`,
      media_kind: 'image' as const,
      status,
      progress: 0,
      output_path: '',
      error: '',
      created_at: 1,
    });
    current.runtime.active_job_id = 'job-1';
    current.jobs = [queued('job-1', 'first', 'running'), queued('job-2', 'second', 'queued')];
    await mountWith(current);
    const listener = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    // job-1 ends; the host already runs job-2, but the window learns of it with its next refresh.
    listener({ type: 'job_completed', data: { job_id: 'job-1', output_path: '/out/first.png' } });
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent ?? '').toMatch(/^Complete/),
    );
    expect(screen.getByRole('button', { name: /^Best/ }).matches(':disabled')).toBe(true);
  });

  describe('after Cancel queue, while the engine still stops', () => {
    const lane = (id: string, media: string, status: JobRecord['status'], created = 10) => ({
      id,
      media_id: media,
      media_name: `${media}.png`,
      media_kind: 'image' as const,
      status,
      progress: 40,
      output_path: '',
      error: '',
      created_at: created,
      elapsed_seconds: status === 'completed' ? 31 : 0,
    });
    const stopping = () => {
      const current = readySnapshot(['a', 'b', 'c', 'd', 'e'].map((id, i) => image(id, i === 0)));
      current.settings.task = 'upscale';
      current.settings.batch_mode = true;
      current.runtime.active_job_id = 'j2';
      current.runtime.active_batch_job_ids = ['j2', 'j3'];
      current.runtime.status_title = 'Processing';
      current.runtime.status_detail = 'Finishing the other photos of this batch. · ETA ≈ 9s';
      current.runtime.progress = 40;
      current.jobs = [
        lane('j1', 'a', 'completed'),
        lane('j2', 'b', 'cancelling'),
        lane('j3', 'c', 'cancelling'),
        lane('j4', 'd', 'cancelled'),
        lane('j5', 'e', 'cancelled'),
      ];
      return current;
    };
    const strong = () => document.querySelector('.status-copy strong')?.textContent;
    const mountNow = async (current: AppSnapshot) => {
      api.bootstrap.mockResolvedValue(structuredClone(current));
      api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
      render(App);
    };
    const rowTexts = () =>
      [...document.querySelectorAll('.media-pane .media-row')].map((row) => row.textContent);

    it('shows Stopping in the bar, the buttons and the rows of a 2-lane batch', async () => {
      await mountNow(stopping());
      await waitFor(() => expect(strong()).toBe('Stopping…'));
      const detail = document.querySelector('.status-detail')!.textContent;
      expect(detail).toContain('Stopping 2 photos');
      expect(detail).not.toContain('up to 8 s');
      expect(document.querySelector('.status-bar')!.textContent).not.toMatch(/ETA|≈|40%/);
      expect(screen.queryByRole('button', { name: 'Cancel queue' })).toBeNull();
      expect(screen.getByRole('button', { name: 'Stopping…' }).matches(':disabled')).toBe(true);
      expect(screen.queryByRole('button', { name: /^Add \d+ to queue/ })).toBeNull();
      expect(screen.queryByRole('button', { name: /Only this one|all \d+/i })).toBeNull();
      const rows = rowTexts();
      expect(rows[0]).toContain('Done · 31 s');
      expect(rows[1]).toContain('Stopping…');
      expect(rows[2]).toContain('Stopping…');
      expect(rows[3]).not.toMatch(/Stopping|Queued|Running|Done/);
      expect(rows[4]).not.toMatch(/Stopping|Queued|Running|Done/);
    });

    it('says what a single stopping job waits for', async () => {
      const current = stopping();
      current.runtime.active_batch_job_ids = [];
      current.jobs = [lane('j2', 'b', 'cancelling')];
      await mountNow(current);
      await waitFor(() => expect(strong()).toBe('Stopping…'));
      expect(document.querySelector('.status-detail')!.textContent).toContain(
        'Waiting for the engine to stop.',
      );
      expect(screen.getByRole('button', { name: 'Stopping…' }).matches(':disabled')).toBe(true);
    });

    it('returns to idle with one Stopped line and the idle buttons', async () => {
      const current = stopping();
      current.media = current.media.map((item) => ({ ...item, selected: item.id === 'b' }));
      api.bootstrap.mockResolvedValue(structuredClone(current));
      api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
      render(App);
      await waitFor(() => expect(strong()).toBe('Stopping…'));
      current.runtime.active_job_id = '';
      current.runtime.active_batch_job_ids = [];
      current.runtime.status_title = 'Cancelled';
      current.runtime.status_detail = 'Temporary output was cleaned up.';
      current.jobs = current.jobs.map((entry) => ({
        ...entry,
        status: entry.status === 'completed' ? 'completed' : 'cancelled',
      }));
      (api.listenForStateChange.mock.calls[0][0] as () => void)();
      await waitFor(() => expect(strong()).toBe('Cancelled'));
      expect(document.querySelector('.status-detail')!.textContent).toBe(
        'Stopped. 1 of 5 finished.',
      );
      expect(screen.queryByRole('button', { name: 'Stopping…' })).toBeNull();
    });
  });

  it('asks before Clear: Cancel keeps the list, confirming clears it', async () => {
    const snapshot = readySnapshot([image('first', true), image('second', false)]);
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Clear' }));
    expect(screen.getByRole('dialog').textContent).toContain('Clear all 2 items from the list?');
    expect(screen.getByRole('dialog').textContent).toContain('not deleted');
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(api.clearMedia).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Clear' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(api.clearMedia).toHaveBeenCalledTimes(1));
  });

  it('appends from the main Add Media action even in single mode', async () => {
    const snapshot = readySnapshot([image('first', true)]);
    api.chooseMediaFiles.mockResolvedValueOnce(['/private/second.png']);
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Add Media…' }));

    await waitFor(() => expect(api.addMedia).toHaveBeenCalledWith(['/private/second.png'], false));
  });

  it('collects separate file-manager launches into one explicit batch', async () => {
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async (paths: string[]) => {
      for (const path of paths) {
        const id = path.split('/').at(-1)!.replace('.png', '');
        current.media.push(image(id, current.media.length === 0));
      }
      return paths.map((path) =>
        path
          .split('/')
          .at(-1)!
          .replace(/\.(png|mp4)$/, ''),
      );
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockImplementation(async (settings: UiSettings) => {
      current.settings = structuredClone(settings);
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/first.png'], preset: null, recipe: null, auto_start: true },
        { files: ['/private/second.png'], preset: null, recipe: null, auto_start: true },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1), { timeout: 2_000 });
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({
        media_ids: ['first', 'second'],
        batch_mode: true,
        task: 'upscale',
      }),
    );
    expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({ batch_mode: true }));
  });

  it('names the launches whose own start it is, so only it uses the folders they asked for', async () => {
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async (paths: string[]) => {
      for (const path of paths) {
        const id = path.split('/').at(-1)!.replace('.png', '');
        current.media.push(image(id, current.media.length === 0));
      }
      return paths.map((path) =>
        path
          .split('/')
          .at(-1)!
          .replace(/\.(png|mp4)$/, ''),
      );
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockImplementation(async (settings: UiSettings) => {
      current.settings = structuredClone(settings);
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/private/first.png'],
          preset: null,
          recipe: null,
          auto_start: true,
          launch_id: 'L1',
        },
        {
          files: ['/private/second.png'],
          preset: null,
          recipe: null,
          auto_start: true,
          launch_id: 'L2',
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    // Each request starts on its own, named by its own launch.
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(2), { timeout: 3_000 });
    expect(api.startJobs).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({ media_ids: ['first'], launch_ids: ['L1'] }),
    );
    expect(api.startJobs).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ media_ids: ['second'], launch_ids: ['L2'] }),
    );
  });

  const upscaleHost = (media: MediaItem[] = []) => {
    const current = readySnapshot(media);
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    const add = async (paths: string[]) => {
      for (const path of paths) {
        const id = path.split('/').at(-1)!.replace('.png', '');
        current.media.push(image(id, current.media.length === 0));
      }
      return paths.map((path) => path.split('/').at(-1)!.replace('.png', ''));
    };
    api.addMedia.mockImplementation(add);
    api.addRequestMedia.mockImplementation(add);
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockImplementation(async (settings: UiSettings) => {
      current.settings = structuredClone(settings);
    });
    return current;
  };

  it('starts each request with its own settings, one after the other', async () => {
    upscaleHost();
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/private/first.png'],
          preset: 'quick',
          recipe: null,
          auto_start: true,
          launch_id: 'L1',
        },
        {
          files: ['/private/second.png'],
          preset: 'best',
          recipe: null,
          auto_start: true,
          launch_id: 'L2',
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(2), { timeout: 3_000 });
    const [first, second] = api.startJobs.mock.calls.map((call) => call[0] as StartBatchInput);
    expect(first).toMatchObject({ media_ids: ['first'], launch_ids: ['L1'] });
    expect(first.ui?.quality).toBe('quick');
    expect(second).toMatchObject({ media_ids: ['second'], launch_ids: ['L2'] });
    expect(second.ui?.quality).toBe('best');
  });

  it('a request that fails does not drop the next one', async () => {
    const current = upscaleHost();
    api.addMedia.mockRejectedValueOnce('unsupported media file type');
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/private/broken.xyz'],
          preset: null,
          recipe: null,
          auto_start: true,
          launch_id: 'L1',
        },
        {
          files: ['/private/fine.png'],
          preset: null,
          recipe: null,
          auto_start: true,
          launch_id: 'L2',
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1), { timeout: 3_000 });
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({ media_ids: ['fine'], launch_ids: ['L2'] }),
    );
    expect(current.media.map((item) => item.id)).toEqual(['fine']);
  });

  it('a request with a missing recipe does not stop an earlier request from starting', async () => {
    upscaleHost();
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/private/first.png'],
          preset: null,
          recipe: null,
          auto_start: true,
          launch_id: 'L1',
        },
        {
          files: ['/private/second.png'],
          preset: null,
          recipe: 'Gone',
          auto_start: true,
          launch_id: 'L2',
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1), { timeout: 3_000 });
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({ media_ids: ['first'], launch_ids: ['L1'] }),
    );
  });

  it('adds the files of a request file through the photos-only path', async () => {
    upscaleHost();
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/private/from-plugin.png'],
          preset: null,
          recipe: null,
          auto_start: false,
          from_request_file: true,
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await waitFor(() =>
      expect(api.addRequestMedia).toHaveBeenCalledWith(['/private/from-plugin.png'], undefined),
    );
    expect(api.addMedia).not.toHaveBeenCalled();
  });

  it('asks for explicit approval before adding files from an unsigned request file, and dismisses on cancel', async () => {
    const user = userEvent.setup();
    upscaleHost();
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/private/downloaded.png'],
          preset: null,
          recipe: null,
          auto_start: false,
          untrusted_run_file: true,
          untrusted_request_id: 'untrusted-1',
          from_request_file: true,
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    expect(await screen.findByText('Add photos from external request file?')).toBeTruthy();
    expect(screen.getByText(/\/private\/downloaded\.png/)).toBeTruthy();
    // Nothing was granted, added, probed, or selected before explicit consent.
    expect(api.addRequestMedia).not.toHaveBeenCalled();
    expect(api.addMedia).not.toHaveBeenCalled();
    expect(api.approveUntrustedLaunchRequest).not.toHaveBeenCalled();
    expect(api.selectMedia).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() =>
      expect(api.dismissUntrustedLaunchRequest).toHaveBeenCalledWith('untrusted-1'),
    );
    expect(api.approveUntrustedLaunchRequest).not.toHaveBeenCalled();
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('says why a plugin request was refused, and adds nothing', async () => {
    upscaleHost();
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: [],
          preset: null,
          recipe: null,
          auto_start: false,
          refused: 'The output folder /etc that a plugin asked for is a system folder.',
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    expect(await screen.findByText(/output folder \/etc that a plugin asked for/)).toBeTruthy();
    expect(api.addMedia).not.toHaveBeenCalled();
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('starts the items the host names for a launch, whatever path the list keeps for them', async () => {
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    // The request says C:\\Photos\\a.png; the list keeps the canonical \\?\C:\\Photos\\a.png.
    api.addMedia.mockImplementation(async () => {
      current.media.push({ ...image('a', true), path: '\\\\?\\C:\\Photos\\a.png' });
      return ['a'];
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['C:\\Photos\\a.png'],
          preset: null,
          recipe: null,
          auto_start: true,
          launch_id: 'L1',
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1), { timeout: 2_000 });
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({ media_ids: ['a'], launch_ids: ['L1'] }),
    );
  });

  it('selects an already-listed file opened from outside while a job runs without showing an error modal', async () => {
    const current = readySnapshot([image('first', true), image('second')]);
    current.settings.task = 'upscale';
    current.runtime.active_job_id = 'job-1';
    current.jobs = [
      {
        id: 'job-1',
        media_id: 'first',
        media_name: 'first.png',
        media_kind: 'image',
        status: 'running',
        progress: 25,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async () => ['second']);
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockRejectedValue(
      new Error('Finish or cancel the current queue before changing settings.'),
    );
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/tmp/second.png'],
          preset: null,
          recipe: null,
          auto_start: false,
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    await waitFor(() => expect(api.takeLaunchIntents).toHaveBeenCalledTimes(2));
    expect(api.selectMedia).toHaveBeenCalledWith('second');
    expect(api.saveSettings).not.toHaveBeenCalled();
    expect(screen.queryByText('Could not open requested media')).toBeNull();
  });

  it('a launch whose files could not be added starts nothing, not what is selected', async () => {
    const current = readySnapshot([image('already-here', true)]);
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async () => []);
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/tmp/gone.png'], preset: null, recipe: null, auto_start: true, launch_id: 'L2' },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    expect(await screen.findByText(/did not contain compatible media/)).toBeTruthy();
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('explains when an unsigned request file has no eligible photos without probing disk', async () => {
    const current = readySnapshot();
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: [],
          preset: null,
          recipe: null,
          auto_start: false,
          untrusted_run_file: true,
          untrusted_request_id: null,
          from_request_file: true,
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    expect(
      await screen.findByText(
        /does not carry LocalSR’s plugin token, and lists no eligible local photos/,
      ),
    ).toBeTruthy();
    expect(api.addMedia).not.toHaveBeenCalled();
    expect(api.addRequestMedia).not.toHaveBeenCalled();
    expect(api.approveUntrustedLaunchRequest).not.toHaveBeenCalled();
  });

  it('adds unsigned request files only after the user explicitly clicks Add photo', async () => {
    const user = userEvent.setup();
    const current = readySnapshot();
    current.settings.task = 'upscale';
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.approveUntrustedLaunchRequest.mockImplementation(async () => {
      current.media.push(image('downloaded', true));
      return ['downloaded'];
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/private/downloaded.png'],
          preset: null,
          recipe: null,
          auto_start: false,
          untrusted_run_file: true,
          untrusted_request_id: 'untrusted-2',
          from_request_file: true,
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    expect(await screen.findByText(/does not carry LocalSR’s plugin token/)).toBeTruthy();
    expect(api.approveUntrustedLaunchRequest).not.toHaveBeenCalled();
    expect(api.addMedia).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Add photo' }));
    await waitFor(() =>
      expect(api.approveUntrustedLaunchRequest).toHaveBeenCalledWith('untrusted-2'),
    );
    expect(api.selectMedia).toHaveBeenCalledWith('downloaded');
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('lists every candidate path in the unsigned request consent modal without truncation', async () => {
    const current = readySnapshot();
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    const paths = Array.from({ length: 8 }, (_, index) => `/private/batch/photo-${index + 1}.png`);
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: paths,
          preset: null,
          recipe: null,
          auto_start: false,
          untrusted_run_file: true,
          untrusted_request_id: 'untrusted-8',
          from_request_file: true,
        },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    const dialog = await screen.findByRole('dialog');
    for (const candidate of paths) {
      expect(within(dialog).getByText(candidate)).toBeTruthy();
    }
    expect(dialog.textContent).not.toContain('and 3 more');
  });

  it('prevents a concurrent launch intent from replacing settings while auto-start waits for plan settlement', async () => {
    api.isTauri.mockReturnValue(true);
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.quality = 'best';
    const upscaleModel = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    current.settings.selected_model_id = upscaleModel;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.saveSettings.mockImplementation(async (next: UiSettings) => {
      current.settings = structuredClone(next);
    });
    api.addRequestMedia.mockImplementation(async (paths: string[]) => {
      const ids: string[] = [];
      for (const path of paths) {
        const id = path
          .split('/')
          .at(-1)!
          .replace(/\.png$/, '');
        if (!current.media.some((item) => item.id === id)) {
          current.media.push(image(id, current.media.length === 0));
        }
        ids.push(id);
      }
      return ids;
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });

    let releasePlan: (() => void) | null = null;
    const planPaused = new Promise<void>((resolve) => {
      releasePlan = resolve;
    });
    let pausedQuickPlan = false;
    planFetch.mock.mockImplementation(async (snap, nextSettings, opts) => {
      if (nextSettings.quality === 'quick' && !pausedQuickPlan) {
        pausedQuickPlan = true;
        await planPaused;
      }
      return planFetch.defaultImpl!(snap, nextSettings, opts);
    });

    let emitLaunch: (() => void) | null = null;
    api.listenForLaunchIntent.mockImplementation(async (cb: () => void) => {
      emitLaunch = cb;
      return () => undefined;
    });

    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/tmp/first.png'],
          preset: 'quick',
          recipe: null,
          auto_start: true,
          launch_id: 'launch-first',
          from_request_file: true,
        },
      ])
      .mockResolvedValueOnce([
        {
          files: ['/tmp/second.png'],
          preset: 'best',
          recipe: null,
          auto_start: true,
          launch_id: 'launch-second',
          from_request_file: true,
        },
      ])
      .mockResolvedValue([]);

    render(App);

    // Wait until the first launch's auto-start is in flight and waiting on plan settlement.
    await waitFor(() => expect(pausedQuickPlan).toBe(true));
    expect(emitLaunch).toBeTruthy();
    // Deliver a second launch intent while the first is awaiting plan settlement.
    emitLaunch!();
    await Promise.resolve();
    releasePlan!();

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs.mock.calls[0][0]).toEqual(
      expect.objectContaining({
        launch_ids: ['launch-first'],
        media_ids: ['first'],
        ui: expect.objectContaining({ quality: 'quick' }),
      }),
    );
  });

  it('drains a launch intent received during startingRequest even when the first request waits', async () => {
    api.isTauri.mockReturnValue(true);
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.quality = 'best';
    const upscaleModel = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    current.settings.selected_model_id = upscaleModel;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.saveSettings.mockImplementation(async (next: UiSettings) => {
      current.settings = structuredClone(next);
    });
    api.addRequestMedia.mockImplementation(async (paths: string[]) => {
      const ids: string[] = [];
      for (const path of paths) {
        const id = path
          .split('/')
          .at(-1)!
          .replace(/\.png$/, '');
        const item = image(id, current.media.length === 0);
        // Keep the first photo pending probe so `autoStartVerdict` returns 'wait' while
        // `startingRequest` is held across `await tick()`.
        if (id === 'waiting-first') {
          item.probe_status = 'pending';
        }
        current.media.push(item);
        ids.push(id);
      }
      return ids;
    });

    let emitLaunch: (() => void) | null = null;
    api.listenForLaunchIntent.mockImplementation(async (cb: () => void) => {
      emitLaunch = cb;
      return () => undefined;
    });

    let secondTaken = false;
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/tmp/waiting-first.png'],
          preset: 'quick',
          recipe: null,
          auto_start: true,
          launch_id: 'launch-wait',
          from_request_file: true,
        },
      ])
      .mockImplementationOnce(async () => {
        secondTaken = true;
        return [
          {
            files: ['/tmp/arrived-second.png'],
            preset: 'best',
            recipe: null,
            auto_start: false,
            launch_id: null,
            from_request_file: true,
          },
        ];
      })
      .mockResolvedValue([]);

    // Emit the second launch as soon as `saveSettings` runs for the first request's restore.
    let emitted = false;
    api.saveSettings.mockImplementation(async (next: UiSettings) => {
      current.settings = structuredClone(next);
      if (!emitted && next.quality === 'quick' && emitLaunch) {
        emitted = true;
        emitLaunch();
      }
    });

    render(App);

    await waitFor(() => expect(secondTaken).toBe(true));
    await waitFor(() =>
      expect(api.addRequestMedia).toHaveBeenCalledWith(['/tmp/arrived-second.png'], undefined),
    );
  });

  it('keeps separately forwarded mixed media but cancels automatic processing', async () => {
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async (paths: string[]) => {
      for (const path of paths) {
        const filename = path.split('/').at(-1)!;
        const id = filename.replace(/\.(png|mp4)$/, '');
        current.media.push(
          filename.endsWith('.mp4')
            ? video(id, current.media.length === 0)
            : image(id, current.media.length === 0),
        );
      }
      return paths.map((path) =>
        path
          .split('/')
          .at(-1)!
          .replace(/\.(png|mp4)$/, ''),
      );
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockImplementation(async (settings: UiSettings) => {
      current.settings = structuredClone(settings);
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/photo.png'], preset: null, recipe: null, auto_start: true },
        { files: ['/private/clip.mp4'], preset: null, recipe: null, auto_start: true },
      ])
      .mockResolvedValueOnce([]);

    render(App);

    expect(await screen.findByRole('heading', { name: 'Mixed media needs two runs' })).toBeTruthy();
    expect(screen.getByText(/They remain in the media list/i)).toBeTruthy();
    expect(api.startJobs).not.toHaveBeenCalled();
    expect(screen.getByText('photo.png')).toBeTruthy();
    expect(screen.getAllByText('clip.mp4').length).toBeGreaterThan(0);
  });

  it('never compares newly selected media with an unrelated previous result', async () => {
    const snapshot = readySnapshot([image('replacement', true)]);
    snapshot.runtime.last_output_path = '/private/old-output.png';
    snapshot.runtime.result_preview_data_url = 'data:image/jpeg;base64,old-result';

    await mountWith(snapshot);

    expect(screen.queryByText('Enhanced')).toBeNull();
    expect(screen.queryByLabelText('Before and after comparison')).toBeNull();
  });

  it("opens and reveals the selected item's result, not the last one written", async () => {
    const snapshot = readySnapshot([image('first', true), image('second')]);
    snapshot.runtime.last_output_path = '/private/second-output.png';
    const completed = (id: string, created_at: number) => ({
      id: `job-${id}`,
      media_id: id,
      media_name: `${id}.png`,
      media_kind: 'image' as const,
      status: 'completed' as const,
      progress: 100,
      output_path: `/private/${id}-output.png`,
      error: '',
      created_at,
    });
    snapshot.jobs = [completed('second', 2), completed('first', 1)];

    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Open' }));
    expect(api.openResult).toHaveBeenLastCalledWith('/private/first-output.png');
    await user.click(screen.getByRole('button', { name: 'Reveal' }));
    expect(api.revealResult).toHaveBeenLastCalledWith('/private/first-output.png');
  });

  it('hides Open and Reveal while the selected item has no result', async () => {
    const snapshot = readySnapshot([image('fresh', true), image('done')]);
    snapshot.runtime.last_output_path = '/private/done-output.png';
    snapshot.jobs = [
      {
        id: 'job-done',
        media_id: 'done',
        media_name: 'done.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/private/done-output.png',
        error: '',
        created_at: 1,
      },
    ];

    await mountWith(snapshot);

    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull();
  });

  it('shows the comparison only when the completed result belongs to the selected media', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const snapshot = readySnapshot([image('first', true)]);
    snapshot.runtime.last_output_path = '/private/first-output.png';
    snapshot.runtime.result_preview_data_url = 'data:image/jpeg;base64,first-result';
    snapshot.jobs = [
      {
        id: 'job-first',
        media_id: 'first',
        media_name: 'first.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/private/first-output.png',
        error: '',
        created_at: 1,
      },
    ];

    await mountWith(snapshot);

    expect(screen.getByText('Enhanced')).toBeTruthy();
    const divider = screen.getByRole('slider', { name: 'Before and after comparison' });
    await fireEvent.load(screen.getByAltText('Preview of first.png'));
    await waitFor(() =>
      expect(
        Number.parseFloat(document.querySelector<HTMLElement>('.image-stage')?.style.width ?? '0'),
      ).toBeGreaterThan(700),
    );

    await fireEvent.pointerDown(divider, {
      button: 0,
      pointerId: 1,
      clientX: 400,
      clientY: 300,
    });
    await fireEvent.pointerMove(divider, { pointerId: 1, clientX: 600, clientY: 300 });
    await fireEvent.pointerUp(divider, { pointerId: 1, clientX: 600, clientY: 300 });
    await waitFor(() => expect(Number(divider.getAttribute('aria-valuenow'))).toBe(78));

    await fireEvent.keyDown(divider, { key: 'ArrowLeft' });
    expect(Number(divider.getAttribute('aria-valuenow'))).toBe(77);
  });

  it('shows the photo of a batch that started last and keeps it while an earlier one saves', async () => {
    class DecodedImage {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      private value = '';

      set src(value: string) {
        this.value = value;
        queueMicrotask(() => this.onload?.());
      }

      get src(): string {
        return this.value;
      }
    }
    vi.stubGlobal('Image', DecodedImage);
    const source = image('large-batch', true);
    source.width = 3024;
    source.height = 1964;
    const snapshot = readySnapshot([source]);
    snapshot.runtime.active_job_id = 'a';
    snapshot.runtime.active_batch_job_ids = ['a', 'b'];
    await mountWith(snapshot);
    const listener = api.listenForWorker.mock.calls[0]?.[0] as (message: WorkerEnvelope) => void;
    const tile = (jobId: string, jpeg: string): WorkerEnvelope => ({
      type: 'tile_update',
      data: {
        job_id: jobId,
        phase: 'completed',
        output_x: 0,
        output_y: 0,
        output_width: 256,
        output_height: 256,
        image_width: 12096,
        image_height: 7856,
        jpeg_base64: jpeg,
      },
    });
    listener({ type: 'job_started', data: { job_id: 'a' } });
    listener({ type: 'job_started', data: { job_id: 'b' } });
    listener(tile('b', 'tile-of-b'));
    const canvas = screen.getByLabelText('Progressive tiled preview') as HTMLCanvasElement;
    const drawImage = vi.mocked(canvas.getContext('2d')!.drawImage);
    await waitFor(() => expect(drawImage).toHaveBeenCalled());
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: '1:1' }));
    const zoom = screen.getByTitle(/Dynamic maximum/).textContent;
    const draws = drawImage.mock.calls.length;
    // A late tile and the save of the earlier photo leave the shown photo alone.
    listener(tile('a', 'late-tile-of-a'));
    listener({ type: 'job_completed', data: { job_id: 'a', output_path: '/output/a.png' } });
    await new Promise((resolve) => setTimeout(resolve, 120));
    expect(drawImage.mock.calls.length).toBe(draws);
    expect(screen.getByTitle(/Dynamic maximum/).textContent).toBe(zoom);
    expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy();
  });

  it('keeps the progress of the photo on screen when a photo saving off screen reports too', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.runtime.active_job_id = 'b';
    snapshot.runtime.active_batch_job_ids = ['a', 'b'];
    await mountWith(snapshot);
    const listener = api.listenForWorker.mock.calls[0]?.[0] as (message: WorkerEnvelope) => void;
    listener({
      type: 'progress',
      data: { job_id: 'b', completed_tiles: 4, total_tiles: 10, percentage: 40 },
    });
    // The earlier photo's last progress lands in the same display frame.
    listener({
      type: 'progress',
      data: { job_id: 'a', completed_tiles: 10, total_tiles: 10, percentage: 100 },
    });
    expect(await screen.findByText('4 of 10 tiles')).toBeTruthy();
  });

  describe('Outputs while a queue runs', () => {
    function runningQueue(ids: string[], batch: boolean) {
      const snapshot = readySnapshot(ids.map((id, index) => image(id, index === 0)));
      snapshot.runtime.active_job_id = ids[0];
      snapshot.runtime.active_batch_job_ids = batch ? ids : [];
      snapshot.jobs = ids.map((id, index) => ({
        id: `job-${id}`,
        media_id: id,
        media_name: `${id}.png`,
        media_kind: 'image' as const,
        status: index === 0 ? ('running' as const) : ('queued' as const),
        progress: 0,
        output_path: '',
        error: '',
        created_at: 10 - index,
      }));
      snapshot.runtime.active_job_id = `job-${ids[0]}`;
      snapshot.runtime.active_batch_job_ids = batch ? ids.map((id) => `job-${id}`) : [];
      return snapshot;
    }

    /** The host's state after `finished` ended: its row is completed and its history has the result. */
    function finish(snapshot: AppSnapshot, ids: string[], finished: string[]): void {
      const next = structuredClone(snapshot);
      for (const job of next.jobs) {
        if (finished.includes(job.media_id)) {
          job.status = 'completed';
          job.progress = 100;
          job.output_path = `/out/${job.id}.png`;
        }
      }
      api.refreshSnapshot.mockResolvedValue(next);
      api.listAllMediaResults.mockResolvedValue(
        ids
          .filter((id) => finished.includes(id))
          .map((id) => historyOf(id, [row(`job-${id}`, { model_label: 'SPAN x4' })])),
      );
    }

    it.each([
      ['single queue', false],
      ['batch lanes', true],
    ])('lists a finished photo of a running %s at once, without a click', async (_name, batch) => {
      const ids = ['a', 'b', 'c'];
      const snapshot = runningQueue(ids, batch);
      let stateChanged: () => void = () => {};
      api.listenForStateChange.mockImplementation(async (handler) => {
        stateChanged = handler;
        return () => undefined;
      });
      const user = await mountWith(snapshot);
      const listener = api.listenForWorker.mock.calls[0]?.[0] as (m: WorkerEnvelope) => void;
      // The photo saving off screen in a batch, or the one running in a queue, ends while others go on.
      const ended = batch ? 'b' : 'a';
      finish(snapshot, ids, [ended]);
      listener({
        type: 'job_completed',
        data: { job_id: `job-${ended}`, output_path: `/out/job-${ended}.png` },
      });
      stateChanged();
      await user.click(screen.getByRole('tab', { name: /^Outputs/ }));
      const row1 = await screen.findByRole('button', { name: `Show SPAN x4, ${ended}.png` });
      expect(row1.textContent).toContain('SPAN x4');
      expect(screen.getByRole('tab', { name: /^Outputs/ }).textContent).toContain('1');
      // A second one follows the same way.
      const other = batch ? 'a' : 'b';
      finish(snapshot, ids, [ended, other]);
      listener({
        type: 'job_completed',
        data: { job_id: `job-${other}`, output_path: `/out/job-${other}.png` },
      });
      await waitFor(() =>
        expect(screen.getByRole('tab', { name: /^Outputs/ }).textContent).toContain('2'),
      );
    });
    it('keeps listing finished photos while the host reports a change every few milliseconds', async () => {
      // A fast batch changes state faster than one refresh takes: the list must still move on.
      const ids = ['a', 'b', 'c', 'd'];
      const snapshot = runningQueue(ids, true);
      let stateChanged: () => void = () => {};
      api.listenForStateChange.mockImplementation(async (handler) => {
        stateChanged = handler;
        return () => undefined;
      });
      const user = await mountWith(snapshot);
      const listener = api.listenForWorker.mock.calls[0]?.[0] as (m: WorkerEnvelope) => void;
      await user.click(screen.getByRole('tab', { name: /^Outputs/ }));
      api.listAllMediaResults.mockImplementation(async () => {
        const answer = structuredClone(await historiesNow());
        await new Promise((resolve) => setTimeout(resolve, 60));
        return answer;
      });
      let moving = 0;
      const historiesNow = async () =>
        ['b']
          .filter(() => moving > 0)
          .map((id) => historyOf(id, [row(`job-${id}`, { model_label: 'SPAN x4' })]));
      const stream = setInterval(() => {
        // Every tick another photo starts or ends: the job rows keep changing.
        moving += 1;
        const next = structuredClone(snapshot);
        next.jobs.forEach((job, index) => {
          if (job.media_id === 'b') {
            job.status = 'completed';
            job.output_path = '/out/job-b.png';
          } else if (index === moving % next.jobs.length) job.status = 'running';
        });
        api.refreshSnapshot.mockResolvedValue(next);
        stateChanged();
      }, 25);
      try {
        listener({
          type: 'job_completed',
          data: { job_id: 'job-b', output_path: '/out/job-b.png' },
        });
        await waitFor(
          () => expect(screen.getByRole('tab', { name: /^Outputs/ }).textContent).toContain('1'),
          { timeout: 1500 },
        );
      } finally {
        clearInterval(stream);
      }
    });
  });

  it('composites progressive tiles without exposing comparison and keeps 1:1 controls responsive', async () => {
    class DecodedImage {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      private value = '';

      set src(value: string) {
        this.value = value;
        queueMicrotask(() => this.onload?.());
      }

      get src(): string {
        return this.value;
      }
    }
    vi.stubGlobal('Image', DecodedImage);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);

    const source = image('large', true);
    source.width = 3024;
    source.height = 1964;
    const snapshot = readySnapshot([source]);
    snapshot.settings.task = 'upscale';
    await mountWith(snapshot);

    const stage = document.querySelector<HTMLElement>('.image-stage');
    await waitFor(() => expect(Number.parseFloat(stage?.style.width ?? '0')).toBeCloseTo(744));
    expect(Number.parseFloat(stage?.style.height ?? '0')).toBeGreaterThan(480);
    // Pan rides inside the transform so it animates with zoom without jitter.
    expect(stage?.style.left).toBe('50%');
    expect(stage?.style.top).toBe('50%');
    expect(stage?.style.transform).toBe('translate(calc(-50% + 0px), calc(-50% + 0px)) scale(1)');

    const listener = api.listenForWorker.mock.calls[0]?.[0] as
      ((message: WorkerEnvelope) => void) | undefined;
    expect(listener).toBeTypeOf('function');
    // Mount-time content detection samples the preview thumbnail on an offscreen canvas first.
    vi.mocked(
      (screen.getByLabelText('Progressive tiled preview') as HTMLCanvasElement).getContext('2d')!
        .drawImage,
    ).mockClear();
    listener?.({ type: 'job_started', data: { job_id: 'job-progressive' } });
    listener?.({
      type: 'tile_update',
      data: {
        job_id: 'job-progressive',
        phase: 'started',
        output_x: 0,
        output_y: 0,
        output_width: 256,
        output_height: 256,
        image_width: 12096,
        image_height: 7856,
      },
    });
    listener?.({
      type: 'tile_update',
      data: {
        job_id: 'job-progressive',
        phase: 'completed',
        output_x: 0,
        output_y: 0,
        output_width: 256,
        output_height: 256,
        image_width: 12096,
        image_height: 7856,
        jpeg_base64: 'completed-tile',
      },
    });

    const canvas = screen.getByLabelText('Progressive tiled preview');
    await waitFor(() => expect(canvas.classList.contains('visible')).toBe(true));
    const context = (canvas as HTMLCanvasElement).getContext('2d')!;
    const drawImage = vi.mocked(context.drawImage);
    await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2));
    expect(drawImage).toHaveBeenLastCalledWith(expect.any(DecodedImage), 0, 0, 34, 34);
    expect(screen.queryByText('Enhanced')).toBeNull();
    expect(screen.queryByLabelText('Before and after comparison')).toBeNull();

    for (let completed = 1; completed <= 100; completed += 1) {
      listener?.({
        type: 'progress',
        data: {
          job_id: 'job-progressive',
          completed_tiles: completed,
          total_tiles: 100,
          percentage: completed,
        },
      });
    }
    expect(await screen.findByText('100 of 100 tiles')).toBeTruthy();

    await new Promise((resolve) => setTimeout(resolve, 80));
    for (let tileIndex = 1; tileIndex <= 100; tileIndex += 1) {
      listener?.({
        type: 'tile_update',
        data: {
          job_id: 'job-progressive',
          phase: 'completed',
          output_x: tileIndex * 256,
          output_y: 0,
          output_width: 256,
          output_height: 256,
          image_width: 12096,
          image_height: 7856,
          jpeg_base64: `completed-tile-${tileIndex}`,
        },
      });
    }
    await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(3));
    expect(drawImage.mock.calls.length).toBeLessThan(8);

    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: '1:1' }));
    expect(screen.getByTitle(/Dynamic maximum/).textContent).toMatch(/^40[67]%$/);
    expect(screen.getByLabelText('Media comparison canvas').classList.contains('panning')).toBe(
      false,
    );
    listener?.({
      type: 'job_completed',
      data: { job_id: 'job-progressive', output_path: '/output/complete.png' },
    });
    await waitFor(() => expect(screen.getByTitle(/Dynamic maximum/).textContent).toBe('100%'));
    expect(stage?.style.left).toBe('50%');
    expect(stage?.style.top).toBe('50%');
  });

  it('preserves the colourised stage preview across media switching before the upscaler tiles run', async () => {
    class DecodedImage {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      private value = '';

      set src(value: string) {
        this.value = value;
        queueMicrotask(() => this.onload?.());
      }

      get src(): string {
        return this.value;
      }
    }
    vi.stubGlobal('Image', DecodedImage);
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      fillStyle: '',
      fillRect: vi.fn(),
      clearRect: vi.fn(),
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D);

    const first = image('bw', true);
    first.name = 'bw.png';
    first.width = 1982;
    first.height = 1361;
    first.preview_data_url = 'data:image/jpeg;base64,bw-source';
    const second = image('other', false);
    second.name = 'other.png';
    const snapshot = readySnapshot([first, second]);
    snapshot.settings.task = 'upscale';
    snapshot.jobs = [
      {
        id: 'job-colour-upscale',
        media_id: 'bw',
        media_name: 'bw.png',
        media_kind: 'image',
        status: 'running',
        output_path: '',
        progress: 0,
        error: '',
        created_at: 1,
        model_id: 'span_photo_x4',
      },
    ];
    snapshot.runtime.active_job_id = 'job-colour-upscale';
    snapshot.runtime.job_steps = [
      {
        kind: 'restore',
        fix: 'colour',
        model_id: 'ddcolor_modelscope',
        state: 'running',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'upscale',
        fix: '',
        model_id: 'span_photo_x4',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
    ];
    api.selectMedia.mockImplementation(async (id: string) => {
      snapshot.media.forEach((item) => (item.selected = item.id === id));
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    const user = await mountWith(snapshot);

    const listener = api.listenForWorker.mock.calls[0]?.[0] as
      ((message: WorkerEnvelope) => void) | undefined;
    expect(listener).toBeTypeOf('function');
    listener?.({
      type: 'job_started',
      data: { job_id: 'job-colour-upscale', job_steps: snapshot.runtime.job_steps },
    });

    // User clicks another photo while stage 0 (colour) completes.
    await user.click(screen.getByRole('button', { name: /^other\.png/ }));
    await waitFor(() => expect(document.title).toContain('other.png'));
    snapshot.runtime.job_steps[0].state = 'done';
    snapshot.runtime.job_steps[0].preview_url = 'data:image/jpeg;base64,colourised-stage0';
    listener?.({
      type: 'stage_result',
      data: {
        job_id: 'job-colour-upscale',
        stage_index: 0,
        stage_count: 2,
        step: 'restore',
        fix: 'colour',
        skipped: false,
        note: '',
        preview_url: 'data:image/jpeg;base64,colourised-stage0',
        image_path: '',
      },
    });

    // User switches back to the running photo as stage 1 (upscale) begins.
    await user.click(screen.getByRole('button', { name: /^bw\.png/ }));
    await waitFor(() => expect(document.title).toContain('bw.png'));
    listener?.({
      type: 'tile_update',
      data: {
        job_id: 'job-colour-upscale',
        stage_index: 1,
        phase: 'started',
        active_tile_size: 256,
        output_x: 0,
        output_y: 0,
        output_width: 1024,
        output_height: 1024,
        image_width: 7928,
        image_height: 5444,
      },
    });

    const canvas = screen.getByLabelText('Progressive tiled preview') as HTMLCanvasElement;
    await waitFor(() => expect(canvas.classList.contains('visible')).toBe(true));
    const context = canvas.getContext('2d')!;
    const drawImage = vi.mocked(context.drawImage);
    const fillRect = vi.mocked(context.fillRect);
    await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(1));
    const drawnImage = drawImage.mock.calls[0][0] as { src: string };
    expect(drawnImage.src).toBe('data:image/jpeg;base64,colourised-stage0');
    // The upscaler's tile grid is painted over the colourised picture.
    expect(fillRect.mock.calls.length).toBeGreaterThan(1);
  });

  it('shows the resolved plan and downloads a missing stage before starting', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'best';
    snapshot.settings.selected_model_id = 'realplksr_nomoswebphoto_x4';
    snapshot.settings.fixes = ['jpeg'];
    snapshot.settings.fix_stages = [{ fix: 'jpeg' as const, model_id: 'fbcnn_color' }];
    snapshot.catalog.models.find((model) => model.model_id === 'fbcnn_color')!.installed = false;
    const user = await mountWith(snapshot);

    await openAdvancedSettings(user);
    const stages = within(screen.getByRole('list', { name: 'Stages' })).getAllByRole('listitem');
    expect(stages[0].textContent).toContain('JPEG');
    expect(stages[0].textContent).toContain('FBCNN Color');
    expect(stages[1].textContent).toContain('Upscale 4×');
    expect(stages[1].textContent).toContain('RealPLKSR ×4 NomosWebPhoto');
    // A ready model needs no label; only the missing stage says anything.
    expect(stages[1].textContent).not.toMatch(/MB|Ready/);
    expect(screen.getByRole('button', { name: /^Best$/, pressed: true })).toBeTruthy();

    const start = screen.getByRole('button', { name: /^Download \d+(\.\d+)? MB, then upscale$/ });
    expect(start.matches(':disabled')).toBe(false);
    await user.click(start);
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith('fbcnn_color', false));
    expect(api.downloadModel).toHaveBeenCalledTimes(1);
  });

  it('turns Start into a cancel button while it downloads, and does not start afterwards', async () => {
    const snapshot = readySnapshot([image('frame', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'best';
    snapshot.settings.selected_model_id = 'realplksr_nomoswebphoto_x4';
    snapshot.catalog.models.find(
      (model) => model.model_id === 'realplksr_nomoswebphoto_x4',
    )!.installed = false;
    let failDownload!: (error: Error) => void;
    api.downloadModel.mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          failDownload = reject;
        }),
    );
    api.cancelDownload.mockImplementationOnce(async () => {
      failDownload(new Error('download cancelled'));
    });
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: /^Download [\d.]+ MB, then upscale$/ }));
    await user.click(await screen.findByRole('button', { name: 'Cancel download' }));
    await waitFor(() =>
      expect(api.cancelDownload).toHaveBeenCalledWith('realplksr_nomoswebphoto_x4'),
    );
    await screen.findByRole('button', { name: /^Download [\d.]+ MB, then upscale$/ });
    expect(api.startJobs).not.toHaveBeenCalled();
    expect(screen.queryByText('Download failed')).toBeNull();
  });

  it('resolves Quick and Best for illustrations and keeps the choice in the recipe', async () => {
    const snapshot = readySnapshot([image('frame', true)]);
    const user = await mountWith(snapshot);
    await user.selectOptions(green2Content(), 'illustration');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          content: 'illustration',
          selected_model_id: 'realesrgan_x4plus_anime_6b',
        }),
      ),
    );
    expect(screen.queryByText('Quick · Illustration · 4×')).toBeNull();
    // An illustration model is picked outright, with no note about a stand-in.
    expect(screen.queryByText(/fully verified illustration/)).toBeNull();
    expect(screen.queryByRole('button', { name: /\(Labs\) for this job/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(api.saveRecipe).toHaveBeenCalledWith(
        expect.objectContaining({
          quality: 'best',
          content: 'illustration',
          model_id: 'esrgan_hfa2k_x4',
        }),
      ),
    );
  });

  it('maps the JPEG chip to a restoration stage and clears it again', async () => {
    const snapshot = readySnapshot([image('scan', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'JPEG artifacts' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fixes: ['jpeg'],
          fix_stages: [{ fix: 'jpeg' as const, model_id: 'fbcnn_color' }],
        }),
      ),
    );
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getAllByRole('listitem'),
    ).toHaveLength(2);
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fixes: ['blur', 'jpeg'],
          fix_stages: [
            { fix: 'blur' as const, model_id: 'nafnet_reds_deblur' },
            { fix: 'jpeg', model_id: 'fbcnn_color' },
          ],
        }),
      ),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fixes: ['jpeg'],
          fix_stages: [{ fix: 'jpeg', model_id: 'fbcnn_color' }],
        }),
      ),
    );
  });

  it('keeps the model Use wrote when another fix is ticked', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.suggestions = true;
    snapshot.settings.quality = 'best';
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }];
    snapshot.settings.fixes = ['noise'];
    snapshot.runtime.autopilot = {
      plan_id: 'p',
      media_id: 'photo',
      quality: 'best',
      data_version: 'v',
      measured: true,
      check: 'checked',
      findings: [],
      regions: [],
      state: 'matches',
      reason: { code: 'found', args: {} },
      notes: [],
      added_cost: 0,
      download_bytes: 0,
      applied: {
        media_id: 'photo',
        plan_id: 'p0',
        fields: { fix: 'noise', tick: true, model_id: 'scunet_color_real_psnr', strength: 1 },
      },
    };
    const user = await mountWith(snapshot);
    keepSavedSettings(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'JPEG artifacts' }));
    // Best's own noise model is NAFNet; the suggestion's model stays while the row stays.
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [
            { fix: 'jpeg', model_id: 'fbcnn_color' },
            { fix: 'noise', model_id: 'scunet_color_real_psnr' },
          ],
        }),
      ),
    );
  });

  it('chooses a fix model again for a photo whose suggestion was for another one', async () => {
    const snapshot = readySnapshot([image('photo', true), image('other')]);
    snapshot.settings.suggestions = true;
    snapshot.settings.quality = 'best';
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }];
    snapshot.settings.fixes = ['noise'];
    snapshot.runtime.autopilot = {
      plan_id: 'p',
      media_id: 'photo',
      quality: 'best',
      data_version: 'v',
      measured: true,
      check: 'not_checked',
      findings: [],
      regions: [],
      state: 'none',
      reason: { code: 'not_checked', args: {} },
      notes: [],
      added_cost: 0,
      download_bytes: 0,
      applied: {
        media_id: 'other',
        plan_id: 'p0',
        fields: { fix: 'noise', tick: true, model_id: 'scunet_color_real_psnr', strength: 1 },
      },
    };
    const user = await mountWith(snapshot);
    keepSavedSettings(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'JPEG artifacts' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [
            { fix: 'jpeg', model_id: 'fbcnn_color' },
            { fix: 'noise', model_id: 'nafnet_sidd_width64' },
          ],
        }),
      ),
    );
  });

  it('chooses the fix model without touching the upscaler and remembers it', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fixes: ['noise'],
          fix_stages: [{ fix: 'noise' as const, model_id: 'nafnet_sidd_width64' }],
        }),
      ),
    );
    await openAdvancedSettings(user);
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText('Noise')).toBeTruthy();
    await openFixOptions(user, 'Noise');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK_NOW }));
    const library = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(library).getByText('Choosing for Upscale · Noise')).toBeTruthy();
    // Only models that fix noise; the JPEG model is not offered for this job.
    expect(within(library).queryByRole('button', { name: /FBCNN/ })).toBeNull();
    await user.click(within(library).getByRole('button', { name: /SCUNet/ }));
    expect(within(library).queryByRole('button', { name: 'Use for this job' })).toBeNull();
    await user.click(within(library).getByRole('button', { name: 'Use for Noise · Best' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
    // The row's options stay open under the library, which gives the focus back to the link that
    // opened it; the row's value names the new model.
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(screen.getByRole('group', { name: 'Noise options' })).getByRole('button', {
          name: LIBRARY_LINK_NOW,
        }),
      ),
    );
    expect(within(cleanUpGroup()).getByRole('button', { name: /^SCUNet Color/ })).toBeTruthy();
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          quality: 'best',
          selected_model_id: 'realplksr_nomoswebphoto_x4',
          halo: 16,
          fix_stages: [{ fix: 'noise' as const, model_id: 'scunet_color_real_psnr' }],
          preset_pins: { 'fix/noise/best': 'scunet_color_real_psnr' },
        }),
      ),
    );
    expect(screen.queryByRole('button', { name: 'Back to Best' })).toBeNull();
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText(/Your pick/),
    ).toBeTruthy();
    await user.keyboard('{Escape}');

    // The choice survives the fix going off and on, Quick and back, and the content switch.
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [{ fix: 'noise' as const, model_id: 'scunet_color_real_psnr' }],
        }),
      ),
    );
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [{ fix: 'noise' as const, model_id: 'denoise_realplksr_1x' }],
        }),
      ),
    );
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await chooseContent(user, 'illustration');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          content: 'illustration',
          fix_stages: [{ fix: 'noise' as const, model_id: 'scunet_color_real_psnr' }],
        }),
      ),
    );

    await openFixOptions(user, 'Noise');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK_NOW }));
    const again = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(again).getByRole('button', { name: 'Back to the default' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [{ fix: 'noise' as const, model_id: 'nafnet_sidd_width64' }],
          preset_pins: {},
        }),
      ),
    );
  });

  it('keeps a fix chosen in the library for an upscaler chosen for this job through a chip round trip', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    const library = await openGreen2FixLibrary(user, 'Noise');
    await user.click(within(library).getByRole('button', { name: /SCUNet/ }));
    // Quick stays pressed, so the library's button names Quick and saves the pin.
    await user.click(within(library).getByRole('button', { name: 'Use for Noise · Quick' }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          quality: 'quick',
          selected_model_id: 'hat_l_x4_imagenet',
          fix_stages: [{ fix: 'noise' as const, model_id: 'scunet_color_real_psnr' }],
          preset_pins: { 'fix/noise/quick': 'scunet_color_real_psnr' },
        }),
      ),
    );
  });

  it('lets Same size choose its model per problem and retains the last fix as primary', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    const library = await openRestoreLibrary(user);
    expect(within(library).getByText('Choosing for Same size · Noise')).toBeTruthy();
    expect(within(library).queryByRole('button', { name: /FBCNN/ })).toBeNull();
    await user.click(within(library).getByRole('button', { name: /SCUNet/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for Noise · Best' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          selected_model_id: 'scunet_color_real_psnr',
          output_scale: 1,
          halo: 16,
          preset_pins: { 'fix/noise/best': 'scunet_color_real_psnr' },
        }),
      ),
    );
    // Blur enters before noise; the chosen denoiser remains primary.
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fixes: ['blur', 'noise'],
          selected_model_id: 'scunet_color_real_psnr',
          fix_stages: [
            { fix: 'blur', model_id: 'nafnet_reds_deblur' },
            { fix: 'noise', model_id: 'scunet_color_real_psnr' },
          ],
        }),
      ),
    );
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText(
        'Can add artifacts to sharp pictures and line art. Skipped if the result is unstable.',
      ),
    ).toBeTruthy();
  });

  it('Back to the default at Same size also replaces a model picked by hand', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'denoise',
      output_scale: 1,
      quality: 'custom',
      selected_model_id: '__custom__',
      custom_model_path: '/models/mine.safetensors',
      custom_models: [{ path: '/models/mine.safetensors', name: 'mine' }],
    });
    const user = await mountWith(snapshot);
    let library = await openRestoreLibrary(user);
    await user.click(within(library).getByRole('button', { name: /SCUNet/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          selected_model_id: 'scunet_color_real_psnr',
          fixes: ['noise'],
          fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
          quality: 'custom',
        }),
      ),
    );
    library = await openRestoreLibrary(user);
    await user.click(within(library).getByRole('button', { name: 'Use for Noise' }));
    library = await openRestoreLibrary(user);
    await user.click(within(library).getByRole('button', { name: 'Back to the default' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          selected_model_id: 'nafnet_sidd_width64',
          quality: 'best',
          preset_pins: {},
        }),
      ),
    );
  });

  it('warns before the blur fix that it can fail on sharp pictures', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    // The Fix head is Clean up now; its tip keeps its place over the rows.
    expect(screen.getByRole('button', { name: 'About Clean up' })).toBeTruthy();
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText(
        'Can add artifacts to sharp pictures and line art. Skipped if the result is unstable.',
      ),
    ).toBeTruthy();
  });

  it('names the fix of a recipe saved before fix chips existed', async () => {
    const snapshot = readySnapshot([image('first', true)]);
    snapshot.recipes = [
      {
        id: 'old',
        name: 'Old scans',
        task: 'upscale',
        model_id: 'span_photo_x4',
        output_scale: 4,
        tile_size: 256,
        halo: 8,
        precision: 'fp32',
        safe_memory: true,
        // The host fills a missing list with [], so an old recipe arrives like this.
        fixes: [],
        stages: [
          { kind: 'deblock', model_id: 'fbcnn_color' },
          { kind: 'upscale', model_id: 'span_photo_x4' },
        ],
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: /^Old scans/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fixes: ['jpeg'],
          fix_stages: [{ fix: 'jpeg' as const, model_id: 'fbcnn_color' }],
        }),
      ),
    );
    expect(
      (screen.getByRole('checkbox', { name: 'JPEG artifacts' }) as HTMLInputElement).checked,
    ).toBe(true);
  });

  it('switches between HAT upscalers without offering Faces', async () => {
    const snapshot = readySnapshot([image('portrait', true)]);
    snapshot.engine!.features.push('face_aware');
    const user = await mountWith(snapshot);
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    expect(screen.queryByRole('button', { name: 'Faces' })).toBeNull();
    await useGreen2Upscaler(user, /^HAT-S ×4/);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ selected_model_id: 'hat_s_x4' }),
      ),
    );
    expect(screen.queryByRole('button', { name: 'Faces' })).toBeNull();
  });

  it('names in the library which models run on the Neural Engine or an NPU', async () => {
    const mac = readySnapshot([image('photo', true)]);
    mac.capabilities.devices[0].neural_engine = true;
    const user = await mountWith(mac);
    await chooseMenuItem('view.models');
    let library = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('button', { name: /^Upscale photos/ }));
    expect(
      within(library).getByRole('button', { name: /SPAN ×4.*Runs well here · Neural Engine/ }),
    ).toBeTruthy();
    const hatRow = within(library).getByRole('button', { name: /HAT-L ×4 ImageNet/ });
    expect(hatRow.textContent).not.toMatch(/Neural Engine/);
    expect(hatRow.textContent).toMatch(/Runs well here · Apple GPU \(Metal\)/);
    await user.click(within(library).getByRole('button', { name: /SPAN ×4/ }));
    expect(within(library).getByText('Runs on')).toBeTruthy();
    expect(library.querySelector('.detail .fit')?.textContent).toMatch(
      /Runs well here · Neural Engine/,
    );
    // The file keeps its end when the details column is narrow; the author is shown in full.
    const file = mac.catalog.models.find((model) => model.model_id === 'span_photo_x4')!;
    expect(library.querySelector(`.kv .file-name[title="${file.filename}"]`)).toBeTruthy();
    expect(library.querySelector('.kv dd.source-value')?.textContent).toContain(file.author);
    cleanup();

    const pc = readySnapshot([image('photo', true)]);
    pc.capabilities.devices = [
      {
        id: 'openvino:80d1',
        type: 'npu',
        name: 'Intel(R) AI Boost (NPU)',
        total_memory: 16 * 1024 ** 3,
        free_memory: 8 * 1024 ** 3,
        supports_fp16: false,
        is_integrated: true,
        recommended_tile_sizes: [128, 256],
      },
      ...pc.capabilities.devices.filter((device) => device.id === 'cpu'),
    ];
    pc.settings.device_id = 'openvino:80d1';
    const user2 = await mountWith(pc);
    await chooseMenuItem('view.models');
    library = screen.getByRole('dialog', { name: 'Model library' });
    await user2.click(within(library).getByRole('button', { name: /^Upscale photos/ }));
    expect(
      within(library).getByRole('button', { name: /SPAN ×4.*Runs well here · NPU/ }),
    ).toBeTruthy();
  });

  it('explains the NPU in Settings and names a missing compiler in the status line', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.capabilities.devices = [
      {
        id: 'openvino:80d1',
        type: 'npu',
        name: 'Intel(R) AI Boost (NPU)',
        total_memory: 16 * 1024 ** 3,
        free_memory: 8 * 1024 ** 3,
        supports_fp16: false,
        is_integrated: true,
        recommended_tile_sizes: [128, 256],
      },
      ...snapshot.capabilities.devices.filter((device) => device.id === 'cpu'),
    ];
    snapshot.settings.device_id = 'openvino:80d1';
    snapshot.settings.selected_model_id = 'span_photo_x4';
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    expect((screen.getByLabelText('Precision') as HTMLSelectElement).value).toBe('fp16');
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    expect(within(settingsDialog).getByText(/compiles a model once for the NPU/)).toBeTruthy();
    cleanup();

    const missing = readySnapshot([image('photo', true)]);
    missing.capabilities.devices = missing.capabilities.devices.filter((d) => d.id === 'cpu');
    missing.capabilities.npu_hint = { name: 'Intel(R) AI Boost', missing: 'compiler' };
    missing.settings.device_id = 'cpu';
    const user2 = await mountWith(missing);
    // Like a GPU this edition cannot use, the missing compiler is named in the idle status line;
    // it is a system package, so there is no link to LocalSR's downloads.
    const status = document.querySelector('.status-copy') as HTMLElement;
    expect(
      within(status).getByText(
        /Runs on the CPU\. The NPU \(Intel AI Boost\) can run models once the (intel-driver-compiler-npu package|current Intel NPU driver)/,
      ),
    ).toBeTruthy();
    expect(within(status).queryByRole('button', { name: 'Download page' })).toBeNull();
    const sheet = await openAdvancedSettings(user2);
    expect(sheet.textContent).not.toMatch(
      /NPU compiler|intel-driver-compiler-npu|current Intel NPU driver/,
    );
  });

  it('picks a model for this job from the library and keeps Quick pressed until Best is pressed', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    const library = await openGreen2UpscalerLibrary(user);
    expect(within(library).getByRole('button', { name: /For this job/ })).toBeTruthy();
    await user.click(within(library).getByRole('button', { name: /HAT-L ×4 ImageNet/ }));
    expect(within(library).getByText('Apache-2.0 ↗')).toBeTruthy();
    expect(
      within(library).getByRole('button', { name: /XPixel Group · model source/ }),
    ).toBeTruthy();
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
    expect(screen.queryByTitle('Chosen by you. Pick Quick or Best to go back.')).toBeNull();
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ selected_model_id: 'hat_l_x4_imagenet', quality: 'quick' }),
      ),
    );
    expect(screen.getByRole('button', { name: /^Quick/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          selected_model_id: 'realplksr_nomoswebphoto_x4',
          quality: 'best',
        }),
      ),
    );
  });

  it('shows compatible models left and opens the library filtered to the current job', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    const library = await openGreen2UpscalerLibrary(user);
    expect(within(library).getByText('Choosing for Upscale · Quick · Photo')).toBeTruthy();
    expect(within(library).getByRole('button', { name: /For this job/ })).toBeTruthy();
    expect(within(library).getByRole('button', { name: /HAT-L ×4 ImageNet/ })).toBeTruthy();
    expect(within(library).queryByRole('button', { name: /HAT-L ×4 Face/ })).toBeNull();
  });

  it('uses the tile overlap a library model needs', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await useGreen2Upscaler(user, /DAT2 ×4 BHI Real/);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ selected_model_id: 'bhi_dat2_real_x4', halo: 32 }),
      ),
    );
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ selected_model_id: 'realplksr_nomoswebphoto_x4', halo: 16 }),
      ),
    );
  });

  it('pins a library model to Best and removes an installed model', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    api.removeModel.mockResolvedValue(undefined);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    const library = await openGreen2UpscalerLibrary(user);
    await user.click(within(library).getByRole('button', { name: /HAT-L ×4 ImageNet/ }));
    await user.click(within(library).getByRole('button', { name: 'Make my Best · Photo' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          quality: 'best',
          selected_model_id: 'hat_l_x4_imagenet',
          preset_pins: { 'upscale/photo/best': 'hat_l_x4_imagenet' },
        }),
      ),
    );
    const reopened = await openGreen2UpscalerLibrary(user);
    await user.click(within(reopened).getByRole('button', { name: /^Installed/ }));
    await user.click(within(reopened).getByRole('button', { name: 'Remove SPAN ×4 NomosUni' }));
    await user.click(within(reopened).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(api.removeModel).toHaveBeenCalledWith('span_photo_x4'));
  });

  it('explains the one-time download on first run and fetches it from Start', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.catalog.models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    // One place offers the download: the Start button, with the download size noted under the model.
    expect(within(green2Upscale()).getByText(/^\d+(\.\d+)? MB download$/)).toBeTruthy();
    expect(screen.getAllByRole('button', { name: /^(Download|Get) /i })).toHaveLength(1);
    await user.click(
      screen.getByRole('button', { name: /^Download \d+(\.\d+)? MB, then upscale$/ }),
    );
    await waitFor(() =>
      expect(api.downloadModel).toHaveBeenCalledWith('localsr_quick_x4_v1', false),
    );
  });

  it('offers the illustration model as a download on Start when it is not installed', async () => {
    const snapshot = readySnapshot([image('frame', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.content = 'illustration';
    snapshot.catalog.models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    await user.click(
      screen.getByRole('button', { name: /^Download \d+(\.\d+)? MB, then upscale$/ }),
    );
    await waitFor(() =>
      expect(api.downloadModel).toHaveBeenCalledWith('realesrgan_x4plus_anime_6b', false),
    );
  });

  it('keeps Best selected when the content type changes', async () => {
    const snapshot = readySnapshot([image('frame', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          quality: 'best',
          selected_model_id: 'realplksr_nomoswebphoto_x4',
        }),
      ),
    );
    await user.selectOptions(green2Content(), 'illustration');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          quality: 'best',
          content: 'illustration',
          selected_model_id: 'esrgan_hfa2k_x4',
        }),
      ),
    );
  });
});

it('offers the FFmpeg notice for an undecodable phone video and re-inspects it once FFmpeg is found', async () => {
  const media = video('phone', true);
  media.probe_status = 'pending';
  const snapshot = readySnapshot([media]);
  const user = await mountWith(snapshot);
  api.detectExternalFFmpeg.mockResolvedValue(['/opt/homebrew/bin/ffmpeg']);

  const failed = structuredClone(snapshot);
  failed.media[0].probe_status = 'failed';
  failed.media[0].error = 'This video uses a patent-licensed format that LocalSR does not include.';
  api.refreshSnapshot.mockResolvedValue(failed);
  const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
  callback({
    type: 'media_probe_failed',
    data: {
      media_path: media.path,
      error_message: failed.media[0].error,
      reason: 'external_ffmpeg_required',
    },
  });

  const dialog = await screen.findByRole('dialog', { name: 'This video needs FFmpeg' });
  expect(within(dialog).getByText(/Phone and camera videos need FFmpeg/)).toBeTruthy();
  expect(within(dialog).getByText(/Photos work without it/)).toBeTruthy();
  expect(within(dialog).getByText('phone.mp4')).toBeTruthy();
  await user.click(within(dialog).getByRole('button', { name: 'Install in Terminal…' }));
  expect(api.openTerminalWithInstallCommand).toHaveBeenCalledWith(
    expect.stringContaining('ffmpeg'),
  );

  await user.click(within(dialog).getByRole('button', { name: 'I installed it, find FFmpeg' }));
  await waitFor(() =>
    expect(api.saveSettings).toHaveBeenCalledWith(
      expect.objectContaining({ external_ffmpeg_path: '/opt/homebrew/bin/ffmpeg' }),
    ),
  );
  await waitFor(() => expect(api.probePath).toHaveBeenCalledWith(media.path));
  expect(screen.queryByRole('dialog', { name: 'This video needs FFmpeg' })).toBeNull();
});

it('keeps ordinary probe failures out of the FFmpeg notice', async () => {
  const media = video('broken', true);
  await mountWith(readySnapshot([media]));
  const callback = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
  callback({
    type: 'media_probe_failed',
    data: { media_path: media.path, error_message: 'This video contains no decodable frames.' },
  });
  await waitFor(() => expect(api.refreshSnapshot).toHaveBeenCalled());
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('asks for FFmpeg before starting an H.264 export instead of failing later', async () => {
  const snapshot = readySnapshot([video('clip', true)]);
  snapshot.settings.video_codec = 'h264';
  snapshot.settings.external_ffmpeg_path = '';
  const user = await mountWith(snapshot);
  await user.click(screen.getByRole('button', { name: 'Start selected video' }));
  expect(
    await screen.findByRole('dialog', { name: 'H.264 and HEVC export needs FFmpeg' }),
  ).toBeTruthy();
  expect(api.startJobs).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: 'Not now' }));
  expect(screen.queryByRole('dialog')).toBeNull();
});

describe('Several fixes in one pass', () => {
  const blur = { fix: 'blur' as const, model_id: 'nafnet_reds_deblur' };
  const jpeg = { fix: 'jpeg' as const, model_id: 'fbcnn_color' };
  const rows = () => within(screen.getByRole('list', { name: 'Stages' })).getAllByRole('listitem');
  const labels = () => rows().map((row) => row.querySelector('.stage')?.textContent);
  const lastSaved = (): UiSettings => api.saveSettings.mock.calls.at(-1)![0] as UiSettings;

  it('toggles each fix on its own, adds it at its place, moves it and changes its model', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    // One fix has nowhere to move.
    expect(screen.queryByRole('button', { name: /^Move the/ })).toBeNull();
    await user.click(screen.getByRole('checkbox', { name: 'JPEG artifacts' }));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    expect((screen.getByRole('checkbox', { name: 'Noise' }) as HTMLInputElement).checked).toBe(
      true,
    );
    await openAdvancedSettings(user);
    expect(labels()).toEqual(['Blur', 'JPEG', 'Noise', 'Upscale 4×']);
    const move = (name: string) => screen.getByRole('button', { name });
    // Each fix offers only the moves it can make.
    expect(screen.queryByRole('button', { name: 'Move the blur fix earlier' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Move the noise fix later' })).toBeNull();
    expect(move('Move the JPEG fix earlier')).toBeTruthy();
    expect(move('Move the JPEG fix later')).toBeTruthy();
    const jpegRow = rows()[1];
    const end = jpegRow.querySelector('.plan-end')!;
    expect([...end.querySelectorAll('button')].map((button) => button.textContent)).toEqual([
      '↑',
      '↓',
    ]);
    // A fix that can move one way shows one arrow, with no empty slot beside it.
    expect(
      [...rows()[2].querySelectorAll('.plan-end button')].map((button) => button.textContent),
    ).toEqual(['↑']);
    expect(document.querySelector('.move-gap')).toBeNull();
    expect(move('Move the JPEG fix earlier').getAttribute('title')).toBe('Move earlier');
    expect(move('Move the JPEG fix later').getAttribute('title')).toBe('Move later');
    expect(jpegRow.querySelector('.name')?.getAttribute('title')).toBe('FBCNN Color');
    expect(rows()[0].querySelector('.plan-note')?.textContent).toMatch(/^Can add artifacts/);
    expect(screen.queryByText('Move earlier')).toBeNull();

    await user.click(move('Move the noise fix earlier'));
    expect(labels()).toEqual(['Blur', 'Noise', 'JPEG', 'Upscale 4×']);
    // The keyboard stays on the fix that moved.
    expect(document.activeElement).toBe(move('Move the noise fix earlier'));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'realplksr_nomoswebphoto_x4',
        fixes: ['blur', 'noise', 'jpeg'],
        fix_stages: [blur, { fix: 'noise', model_id: 'nafnet_sidd_width64' }, jpeg],
      }),
    );

    await openFixOptions(user, 'Noise');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK_NOW }));
    let library = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(library).getByText('Choosing for Upscale · Noise')).toBeTruthy();
    // The library opens on the model this fix uses now.
    expect(within(library).getByRole('heading', { name: 'NAFNet SIDD Width64' })).toBeTruthy();
    await user.click(within(library).getByRole('button', { name: /SCUNet/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for Noise · Best' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'realplksr_nomoswebphoto_x4',
        fix_stages: [blur, { fix: 'noise', model_id: 'scunet_color_real_psnr' }, jpeg],
        preset_pins: { 'fix/noise/best': 'scunet_color_real_psnr' },
      }),
    );
    await openAdvancedSettings(user);
    expect(within(rows()[1]).getByText(/Your pick/)).toBeTruthy();
    expect(within(rows()[2]).queryByText(/Your pick/)).toBeNull();
    await openFixOptions(user, 'JPEG artifacts');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK_NOW }));
    library = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(library).getByText('Choosing for Upscale · JPEG artifacts')).toBeTruthy();
    expect(within(library).getByRole('heading', { name: 'FBCNN Color' })).toBeTruthy();
    expect(within(library).queryByRole('button', { name: /SCUNet/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Close model library' }));

    // Turning one fix off keeps the others, their order and their models.
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        fixes: ['noise', 'jpeg'],
        fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }, jpeg],
      }),
    );
    // A fix moved to the top keeps the keyboard on its way back down.
    await openAdvancedSettings(user);
    await user.click(move('Move the JPEG fix earlier'));
    expect(labels()).toEqual(['JPEG', 'Noise', 'Upscale 4×']);
    expect(document.activeElement).toBe(move('Move the JPEG fix later'));
  });

  it('moves a fix without choosing anything again', async () => {
    // A recipe's models and a scale and overlap set by hand, none of them Best's own.
    const snapshot = readySnapshot([image('photo', true)]);
    const noise = { fix: 'noise' as const, model_id: 'scunet_color_real_psnr' };
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'best',
      selected_model_id: 'hat_s_x4',
      output_scale: 2,
      halo: 64,
      safe_memory: true,
      fixes: ['noise', 'blur'],
      fix_stages: [noise, blur],
    });
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    await user.click(screen.getByRole('button', { name: 'Move the noise fix later' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        quality: 'best',
        selected_model_id: 'hat_s_x4',
        output_scale: 2,
        halo: 64,
        safe_memory: true,
        fixes: ['blur', 'noise'],
        fix_stages: [blur, noise],
      }),
    );
  });

  it('moves a fix in Restore and only a new last fix brings its model and overlap', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const noise = { fix: 'noise' as const, model_id: 'scunet_color_real_psnr' };
    Object.assign(snapshot.settings, {
      task: 'denoise',
      quality: 'best',
      selected_model_id: 'scunet_color_real_psnr',
      output_scale: 1,
      halo: 64,
      fixes: ['blur', 'colour', 'noise'],
      fix_stages: [blur, jpeg, noise],
    });
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    // The last fix stays: the Restore model and its overlap stay as they are.
    await user.click(screen.getByRole('button', { name: 'Move the blur fix later' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'scunet_color_real_psnr',
        halo: 64,
        fix_stages: [jpeg, blur, noise],
      }),
    );
    // Blur becomes last: its model is the Restore model now, with the overlap it needs.
    await user.click(screen.getByRole('button', { name: 'Move the noise fix earlier' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        quality: 'best',
        selected_model_id: 'nafnet_reds_deblur',
        halo: 32,
        fixes: ['jpeg', 'noise', 'blur'],
        fix_stages: [jpeg, noise, blur],
      }),
    );
  });

  it('runs the fixes before the last one first at Same size, whose last fix is its model', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'JPEG artifacts' }));
    // JPEG goes before noise; the noise fix stays the model.
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'denoise_realplksr_1x',
        output_scale: 1,
        halo: 8,
        fixes: ['jpeg', 'noise'],
        fix_stages: [jpeg, { fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      }),
    );
    await openAdvancedSettings(user);
    expect(labels()).toEqual(['JPEG', 'Noise']);
    // A fix before the model is chosen like one before an upscale; the model stays.
    await openFixOptions(user, 'JPEG artifacts');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK_NOW }));
    const fixLibrary = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(fixLibrary).getByText('Choosing for Same size · JPEG artifacts')).toBeTruthy();
    await user.click(
      within(fixLibrary).getByRole('button', { name: 'Use for JPEG artifacts · Quick' }),
    );
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'denoise_realplksr_1x',
        halo: 8,
        preset_pins: { 'fix/jpeg/quick': 'fbcnn_color' },
      }),
    );
    await openRestoreLibrary(user);
    expect(
      within(screen.getByRole('dialog', { name: 'Model library' })).getByText(
        'Choosing for Same size · Noise',
      ),
    ).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Close model library' }));

    // Now JPEG is last: FBCNN becomes the model, with the overlap it needs.
    await openAdvancedSettings(user);
    await user.click(screen.getByRole('button', { name: 'Move the noise fix earlier' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'fbcnn_color',
        halo: 32,
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }, jpeg],
      }),
    );
    expect(labels()).toEqual(['Noise', 'JPEG']);

    // The host answers the save with the settings it holds.
    snapshot.settings = structuredClone(lastSaved());
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Scan clean-up');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    expect(api.saveRecipe.mock.calls[0][0].stages).toEqual([
      { kind: 'restore', model_id: 'denoise_realplksr_1x', fix: 'noise' },
      { kind: 'restore', model_id: 'fbcnn_color', fix: 'jpeg' },
    ]);

    await user.click(screen.getByRole('button', { name: 'Restore selected' }));
    await waitFor(() =>
      expect(api.startJobs).toHaveBeenCalledWith(
        expect.objectContaining({
          task: 'denoise',
          model_id: 'fbcnn_color',
          fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }, jpeg],
        }),
      ),
    );
  });

  it('turns Use for this job at Same size into its problem chip', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'denoise',
      output_scale: 1,
      quality: 'custom',
      selected_model_id: '__custom__',
      custom_model_path: '/models/mine.safetensors',
      custom_models: [{ path: '/models/mine.safetensors', name: 'mine' }],
    });
    const user = await mountWith(snapshot);
    const library = await openRestoreLibrary(user);
    await user.click(within(library).getByRole('button', { name: /SCUNet/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        quality: 'custom',
        output_scale: 1,
        selected_model_id: 'scunet_color_real_psnr',
        fixes: ['noise'],
        fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
      }),
    );
    // A problem it cannot fix brings a model that can.
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'nafnet_reds_deblur',
        fix_stages: [blur],
      }),
    );
  });

  it('lets your own checkpoint be the Same size model without a fix in front of it', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    api.chooseCustomModel.mockResolvedValueOnce('/models/mine.safetensors' as never);
    await openRestoreLibrary(user);
    await user.click(screen.getByRole('button', { name: /Your own file/ }));
    await user.click(screen.getByRole('button', { name: 'Choose checkpoint…' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: '__custom__',
        fix_stages: [],
        fixes: [],
      }),
    );
    await openAdvancedSettings(user);
    expect(labels()).toEqual(['Fix']);
    expect((screen.getByRole('checkbox', { name: 'Blur' }) as HTMLInputElement).checked).toBe(
      false,
    );
  });

  it('saves the fixes in order in a recipe and applies them again', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await openAdvancedSettings(user);
    await user.click(screen.getByRole('button', { name: 'Move the noise fix earlier' }));
    api.saveRecipe.mockImplementationOnce(async (recipe: Recipe) => {
      snapshot.recipes = [recipe];
      snapshot.settings = structuredClone(lastSaved());
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Two fixes');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    const recipe = api.saveRecipe.mock.calls[0][0];
    expect(recipe.fixes).toEqual(['noise', 'blur']);
    expect(recipe.stages).toEqual([
      { kind: 'restore', model_id: 'nafnet_sidd_width64', fix: 'noise' },
      { kind: 'restore', model_id: 'nafnet_reds_deblur', fix: 'blur' },
      { kind: 'upscale', model_id: 'realplksr_nomoswebphoto_x4' },
    ]);
    const saved = await screen.findByRole('button', { name: /^Two fixes/ });
    expect(saved.getAttribute('aria-pressed')).toBe('true');

    await openAdvancedSettings(user);
    await user.click(screen.getByRole('button', { name: 'Move the blur fix earlier' }));
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /^Two fixes/ }).getAttribute('aria-pressed')).toBe(
        'false',
      ),
    );
    await user.click(screen.getByRole('button', { name: /^Two fixes/ }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        fixes: ['noise', 'blur'],
        fix_stages: [{ fix: 'noise', model_id: 'nafnet_sidd_width64' }, blur],
      }),
    );
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(screen.getByRole('button', { name: /^Two fixes/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
  });

  it.each([
    {
      name: 'Restore with a chip',
      recipe: {
        task: 'denoise' as const,
        model_id: 'fbcnn_color',
        output_scale: 1,
        fixes: ['jpeg' as const],
        stages: [{ kind: 'restore' as const, model_id: 'fbcnn_color' }],
      },
      fix_stages: [jpeg],
      fixes: ['jpeg'],
    },
    {
      name: 'Restore without a chip',
      recipe: {
        task: 'denoise' as const,
        model_id: 'scunet_color_real_psnr',
        output_scale: 1,
        fixes: [],
        stages: [{ kind: 'restore' as const, model_id: 'scunet_color_real_psnr' }],
      },
      fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
      fixes: ['noise'],
    },
    {
      name: 'Upscale with a fix and Faces',
      recipe: {
        task: 'upscale' as const,
        model_id: 'hat_l_x4_imagenet',
        output_scale: 4,
        fixes: ['noise' as const, 'faces' as const],
        stages: [
          { kind: 'restore' as const, model_id: 'scunet_color_real_psnr' },
          { kind: 'upscale' as const, model_id: 'hat_l_x4_imagenet' },
        ],
      },
      fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
      fixes: ['noise'],
    },
  ])('applies a 0.3.5 recipe: $name', async ({ recipe, fix_stages, fixes }) => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.recipes = [
      {
        id: 'old',
        name: 'Old recipe',
        tile_size: 256,
        halo: 16,
        precision: 'fp32',
        safe_memory: true,
        ...recipe,
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: /^Old recipe/ }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: recipe.task,
        selected_model_id: recipe.model_id,
        fix_stages,
        fixes,
      }),
    );
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(screen.getByRole('button', { name: /^Old recipe/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
  });

  it('keeps a frame-by-frame video recipe and offers fixes for frame-by-frame video', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      quality: 'best',
      selected_model_id: 'span_photo_x4',
      selected_video_model_id: 'frame_by_frame',
    });
    const user = await mountWith(snapshot);
    // Frame-by-frame video offers fix stages; Faces only with a HAT model.
    expect(screen.getByRole('checkbox', { name: 'Noise' })).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Blur' })).toBeTruthy();
    expect(screen.queryByRole('checkbox', { name: 'Faces' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Clip');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    // 640×480 SD video auto-detects Old video, resolving Best's frame-by-frame model.
    expect(api.saveRecipe.mock.calls[0][0].stages).toEqual([
      { kind: 'video', model_id: 'localsr_old_video_m_x4_v1' },
    ]);
  });

  it('keeps fixes when the task becomes frame-by-frame video', async () => {
    const snapshot = readySnapshot([image('photo', true), video('clip')]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'custom',
      selected_model_id: 'span_photo_x4',
      fixes: ['blur', 'noise'],
      fix_stages: [blur, { fix: 'noise', model_id: 'scunet_color_real_psnr' }],
    });
    await mountWith(snapshot);
    const switched = structuredClone(snapshot);
    switched.media = [image('photo'), video('clip', true)];
    api.refreshSnapshot.mockResolvedValue(switched);
    await userEvent.click(screen.getByRole('button', { name: /^▶ clip\.mp4/ }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'video',
        video_task: 'upscale',
        fix_stages: [blur, { fix: 'noise', model_id: 'scunet_color_real_psnr' }],
        fixes: ['blur', 'noise'],
      }),
    );
  });

  it('keeps a fix without a model in the plan and neither downloads nor starts', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'best',
      selected_model_id: 'span_photo_x4',
      fixes: ['blur'],
      fix_stages: [{ fix: 'blur', model_id: 'retired_model' }],
    });
    snapshot.catalog.models.find((model) => model.model_id === 'span_photo_x4')!.installed = false;
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    expect(within(rows()[0]).getByText('No model for this fix')).toBeTruthy();
    expect(rows()[0].textContent).not.toContain('Needs your file');
    expect(screen.queryByRole('button', { name: /then upscale$/ })).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    await openFixOptions(user, 'Blur');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK }));
    expect(
      within(screen.getByRole('dialog', { name: 'Model library' })).getByText(
        'Choosing for Upscale · Blur',
      ),
    ).toBeTruthy();
  });

  it('does not blame an engine that has not answered yet', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine = null;
    Object.assign(snapshot.settings, {
      task: 'upscale',
      selected_model_id: 'span_photo_x4',
      fixes: ['blur', 'jpeg'],
      fix_stages: [blur, jpeg],
    });
    await mountWith(snapshot);
    expect(screen.queryByText(/runs one fix at a time/)).toBeNull();
  });

  it('refuses several fixes on an engine that runs one', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features = snapshot.engine!.features.filter(
      (feature) => feature !== 'image_multi_fix',
    );
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    expect(screen.queryByText(/runs one fix at a time/)).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    expect(
      screen.getByText('This engine runs one fix at a time. Update LocalSR to run several.'),
    ).toBeTruthy();
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('keeps the terms acceptance of each fix model apart', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    // The catalog is shared between tests; change a copy.
    snapshot.catalog = structuredClone(snapshot.catalog);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'best',
      selected_model_id: 'span_photo_x4',
      fixes: ['blur', 'jpeg'],
      fix_stages: [blur, jpeg],
    });
    for (const id of ['nafnet_reds_deblur', 'fbcnn_color']) {
      const model = snapshot.catalog.models.find((entry) => entry.model_id === id)!;
      model.installed = false;
      model.terms_acceptance_required = true;
    }
    const user = await mountWith(snapshot);
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    const blurNeeds = within(foot)
      .getByText('Blur · NAFNet REDS Deblur')
      .closest('.needs-you') as HTMLElement;
    const jpegNeeds = within(foot)
      .getByText('JPEG · FBCNN Color')
      .closest('.needs-you') as HTMLElement;
    const blurTerms = within(blurNeeds).getByRole('checkbox') as HTMLInputElement;
    const jpegTerms = within(jpegNeeds).getByRole('checkbox') as HTMLInputElement;
    // Start cannot fetch a model whose terms nobody accepted.
    expect(screen.queryByRole('button', { name: /then upscale$/ })).toBeNull();
    await user.click(blurTerms);
    expect(blurTerms.checked).toBe(true);
    expect(jpegTerms.checked).toBe(false);
    expect(within(blurNeeds).queryByRole('button', { name: /^Download model/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /then upscale$/ })).toBeNull();

    await openFixOptions(user, 'JPEG artifacts');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK_NOW }));
    const library = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('checkbox', { name: /reviewed.*license/i }));
    await user.click(within(library).getByRole('button', { name: /^Download/ }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith('fbcnn_color', true));
    await user.click(screen.getByRole('button', { name: 'Close model library' }));
    expect((within(blurNeeds).getByRole('checkbox') as HTMLInputElement).checked).toBe(true);
    expect((within(jpegNeeds).getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
  });

  it('clears a remembered fix on a custom upscaler without keeping the old checkpoint', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'custom',
      selected_model_id: 'hat_s_x4',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }],
      preset_pins: { 'fix/noise/best': 'scunet_color_real_psnr' },
    });
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    await openAdvancedSettings(user);
    await openFixOptions(user, 'Noise');
    await user.click(screen.getByRole('button', { name: LIBRARY_LINK }));
    await user.click(screen.getByRole('button', { name: 'Back to the default' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'hat_s_x4',
        quality: 'custom',
        fix_stages: [{ fix: 'noise', model_id: 'nafnet_sidd_width64' }],
        preset_pins: {},
      }),
    );
  });

  it('drops saved Faces quietly on load and across Restore and Upscale', async () => {
    const snapshot = readySnapshot([image('portrait', true)]);
    snapshot.engine!.features.push('face_aware');
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'best',
      selected_model_id: 'hat_l_x4_imagenet',
      preset_pins: { 'upscale/photo/best': 'hat_l_x4_imagenet' },
      fixes: ['faces'],
    });
    const user = await mountWith(snapshot);
    await waitFor(() => expect(lastSaved()).toMatchObject({ fixes: [] }));
    expect(screen.queryByRole('checkbox', { name: 'Faces' })).toBeNull();
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() => expect(lastSaved()).toMatchObject({ fixes: ['noise'] }));
    await user.click(screen.getByRole('radio', { name: '4×' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'upscale',
        fixes: ['noise'],
      }),
    );
  });

  it.each([false, true])(
    'downloads every fix once and only starts if preparation completes (cancel: %s)',
    async (cancel) => {
      const snapshot = readySnapshot([image('photo', true)]);
      Object.assign(snapshot.settings, {
        task: 'upscale',
        quality: 'best',
        selected_model_id: 'span_photo_x4',
        fixes: ['blur', 'colour', 'noise'],
        fix_stages: [blur, jpeg, { fix: 'noise', model_id: 'nafnet_sidd_width64' }],
      });
      const ids = snapshot.settings.fix_stages.map((stage) => stage.model_id);
      for (const model of snapshot.catalog.models)
        if (ids.includes(model.model_id)) model.installed = false;
      const pending = new Map<string, (error: Error) => void>();
      api.downloadModel.mockImplementation(async (id: string) => {
        if (cancel)
          return new Promise((_, reject) => {
            pending.set(id, reject);
          });
        snapshot.catalog.models.find((model) => model.model_id === id)!.installed = true;
        api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
      });
      api.cancelDownload.mockImplementation(async (id: string) => {
        pending.get(id)?.(new Error('download cancelled'));
        return undefined;
      });
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('button', { name: /^Download .*then upscale$/ }));
      if (cancel) {
        await user.click(await screen.findByRole('button', { name: 'Cancel downloads' }));
        await waitFor(() =>
          expect(api.cancelDownload.mock.calls.map((call) => call[0])).toEqual(
            expect.arrayContaining(ids),
          ),
        );
        await screen.findByRole('button', { name: /^Download .*then upscale$/ });
        expect(api.startJobs).not.toHaveBeenCalled();
        expect(api.downloadModel.mock.calls.map((call) => call[0])).toEqual(ids);
      } else {
        await waitFor(() => expect(api.startJobs).toHaveBeenCalled());
        expect(api.downloadModel.mock.calls.map((call) => call[0])).toEqual(ids);
        expect(api.startJobs).toHaveBeenCalledWith(
          expect.objectContaining({ fix_stages: snapshot.settings.fix_stages }),
        );
      }
    },
  );
});

describe('Comparing saved results', () => {
  // The Preview and Compare panes share one tab row; these read which one is shown.
  const compareTab = (): HTMLButtonElement =>
    within(screen.getByRole('tablist', { name: 'Main pane' })).getByRole<HTMLButtonElement>('tab', {
      name: 'Compare',
    });
  const previewTabSelected = (): boolean =>
    within(screen.getByRole('tablist', { name: 'Main pane' }))
      .getByRole('tab', { name: 'Preview' })
      .getAttribute('aria-selected') === 'true';
  /** A host with pair slots, answering every pair request with decoded previews. */
  function pairHost(
    snapshot: AppSnapshot,
    sizes: Record<string, { width: number; height: number }> = {},
  ): AppSnapshot {
    let generation = 0;
    snapshot.runtime.comparison_pair = {
      media_id: '',
      generation: 0,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    const slot = (target: string) =>
      target === 'original'
        ? { target_id: target, preview_data_url: '', width: 640, height: 480 }
        : {
            target_id: target,
            preview_data_url: `data:image/jpeg;base64,${target}`,
            width: sizes[target]?.width ?? 2560,
            height: sizes[target]?.height ?? 1920,
            preview_width: Math.min(sizes[target]?.width ?? 2048, 2048),
            preview_height: Math.min(sizes[target]?.height ?? 1536, 1536),
          };
    api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
      if (!pair) return;
      generation += 1;
      snapshot.runtime.comparison_pair = {
        media_id: mediaId,
        generation,
        showing: slot(pair.showing),
        against: slot(pair.against),
      };
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    return snapshot;
  }

  function completedJob(id: string, media = 'photo') {
    return {
      id,
      media_id: media,
      media_name: `${media}.png`,
      media_kind: 'image' as const,
      status: 'completed' as const,
      progress: 100,
      output_path: `/out/${id}.png`,
      error: '',
      created_at: 1,
    };
  }

  it('waits for the history, then decodes the newest result against the Original by id', async () => {
    const snapshot = pairHost(readySnapshot([image('photo', true)]));
    snapshot.jobs = [completedJob('saved')];
    let answer: (history: MediaResults) => void = () => {};
    api.listMediaResults.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    await mountWith(snapshot);
    expect(api.requestImageComparison).not.toHaveBeenCalled();
    answer(historyOf('photo', [row('saved')]));
    await waitFor(() =>
      expect(api.requestImageComparison).toHaveBeenCalledWith('photo', {
        showing: 'saved',
        against: 'original',
      }),
    );
    // One saved result keeps the compact view without choosers.
    await waitFor(() =>
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('saved'),
    );
    expect(screen.queryByRole('button', { name: /^Showing:/ })).toBeNull();
    expect(document.querySelector('.divider-labels')?.textContent).toContain('saved');
  });

  describe('an Edit result of a 4896 × 3264 photo', () => {
    const camera = { ...image('photo', true), width: 4896, height: 3264 };
    const open = async (size: { width: number; height: number }) => {
      const snapshot = pairHost(readySnapshot([camera]), { edited: size });
      snapshot.jobs = [completedJob('edited')];
      api.listMediaResults.mockResolvedValue(
        historyOf('photo', [row('edited', { kind: 'edit', model_label: 'Qwen Edit', scale: 0 })]),
      );
      await mountWith(snapshot);
      await waitFor(() =>
        expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('edited'),
      );
    };

    it('opens in Split with the divider and the three views, as an upscale does', async () => {
      // The engine's Edit size of 512 px gives 512 × 320 for this photo.
      await open({ width: 512, height: 320 });
      expect(screen.getByRole('slider', { name: 'Before and after comparison' })).toBeTruthy();
      const views = screen.getByRole('radiogroup', { name: 'Comparison view' });
      expect(
        within(views)
          .getAllByRole('radio')
          .map((view) => view.textContent?.trim()),
      ).toEqual(['Original', 'Split', 'Enhanced']);
      expect(within(views).getByRole('radio', { name: 'Split' }).getAttribute('aria-checked')).toBe(
        'true',
      );
      expect(document.querySelector('.comparison-note')).toBeNull();
      expect(document.querySelector('.divider-labels')?.textContent).toContain(
        'Qwen Edit · 512 × 320',
      );
      expect(document.querySelector('.source-image.contained')).toBeNull();
    });

    it('lets M peek at the original', async () => {
      await open({ width: 1024, height: 672 });
      expect(screen.getByRole('slider', { name: 'Before and after comparison' })).toBeTruthy();
      const result = document.querySelector<HTMLElement>('.result-image')!;
      const clipBefore = result.style.clipPath;
      await fireEvent.keyDown(window, { key: 'm' });
      expect(document.querySelector('.original-chip')?.textContent).toBe('Original');
      expect(document.querySelector<HTMLElement>('.result-image')!.style.clipPath).toBe(
        'inset(0 0 0 100%)',
      );
      await fireEvent.keyUp(window, { key: 'm' });
      expect(document.querySelector('.original-chip')).toBeNull();
      expect(document.querySelector<HTMLElement>('.result-image')!.style.clipPath).toBe(clipBefore);
    });

    it('stays alone, with the note, when it has another shape', async () => {
      await open({ width: 512, height: 512 });
      expect(screen.queryByRole('slider', { name: 'Before and after comparison' })).toBeNull();
      expect(screen.queryByRole('radiogroup', { name: 'Comparison view' })).toBeNull();
      expect(document.querySelector('.comparison-note')?.textContent).toContain(
        'has a different framing from the original',
      );
    });
  });

  describe('Use as input', () => {
    const useButton = () => screen.queryByRole('button', { name: 'Use as input' });

    it('is offered only while a finished result is on screen', async () => {
      const snapshot = pairHost(readySnapshot([image('photo', true)]));
      await mountWith(snapshot);
      expect(useButton()).toBeNull();
      cleanup();
      const finished = pairHost(readySnapshot([image('photo', true)]));
      finished.jobs = [completedJob('a1')];
      api.listMediaResults.mockResolvedValue(historyOf('photo', [row('a1')]));
      await mountWith(finished);
      expect(await screen.findByRole('button', { name: 'Use as input' })).toBeTruthy();
      expect(useButton()?.getAttribute('title')).toBe(
        'Add this result to Inputs so it can be processed again',
      );
    });

    it('asks the host for the shown result, then shows the Inputs tab', async () => {
      const snapshot = pairHost(readySnapshot([image('photo', true)]));
      snapshot.jobs = [completedJob('a1')];
      api.listMediaResults.mockResolvedValue(historyOf('photo', [row('a1')]));
      api.listAllMediaResults.mockResolvedValue([historyOf('photo', [row('a1')])]);
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      await user.click(await screen.findByRole('button', { name: /^Show a1/ }));
      await user.click(await screen.findByRole('button', { name: 'Use as input' }));
      expect(api.useResultAsInput).toHaveBeenCalledWith('/out/a1.png');
      expect(screen.getByRole('tab', { name: /^Inputs/ }).getAttribute('aria-selected')).toBe(
        'true',
      );
    });

    it('shows the host sentence when the result cannot be used', async () => {
      const snapshot = pairHost(readySnapshot([image('photo', true)]));
      snapshot.jobs = [completedJob('a1')];
      api.listMediaResults.mockResolvedValue(historyOf('photo', [row('a1')]));
      api.useResultAsInput.mockRejectedValueOnce('output path was not authorized');
      const user = await mountWith(snapshot);
      await user.click(await screen.findByRole('button', { name: 'Use as input' }));
      const dialog = await screen.findByRole('dialog');
      expect(within(dialog).getByText('Could not use the result as input')).toBeTruthy();
      expect(within(dialog).getByText(/output path was not authorized/)).toBeTruthy();
    });
  });

  describe('a click on an Outputs row', () => {
    it('shows another photo result during a video run and returns to the running input', async () => {
      const snapshot = pairHost(readySnapshot([video('clip', true), image('photo')]));
      snapshot.settings.task = 'video';
      snapshot.runtime.active_job_id = 'running';
      snapshot.jobs = [
        {
          ...completedJob('running', 'clip'),
          media_kind: 'video',
          status: 'running',
          output_path: '',
        },
        completedJob('saved'),
      ];
      const history = historyOf('photo', [row('saved')]);
      api.listMediaResults.mockResolvedValue(history);
      api.listAllMediaResults.mockResolvedValue([history]);
      api.selectMedia.mockImplementation(async (id) => {
        for (const media of snapshot.media) media.selected = media.id === id;
        api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
      });
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      await user.click(await screen.findByRole('button', { name: 'Show saved, photo.png' }));
      await waitFor(() =>
        expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('saved'),
      );
      await user.click(screen.getByRole('tab', { name: /Inputs/ }));
      await user.click(document.querySelector<HTMLButtonElement>('.media-list .media-select')!);
      await waitFor(() =>
        expect(document.querySelector('.preview-header')?.textContent).toContain('clip.mp4'),
      );
      expect(document.querySelector('.result-image')).toBeNull();
    });
    it('browses a saved video of the running input and returns to live preview from Inputs', async () => {
      const snapshot = pairHost(readySnapshot([video('clip', true)]));
      snapshot.settings.task = 'video';
      snapshot.runtime.active_job_id = 'running';
      snapshot.jobs = [
        {
          ...completedJob('running', 'clip'),
          media_kind: 'video',
          status: 'running',
          output_path: '',
        },
      ];
      const history = historyOf('clip', [
        row('old', { kind: 'video', output_path: '/out/old.mp4' }),
      ]);
      api.listAllMediaResults.mockResolvedValue([history]);
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      await user.click(await screen.findByRole('button', { name: 'Show old, clip.mp4' }));
      await waitFor(() =>
        expect(api.prepareVideoComparison).toHaveBeenCalledWith(
          'clip',
          expect.any(String),
          false,
          'old',
          true,
        ),
      );
      expect(await screen.findByRole('group', { name: 'Video playback controls' })).toBeTruthy();
      expect(screen.getByRole('button', { name: 'Open' })).toBeTruthy();
      await user.click(screen.getByRole('tab', { name: /Inputs/ }));
      await user.click(document.querySelector<HTMLButtonElement>('.media-list .media-select')!);
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Open' })).toBeNull());
      expect(screen.queryByRole('group', { name: 'Video playback controls' })).toBeNull();
      expect(document.querySelector('.source-image')).toBeTruthy();
    });
    it('a sequence result is opened as a folder, shown in the file manager and by its first frame', async () => {
      const snapshot = pairHost(readySnapshot([video('clip', true)]));
      snapshot.settings.task = 'video';
      snapshot.runtime.active_job_id = 'running';
      snapshot.jobs = [
        {
          ...completedJob('running', 'clip'),
          media_kind: 'video',
          status: 'running',
          output_path: '',
        },
      ];
      const history = historyOf('clip', [
        row('seq', {
          kind: 'video',
          output_path: '/out/clip_x4.frames',
          output_name: 'clip_x4.frames',
        }),
      ]);
      api.listAllMediaResults.mockResolvedValue([history]);
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      expect(await screen.findByText(/clip_x4\.frames/)).toBeTruthy();
      await user.click(await screen.findByRole('button', { name: 'Show seq, clip.mp4' }));
      const manager = fileManagerName(systemPlatform());
      const openFolder = await screen.findByRole('button', { name: 'Open folder' });
      const reveal = screen.getByRole('button', { name: `Show in ${manager}` });
      expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
      expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull();
      await user.click(openFolder);
      expect(api.openResult).toHaveBeenLastCalledWith('/out/clip_x4.frames');
      await user.click(reveal);
      expect(api.revealResult).toHaveBeenLastCalledWith('/out/clip_x4.frames');
      expect(document.querySelector('.comparison-note')?.textContent?.trim()).toBe(
        'An image sequence is shown by its first frame.',
      );
    });

    it('a file result keeps Open and Reveal and has no sequence note', async () => {
      const snapshot = pairHost(readySnapshot([video('clip', true)]));
      snapshot.settings.task = 'video';
      snapshot.runtime.active_job_id = 'running';
      snapshot.jobs = [
        {
          ...completedJob('running', 'clip'),
          media_kind: 'video',
          status: 'running',
          output_path: '',
        },
      ];
      const history = historyOf('clip', [
        row('old', { kind: 'video', output_path: '/out/old.mp4', output_name: 'old.mp4' }),
      ]);
      api.listAllMediaResults.mockResolvedValue([history]);
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      await user.click(await screen.findByRole('button', { name: 'Show old, clip.mp4' }));
      expect(await screen.findByRole('button', { name: 'Reveal' })).toBeTruthy();
      expect(screen.queryByRole('button', { name: 'Open folder' })).toBeNull();
      expect(document.querySelector('.comparison-note')).toBeNull();
    });

    const open = async (answer?: (target: string) => Promise<void>) => {
      const snapshot = pairHost(readySnapshot([image('photo', true)]));
      snapshot.jobs = [completedJob('a1'), completedJob('a2')];
      const history = historyOf('photo', [row('a2'), row('a1')]);
      api.listMediaResults.mockResolvedValue(history);
      api.listAllMediaResults.mockResolvedValue([history]);
      const user = await mountWith(snapshot);
      if (answer) {
        const immediate = api.requestImageComparison.getMockImplementation()!;
        api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
          if (pair) await answer(pair.showing);
          await immediate(mediaId, pair);
        });
      }
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      return user;
    };
    const views = () =>
      within(screen.getByRole('radiogroup', { name: 'Comparison view' }))
        .getAllByRole('radio')
        .map((view) => view.textContent?.trim());

    it('on Original shows the original alone, without a divider or view options', async () => {
      const user = await open();
      await user.click(await screen.findByRole('button', { name: /^Show the original/ }));
      await waitFor(() => expect(document.querySelector('.source-image')).toBeTruthy());
      expect(screen.queryByRole('slider', { name: 'Before and after comparison' })).toBeNull();
      expect(screen.queryByRole('radiogroup', { name: 'Comparison view' })).toBeNull();
      expect(document.querySelector('.result-image')).toBeNull();
    });

    it('on a result shows the original left and that result right, then another result', async () => {
      const user = await open();
      await user.click(await screen.findByRole('button', { name: /^Show a1/ }));
      await waitFor(() =>
        expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('a1'),
      );
      expect(views()).toEqual(['Original', 'Split', 'Enhanced']);
      await user.click(screen.getByRole('button', { name: /^Show a2/ }));
      await waitFor(() =>
        expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('a2'),
      );
      expect(views()).toEqual(['Original', 'Split', 'Enhanced']);
    });

    it('keeps the previous picture with a loading note until the pair is ready, then splits', async () => {
      let release: () => void = () => {};
      const gate = new Promise<void>((resolve) => (release = resolve));
      const user = await open(async (target) => {
        if (target === 'a2') await gate;
      });
      await user.click(await screen.findByRole('button', { name: /^Show a1/ }));
      await waitFor(() =>
        expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('a1'),
      );
      await user.click(screen.getByRole('button', { name: /^Show a2/ }));
      expect(await screen.findByText('Loading a2…')).toBeTruthy();
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('a1');
      expect(screen.queryByRole('radiogroup', { name: 'Comparison view' })).toBeNull();
      expect(document.querySelector('.divider-labels')).toBeNull();
      release();
      await waitFor(() => expect(screen.queryByText('Loading a2…')).toBeNull());
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('a2');
      expect(views()).toEqual(['Original', 'Split', 'Enhanced']);
    });

    it('shows the indicator over the original when only that was shown, and ignores a late answer', async () => {
      let release: () => void = () => {};
      const gate = new Promise<void>((resolve) => (release = resolve));
      const user = await open(async (target) => {
        if (target === 'a1') await gate;
      });
      await user.click(await screen.findByRole('button', { name: /^Show the original/ }));
      await user.click(screen.getByRole('button', { name: /^Show a1/ }));
      expect(await screen.findByText('Loading a1…')).toBeTruthy();
      expect(document.querySelector('.source-image')).toBeTruthy();
      expect(document.querySelector('.result-image')).toBeNull();
      expect(screen.queryByRole('radiogroup', { name: 'Comparison view' })).toBeNull();
      await user.click(screen.getByRole('button', { name: /^Show a2/ }));
      await waitFor(() =>
        expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('a2'),
      );
      release();
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('a2');
      expect(screen.queryByText('Loading a1…')).toBeNull();
    });
  });

  describe('Clear in the Outputs tab', () => {
    const open = async (rows: ResultSummary[]) => {
      const snapshot = pairHost(readySnapshot([image('photo', true)]));
      snapshot.jobs = rows.map((entry) => completedJob(entry.job_id));
      let history = historyOf('photo', rows);
      api.listAllMediaResults.mockImplementation(async () => [history]);
      api.clearResults.mockImplementation(async () => {
        history = historyOf('photo', []);
      });
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      await screen.findByRole('checkbox', { name: 'Original, photo.png' });
      return user;
    };

    it('asks with the count, keeps the list on Cancel and empties it on Clear', async () => {
      const user = await open([row('new'), row('old')]);
      await user.click(screen.getByRole('button', { name: 'Clear' }));
      const dialog = screen.getByRole('dialog');
      expect(dialog.textContent).toContain('Clear all 2 outputs from the list?');
      expect(dialog.textContent).toContain(
        'The files stay in their folders; only the list is emptied.',
      );
      expect(document.activeElement?.textContent).toBe('Cancel');
      await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
      expect(api.clearResults).not.toHaveBeenCalled();
      await user.click(screen.getByRole('button', { name: 'Clear' }));
      await user.keyboard('{Escape}');
      expect(screen.queryByRole('dialog')).toBeNull();
      expect(api.clearResults).not.toHaveBeenCalled();
      await user.click(screen.getByRole('button', { name: 'Clear' }));
      await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Clear' }));
      await waitFor(() => expect(api.clearResults).toHaveBeenCalledTimes(1));
      expect(api.clearMedia).not.toHaveBeenCalled();
      await screen.findByText('Results appear here as they finish.');
    });

    it('Unpick all drops the picks only, and clearing the list drops them too', async () => {
      const user = await open([row('new'), row('old')]);
      await user.click(screen.getByRole('checkbox', { name: 'Original, photo.png' }));
      await user.click(screen.getByRole('checkbox', { name: 'old, photo.png' }));
      expect(screen.getByText(/^2 of 4 chosen/).textContent).toContain('Unpick all');
      await user.click(screen.getByRole('button', { name: 'Unpick all' }));
      expect(screen.queryByText(/of 4 chosen/)).toBeNull();
      expect(api.clearResults).not.toHaveBeenCalled();
      expect(screen.getByRole('checkbox', { name: 'old, photo.png' })).toBeTruthy();
      await user.click(screen.getByRole('checkbox', { name: 'old, photo.png' }));
      await user.click(screen.getByRole('button', { name: 'Clear' }));
      await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Clear' }));
      await screen.findByText('Results appear here as they finish.');
      expect(screen.queryByText(/of 4 chosen/)).toBeNull();
    });
  });

  it('opens video Compare only from its button, shows two players and one transport, then three boxes, and releases on closing', async () => {
    const pause = vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    const load = vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
    const snapshot = readySnapshot([image('photo', true), video('clip')]);
    api.listAllMediaResults.mockResolvedValue([
      historyOf('clip', [
        { ...row('slow'), kind: 'video', output_fps: 15 },
        { ...row('fast'), kind: 'video', output_fps: 60 },
      ]),
    ]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    await user.click(await screen.findByRole('checkbox', { name: 'slow, clip.mp4' }));
    await user.click(screen.getByRole('checkbox', { name: 'fast, clip.mp4' }));
    expect(document.querySelector('.compare-pane')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    expect(document.querySelectorAll('.compare-pane video')).toHaveLength(1);
    expect(document.querySelectorAll('.compare-pane .image-stage canvas')).toHaveLength(2);
    expect(
      within(screen.getByRole('group', { name: 'Slot 1 details' })).getByText('Model: slow'),
    ).toBeTruthy();
    expect(
      within(screen.getByRole('group', { name: 'Slot 2 details' })).getByText('Model: fast'),
    ).toBeTruthy();
    expect(screen.getByRole('slider', { name: 'Divider between slot 1 and slot 2' })).toBeTruthy();
    expect(screen.getAllByRole('group', { name: 'Video playback controls' })).toHaveLength(1);
    await waitFor(() =>
      expect(document.activeElement?.getAttribute('aria-label')).toBe('Compare canvas'),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Original, clip.mp4' }));
    expect(document.querySelectorAll('.compare-pane video')).toHaveLength(1);
    expect(document.querySelectorAll('.compare-pane .boxes canvas')).toHaveLength(3);
    await user.click(screen.getByRole('tab', { name: 'Preview' }));
    expect(document.querySelectorAll('video')).toHaveLength(0);
    expect(pause).toHaveBeenCalled();
    expect(load).toHaveBeenCalled();
  });

  it('selects the file of the first ticked result when Compare opens, without changing the ticks or starting anything', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
    const snapshot = readySnapshot([image('photo', true), video('clip')]);
    api.selectMedia.mockImplementation(async (id: string) => {
      snapshot.media.forEach((item) => (item.selected = item.id === id));
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    api.listAllMediaResults.mockResolvedValue([
      historyOf('clip', [
        { ...row('slow'), kind: 'video', output_fps: 15 },
        { ...row('fast'), kind: 'video', output_fps: 60 },
      ]),
    ]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    await user.click(await screen.findByRole('checkbox', { name: 'slow, clip.mp4' }));
    await user.click(screen.getByRole('checkbox', { name: 'fast, clip.mp4' }));
    // Ticking alone selects nothing.
    expect(api.selectMedia).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    await waitFor(() => expect(api.selectMedia).toHaveBeenCalledWith('clip'));
    await waitFor(() => expect(document.querySelectorAll('.compare-pane video')).toHaveLength(1));
    expect(screen.getByText(/^2 of 4 chosen/)).toBeTruthy();
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('compares two photo outputs of one source in slider and boxes with job details and omits missing fields', async () => {
    const first = row('first', {
      model_label: 'Upscale',
      stages: [
        { kind: 'restore', model_id: 'fix', model_label: 'Fix' },
        { kind: 'upscale', model_id: 'up', model_label: 'Upscale' },
      ],
      ui: { quality: 'best', content: 'photo', recipe_name: '', fixes: ['blur', 'noise'] },
      scale: 4,
      elapsed_seconds: 95,
      device: 'mps',
      neural_engine: true,
      completed_at: 1_700_000_000_000,
    });
    const older = row('older', {
      model_label: 'Legacy',
      stages: [],
      ui: null,
      scale: 0,
      elapsed_seconds: 0,
      device: '',
      completed_at: 0,
    });
    const snapshot = pairHost(readySnapshot([image('photo', true)]));
    snapshot.jobs = [completedJob('first'), completedJob('older')];
    const sizes: Record<string, { width: number; height: number }> = {
      first: { width: 2560, height: 1920 },
      older: { width: 1280, height: 960 },
    };
    api.requestCompare.mockImplementation(async (picks) => {
      snapshot.runtime.compare = {
        generation: 1,
        slots: picks.map((pick) => {
          const size = pick.kind === 'output' ? sizes[pick.job_id] : { width: 640, height: 480 };
          return {
            pick,
            media_kind: 'image',
            status: 'ready',
            preview_data_url: `data:image/png;base64,${pick.kind === 'output' ? pick.job_id : 'orig'}`,
            error: '',
            width: size.width,
            height: size.height,
            preview_width: size.width,
            preview_height: size.height,
          };
        }),
      };
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    api.listAllMediaResults.mockResolvedValue([historyOf('photo', [first, older])]);
    snapshot.capabilities.devices[0].neural_engine = true;
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    await user.click(await screen.findByRole('checkbox', { name: 'Upscale, photo.png' }));
    await user.click(screen.getByRole('checkbox', { name: 'Legacy, photo.png' }));
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    expect(screen.getByRole('slider', { name: 'Divider between slot 1 and slot 2' })).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByRole('group', { name: 'Slot 1 details' }).textContent).toContain(
        'Output: 2560 × 1920',
      ),
    );
    const slot1 = screen.getByRole('group', { name: 'Slot 1 details' });
    expect(slot1.textContent).toContain('Models: Fix → Upscale');
    expect(slot1.textContent).toContain('Fixes: Blur → Noise');
    expect(slot1.textContent).toContain('Scale: 4×');
    expect(slot1.textContent).toContain('Time: 1:35');
    expect(slot1.textContent).toContain('Device: Neural Engine');
    expect(slot1.textContent).toContain(
      `Date: ${new Date(1_700_000_000_000).toLocaleDateString()}`,
    );
    const slot2 = screen.getByRole('group', { name: 'Slot 2 details' });
    expect(slot2.textContent).toContain('Model: Legacy');
    expect(slot2.textContent).toContain('Output: 1280 × 960');
    expect(slot2.textContent).not.toMatch(/unknown|Fixes:|Scale:|Time:|Device:|Date:/i);
    await user.click(screen.getByRole('radio', { name: 'Boxes' }));
    expect(document.querySelectorAll('.compare-pane .boxes .box')).toHaveLength(2);
    expect(screen.getByRole('group', { name: 'Slot 1 details' })).toBeTruthy();
    expect(screen.getByRole('group', { name: 'Slot 2 details' })).toBeTruthy();
  });

  it('ticks grouped originals and outputs into Compare in order and keeps them across tabs', async () => {
    const snapshot = pairHost(readySnapshot([image('photo', true)]));
    snapshot.jobs = [completedJob('new'), completedJob('old')];
    api.listAllMediaResults.mockResolvedValue([historyOf('photo', [row('new'), row('old')])]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    const original = await screen.findByRole('checkbox', { name: 'Original, photo.png' });
    const output = screen.getByRole('checkbox', { name: 'old, photo.png' });
    // No picks: Clear alone, no count and no Compare button.
    expect(document.querySelector('.compare-bar')?.textContent?.trim()).toBe('Clear');
    await user.click(original);
    expect(screen.queryByRole('button', { name: /^Compare these/ })).toBeNull();
    expect(screen.getByText(/^1 of 4 chosen/)).toBeTruthy();
    await user.click(output);
    await waitFor(() =>
      expect(api.requestCompare).toHaveBeenLastCalledWith([
        { kind: 'original', media_id: 'photo' },
        { kind: 'output', media_id: 'photo', job_id: 'old' },
      ]),
    );
    // A picked row shows its slot number at its end.
    expect(original.querySelector('.slot-number')?.textContent).toBe('1');
    expect(output.querySelector('.slot-number')?.textContent).toBe('2');
    expect(
      screen.getByRole('checkbox', { name: 'new, photo.png' }).querySelector('.slot-number'),
    ).toBeNull();
    // Picking never changes the centre: the Preview stays shown until the button is pressed.
    expect(previewTabSelected()).toBe(true);
    expect(screen.queryByRole('slider', { name: /Divider between slot 1 and slot 2/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    expect(screen.queryByRole('button', { name: /^Compare these|^Comparing/ })).toBeNull();
    expect(screen.getByText(/^2 of 4 chosen/)).toBeTruthy();
    expect(screen.getByRole('slider', { name: /Divider between slot 1 and slot 2/ })).toBeTruthy();
    expect(
      within(screen.getByRole('tablist', { name: 'Main pane' }))
        .getAllByRole('tab')
        .map((tab) => tab.textContent),
    ).toEqual(['Preview', 'Compare']);
    await user.click(screen.getByRole('tab', { name: 'Preview' }));
    // Back in the preview the tabs stay, the picks stay and the button is offered again.
    expect(previewTabSelected()).toBe(true);
    expect(screen.getByText(/^2 of 4 chosen/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    expect(screen.getByRole('button', { name: 'Swap slots 1 and 2' })).toBeTruthy();
    await fireEvent.keyDown(screen.getByRole('tablist', { name: 'Main pane' }), {
      key: 'ArrowLeft',
    });
    expect(previewTabSelected()).toBe(true);
  });

  async function openCompareOfTwo() {
    const snapshot = pairHost(readySnapshot([image('photo', true)]));
    snapshot.jobs = [completedJob('new'), completedJob('old')];
    api.listAllMediaResults.mockResolvedValue([historyOf('photo', [row('new'), row('old')])]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    const original = await screen.findByRole('checkbox', { name: 'Original, photo.png' });
    const output = screen.getByRole('checkbox', { name: 'old, photo.png' });
    await user.click(original);
    await user.click(output);
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    expect(screen.getByRole('tablist', { name: 'Main pane' })).toBeTruthy();
    return { user, original, output, snapshot };
  }

  it('leaves Compare for the preview on Escape, but not while a dialog is open', async () => {
    const { user } = await openCompareOfTwo();
    await user.click(screen.getByRole('tab', { name: /^Inputs/ }));
    await user.click(screen.getByRole('button', { name: /^Clear$/ }));
    expect(screen.getByRole('dialog')).toBeTruthy();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('tablist', { name: 'Main pane' })).toBeTruthy();
    await user.keyboard('{Escape}');
    expect(previewTabSelected()).toBe(true);
  });

  it('asks the host to compare once per change of picks, however often the state refreshes', async () => {
    let changed: () => void = () => {};
    api.listenForStateChange.mockImplementation(async (handler) => {
      changed = handler;
      return () => undefined;
    });
    const { snapshot } = await openCompareOfTwo();
    expect(api.requestCompare).toHaveBeenCalledTimes(2);
    for (let round = 0; round < 4; round++) {
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
      changed();
      await new Promise((resolve) => setTimeout(resolve, 120));
    }
    expect(api.requestCompare).toHaveBeenCalledTimes(2);
  });

  it('closes Compare by itself when fewer than two picks remain', async () => {
    const { user, output } = await openCompareOfTwo();
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    await user.click(output);
    expect(previewTabSelected()).toBe(true);
    expect(compareTab().disabled).toBe(true);
    expect(screen.queryByRole('button', { name: /^Compare these/ })).toBeNull();
    await user.click(output);
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    await user.click(screen.getByRole('button', { name: 'Remove old from the compare' }));
    expect(previewTabSelected()).toBe(true);
  });

  it('shows the pane tabs, then the file name with its size and the view options in one row', async () => {
    const snapshot = pairHost(readySnapshot([image('photo', true)]));
    snapshot.jobs = [completedJob('saved')];
    api.listMediaResults.mockResolvedValue(historyOf('photo', [row('saved')]));
    await mountWith(snapshot);
    const header = document.querySelector<HTMLElement>('.preview-header')!;
    // The same tabs as Compare start the row; Compare waits for two ticked outputs.
    expect(header.firstElementChild?.getAttribute('aria-label')).toBe('Main pane');
    expect(previewTabSelected()).toBe(true);
    expect(compareTab().disabled).toBe(true);
    expect(compareTab().title).toBe('Tick two outputs to compare');
    expect(header.firstElementChild?.nextElementSibling?.classList.contains('header-file')).toBe(
      true,
    );
    expect(header.querySelector('.file-name')?.getAttribute('title')).toBe('photo.png');
    expect(within(header).getByText('640 × 480')).toBeTruthy();
    expect(await within(header).findByRole('radiogroup', { name: 'Comparison view' })).toBeTruthy();
    expect(document.querySelector('.main-heading')).toBeNull();
  });

  it('keeps the end of a long file name in the list, the header and Outputs, with the full name on hover', async () => {
    const name = 'IMG_490C1E18-B4D1-47E5-AC62-FD97F5A26811.jpeg';
    const snapshot = pairHost(readySnapshot([{ ...image('photo', true), name }]));
    snapshot.jobs = [completedJob('saved')];
    api.listAllMediaResults.mockResolvedValue([historyOf('photo', [row('saved')])]);
    const user = await mountWith(snapshot);
    const named = (scope: string) =>
      document.querySelector(`${scope} .file-name[title="${name}"] .file-name-tail`)?.textContent;
    expect(named('.media-row')).toBe('26811.jpeg');
    expect(named('.preview-header')).toBe('26811.jpeg');
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    await waitFor(() => expect(named('.group-head')).toBe('26811.jpeg'));
  });

  it('a click on an Outputs row selects its input and shows that result in the Preview', async () => {
    const current = pairHost(readySnapshot([image('first', true), image('second')]), {
      a1: { width: 1600, height: 1067 },
      b1: { width: 512, height: 320 },
    });
    current.jobs = [completedJob('a1', 'first'), completedJob('b1', 'second')];
    api.listAllMediaResults.mockResolvedValue([
      historyOf('first', [row('a1')]),
      historyOf('second', [row('b1', { kind: 'edit', model_label: 'Qwen Edit', scale: 0 })]),
    ]);
    api.listMediaResults.mockImplementation(async (id: string) =>
      id === 'first' ? historyOf('first', [row('a1')]) : historyOf('second', [row('b1')]),
    );
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
      api.refreshSnapshot.mockResolvedValue(structuredClone(current));
    });
    render(App);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('tab', { name: /^Outputs/ }));
    // Two picks, Compare open: a click on a row still goes to the Preview of that picture.
    await user.click(await screen.findByRole('checkbox', { name: 'Original, first.png' }));
    await user.click(screen.getByRole('checkbox', { name: 'a1, first.png' }));
    await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
    expect(screen.getByRole('tablist', { name: 'Main pane' })).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Show Qwen Edit, second.png' }));
    expect(api.selectMedia).toHaveBeenCalledWith('second');
    await waitFor(() =>
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('b1'),
    );
    expect(previewTabSelected()).toBe(true);
    // The shown row is marked, and no pick changed.
    expect(
      screen.getByRole('button', { name: 'Show Qwen Edit, second.png' }).closest('.media-row')
        ?.classList,
    ).toContain('selected');
    expect(
      screen.getByRole('checkbox', { name: 'a1, first.png' }).getAttribute('aria-checked'),
    ).toBe('true');
    expect(
      screen.getByRole('checkbox', { name: 'Qwen Edit, second.png' }).getAttribute('aria-checked'),
    ).toBe('false');
  });

  it('leaves video Compare and shows Preview when clicking an item in Inputs', async () => {
    const pause = vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    const load = vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
    try {
      const current = readySnapshot([image('DSCF4325'), video('IMG_1081', true)]);
      current.settings.task = 'video';
      api.listAllMediaResults.mockResolvedValue([
        historyOf('IMG_1081', [{ ...row('best'), kind: 'video', output_fps: 28.36 }]),
      ]);
      api.selectMedia.mockImplementation(async (id: string) => {
        current.media.forEach((item) => (item.selected = item.id === id));
        api.refreshSnapshot.mockResolvedValue(structuredClone(current));
      });
      const user = await mountWith(current);
      await user.click(screen.getByRole('tab', { name: /Outputs/ }));
      await user.click(await screen.findByRole('checkbox', { name: 'Original, IMG_1081.mp4' }));
      await user.click(screen.getByRole('checkbox', { name: 'best, IMG_1081.mp4' }));
      await user.click(screen.getByRole('button', { name: 'Compare these 2' }));
      expect(document.querySelector('.compare-pane')).toBeTruthy();

      await user.click(screen.getByRole('tab', { name: /^Inputs/ }));
      await user.click(screen.getByRole('button', { name: /^DSCF4325\.png/ }));
      await waitFor(() => expect(document.querySelector('.compare-pane')).toBeNull());
      expect(document.querySelector('.preview-header .file-name')?.getAttribute('title')).toBe(
        'DSCF4325.png',
      );
    } finally {
      pause.mockRestore();
      load.mockRestore();
    }
  });

  it('drops the picks of an image that left the list, in Compare and in the request to the host', async () => {
    const snapshot = pairHost(readySnapshot([image('first', true), image('second')]));
    snapshot.jobs = [completedJob('a1', 'first'), completedJob('b1', 'second')];
    api.listAllMediaResults.mockResolvedValue([
      historyOf('first', [row('a1')]),
      historyOf('second', [row('b1')]),
    ]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    await user.click(await screen.findByRole('checkbox', { name: 'Original, first.png' }));
    await user.click(screen.getByRole('checkbox', { name: 'b1, second.png' }));
    await waitFor(() =>
      expect(api.requestCompare).toHaveBeenLastCalledWith([expect.anything(), expect.anything()]),
    );
    api.removeMedia.mockImplementationOnce(async () => {
      const left = structuredClone(snapshot);
      left.media = left.media.filter((item) => item.id === 'first');
      left.jobs = left.jobs.filter((job) => job.media_id === 'first');
      api.refreshSnapshot.mockResolvedValue(left);
      api.listAllMediaResults.mockResolvedValue([historyOf('first', [row('a1')])]);
    });
    await user.click(screen.getByRole('tab', { name: /^Inputs/ }));
    await user.click(screen.getByRole('button', { name: 'Remove second.png' }));
    await waitFor(() =>
      expect(api.requestCompare).toHaveBeenLastCalledWith([
        { kind: 'original', media_id: 'first' },
      ]),
    );
  });

  it('drops a late history answer that belongs to another image', async () => {
    const snapshot = pairHost(readySnapshot([image('first', true), image('second')]));
    snapshot.jobs = [completedJob('a1', 'first'), completedJob('a2', 'first')];
    api.listMediaResults.mockImplementation(async () =>
      historyOf('second', [row('b1'), row('b2')]),
    );
    await mountWith(snapshot);
    await waitFor(() => expect(api.listMediaResults).toHaveBeenCalledWith('first'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole('button', { name: /^Showing:/ })).toBeNull();
    expect(screen.queryByText(/b1/)).toBeNull();
  });

  it('cancels only the selected image runs and keeps Cancel queue for everything', async () => {
    const snapshot = readySnapshot([image('photo', true), image('other')]);
    snapshot.runtime.active_job_id = 'trial-1';
    snapshot.jobs = [
      { ...completedJob('other-job', 'other'), status: 'queued', output_path: '' },
      { ...completedJob('trial-1'), status: 'running', output_path: '' },
    ];
    const user = await mountWith(snapshot);
    await user.click(await screen.findByRole('button', { name: 'Cancel runs for this photo' }));
    expect(api.cancelJobsForMedia).toHaveBeenCalledWith('photo', false);
    expect(api.cancelJobs).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy();
  });

  it('tells you to download models when fewer than 2 can be compared', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.batch_mode = false;
    snapshot.catalog.models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Upscale & restore$/);
    await openAdvancedSettings(user);
    await user.click(
      await screen.findByRole('button', { name: 'Try other upscalers on this photo' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(dialog).getByText(/Comparing needs at least 2 installed models/)).toBeTruthy();
  });

  it('runs 2 to 4 installed models from Try others with the settings the plan card showed', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.batch_mode = false;
    api.estimateModelTrials.mockImplementation(async (_media, ids) =>
      ids.map((id, index) => ({
        model_id: id,
        model_label: id,
        seconds: index === 0 ? 30 : null,
      })),
    );
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Upscale & restore$/);
    await openAdvancedSettings(user);
    await user.click(
      await screen.findByRole('button', { name: 'Try other upscalers on this photo' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    expect(within(dialog).getByText('Try other upscalers on photo.png')).toBeTruthy();
    const boxes = within(dialog)
      .getAllByRole('checkbox')
      .filter((box) => !(box as HTMLInputElement).disabled);
    expect(boxes.length).toBeGreaterThanOrEqual(2);
    await user.click(boxes[0]);
    expect(
      (within(dialog).getByRole('button', { name: 'Run 1 model' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    await user.click(boxes[1]);
    // A total only when every model was measured; here one is not.
    expect(await within(dialog).findByText(/not yet measured for/)).toBeTruthy();
    const run = within(dialog).getByRole('button', { name: 'Run 2 models' });
    expect(run.classList.contains('primary')).toBe(false);
    await user.click(run);
    expect(api.startModelTrials).toHaveBeenCalledTimes(1);
    expect(api.startJobs).not.toHaveBeenCalled();
    const [media, ids, base] = api.startModelTrials.mock.calls[0];
    expect(media).toBe('photo');
    expect(ids).toHaveLength(2);
    expect(base).toMatchObject({
      media_ids: ['photo'],
      batch_mode: false,
      task: 'upscale',
      output_scale: snapshot.settings.output_scale,
      ui: expect.objectContaining({ content: expect.any(String) }),
    });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
  });
});

/** Files dropped on the window, as the native drop listener reports them. */
function dropFiles(paths: string[]): void {
  api.listenForFileDrops.mock.calls[0][0].drop(paths);
}

describe('Dialogs and refused host calls', () => {
  it('a dialog opened over the Clear question replaces it, buttons included', async () => {
    const user = await mountWith(readySnapshot([image('first', true), image('second')]));
    await user.click(screen.getByRole('button', { name: 'Clear' }));
    expect(screen.getByRole('dialog').textContent).toContain('Clear all 2 items');
    api.addMedia.mockRejectedValueOnce('The file type is not supported.');
    dropFiles(['/x/bad.xyz']);
    await waitFor(() =>
      expect(screen.getByRole('dialog').textContent).toContain('Could not add dropped files'),
    );
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.queryByRole('button', { name: 'Clear' })).toBeNull();
    expect(dialog.getByRole('button', { name: 'OK' })).toBeTruthy();
    expect(api.clearMedia).not.toHaveBeenCalled();
  });

  it('gives an error dialog the keyboard: Tab stays in, Escape closes, focus returns', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await chooseTask(user, /^Upscale & restore$/);
    api.startJobs.mockRejectedValueOnce('No GPU.');
    const start = screen.getByRole('button', { name: 'Upscale selected' });
    start.focus();
    await user.keyboard('{Enter}');
    const dialog = await screen.findByRole('dialog');
    expect(dialog.contains(document.activeElement)).toBe(true);
    for (let step = 0; step < 4; step++) {
      await user.tab();
      expect(dialog.contains(document.activeElement), `Tab ${step + 1}`).toBe(true);
    }
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(start);
  });

  it('answers the Clear question with Cancel on Escape, and puts Cancel first', async () => {
    const user = await mountWith(readySnapshot([image('first', true), image('second')]));
    await user.click(screen.getByRole('button', { name: 'Clear' }));
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Cancel' }));
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(api.clearMedia).not.toHaveBeenCalled();
  });

  it('closes the model library on Escape and gives it the keyboard', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await chooseMenuItem('view.models');
    const library = await screen.findByRole('dialog', { name: 'Model library' });
    expect(library.contains(document.activeElement)).toBe(true);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull();
  });

  it('closes the update panel on Escape', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await chooseMenuItem('app.updates');
    const panel = await screen.findByRole('dialog', { name: 'Software update' });
    expect(panel.contains(document.activeElement)).toBe(true);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('keeps the count in the Clear question true while the list changes', async () => {
    const user = await mountWith(readySnapshot([image('first', true), image('second')]));
    await user.click(screen.getByRole('button', { name: 'Clear' }));
    expect(screen.getByRole('dialog').textContent).toContain('Clear all 2 items');
    const more = readySnapshot([
      image('first', true),
      image('second'),
      image('third'),
      image('fourth'),
      image('fifth'),
    ]);
    api.refreshSnapshot.mockResolvedValue(structuredClone(more));
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() =>
      expect(screen.getByRole('dialog').textContent).toContain('Clear all 5 items'),
    );
    // Nothing left to clear: the question goes away.
    api.refreshSnapshot.mockResolvedValue(structuredClone(readySnapshot([])));
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('ignores menu actions while a question is open, so a job cannot start behind it', async () => {
    const user = await mountWith(readySnapshot([image('first', true), image('second')]));
    await user.click(screen.getByRole('button', { name: 'Clear' }));
    await chooseMenuItem('file.start');
    await chooseMenuItem('file.add-media');
    expect(api.startJobs).not.toHaveBeenCalled();
    expect(api.chooseMediaFiles).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog').textContent).toContain('Clear all 2 items');
    // Cancel is never held back: it ends work instead of starting any.
    await chooseMenuItem('file.cancel');
    expect(api.cancelJobs).toHaveBeenCalledTimes(1);
  });

  it('tells the user when the host refuses a confirmed Clear', async () => {
    const user = await mountWith(readySnapshot([image('first', true), image('second')]));
    api.clearMedia.mockRejectedValueOnce(
      'wait for the current queue to finish or cancel it before changing media',
    );
    await user.click(screen.getByRole('button', { name: 'Clear' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(screen.getByRole('dialog').textContent).toContain('queue'));
    expect(screen.getByRole('dialog').textContent).toContain('Could not clear the list');
  });

  it('keeps the keyboard in the list when the focused Remove button goes with its row', async () => {
    const current = readySnapshot([image('first', true), image('second'), image('third')]);
    const user = await mountWith(current);
    api.removeMedia.mockImplementationOnce(async () => {
      current.media = current.media.filter((item) => item.id !== 'second');
      api.refreshSnapshot.mockResolvedValue(structuredClone(current));
    });
    screen.getByRole('button', { name: 'Remove second.png' }).focus();
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Remove second.png' })).toBeNull(),
    );
    // The next row's Remove button takes over; after the last row it is the one before.
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Remove third.png' })),
    );
    api.removeMedia.mockImplementationOnce(async () => {
      current.media = current.media.filter((item) => item.id !== 'third');
      api.refreshSnapshot.mockResolvedValue(structuredClone(current));
    });
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Remove first.png' })),
    );
  });

  it('switches the task back to match a remaining photo when the selected video is removed', async () => {
    const current = readySnapshot([image('DSCF4325', false), video('IMG_4120', true)]);
    current.settings.task = 'video';
    const user = await mountWith(current);
    api.saveSettings.mockClear();

    api.removeMedia.mockImplementationOnce(async () => {
      current.media = [{ ...image('DSCF4325', true) }];
      api.refreshSnapshot.mockResolvedValue(structuredClone(current));
    });

    await user.click(screen.getByRole('button', { name: 'Remove IMG_4120.mp4' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenCalledWith(expect.objectContaining({ task: 'upscale' })),
    );
    expect(screen.queryByText(/does not match video/i)).toBeNull();
  });

  describe('when the host refuses what the user asked for', () => {
    const refusal = 'unsupported media file type';
    const shown = async (title: string) => {
      await waitFor(() => expect(screen.getByRole('dialog').textContent).toContain(title));
      expect(screen.getByRole('dialog').textContent).toContain(refusal);
    };

    it('says so for Add Media…', async () => {
      const user = await mountWith(readySnapshot([image('first', true)]));
      api.chooseMediaFiles.mockResolvedValueOnce(['/x/photo.heic']);
      api.addMedia.mockRejectedValueOnce(refusal);
      await user.click(screen.getAllByRole('button', { name: 'Add Media…' })[0]);
      await shown('Could not add files');
    });

    it('says so for Add folder…', async () => {
      const user = await mountWith(readySnapshot([image('first', true)]));
      api.chooseMediaFolder.mockRejectedValueOnce(refusal);
      await user.click(screen.getByRole('button', { name: 'Add folder…' }));
      await shown('Could not add the folder');
      api.chooseMediaFolder.mockResolvedValueOnce({ paths: ['/x/a.png'], outputDirectory: '/x' });
      api.addMedia.mockRejectedValueOnce(refusal);
      await user.click(screen.getByRole('button', { name: 'OK' }));
      await user.click(screen.getByRole('button', { name: 'Add folder…' }));
      await shown('Could not add the folder');
      expect(api.saveSettings).not.toHaveBeenCalledWith(
        expect.objectContaining({ output_directory: '/x' }),
      );
    });

    it('says so for clicking an item', async () => {
      const user = await mountWith(readySnapshot([image('first', true), image('second')]));
      api.selectMedia.mockRejectedValueOnce(refusal);
      await user.click(screen.getByRole('button', { name: /^second\.png/ }));
      await shown('Could not select the item');
    });

    it('says so for Remove', async () => {
      const user = await mountWith(readySnapshot([image('first', true), image('second')]));
      api.removeMedia.mockRejectedValueOnce(refusal);
      await user.click(screen.getByRole('button', { name: 'Remove second.png' }));
      await shown('Could not remove the item');
    });

    it('says so for Open and Reveal on a result', async () => {
      const snapshot = readySnapshot([image('first', true)]);
      snapshot.jobs = [
        {
          id: 'job-first',
          media_id: 'first',
          media_name: 'first.png',
          media_kind: 'image',
          status: 'completed',
          progress: 100,
          output_path: '/private/first-output.png',
          error: '',
          created_at: 1,
        },
      ];
      snapshot.runtime.last_output_path = '/private/first-output.png';
      const user = await mountWith(snapshot);
      api.openResult.mockRejectedValueOnce(refusal);
      await user.click(screen.getByRole('button', { name: 'Open' }));
      await shown('Could not open the result');
      await user.click(screen.getByRole('button', { name: 'OK' }));
      api.revealResult.mockRejectedValueOnce(refusal);
      await user.click(screen.getByRole('button', { name: 'Reveal' }));
      await shown('Could not show the result');
    });

    it('deletes a saved recipe from the library only after confirmation and reports errors', async () => {
      const snapshot = readySnapshot([image('first', true)]);
      const model = snapshot.catalog.models.find((entry) => entry.native_scale === 4)!;
      snapshot.recipes = [
        {
          id: 'jens67',
          name: 'Jens67',
          task: 'upscale',
          model_id: model.model_id,
          output_scale: 4,
          tile_size: 256,
          halo: 32,
          precision: 'fp32',
          safe_memory: true,
        },
      ];
      const user = await mountWith(snapshot);
      await user.click(screen.getByRole('button', { name: 'Recipes' }));
      await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
      const dialog = screen.getByRole('dialog', { name: 'Recipes' });

      api.deleteRecipe.mockRejectedValueOnce(refusal);
      await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
      expect(api.deleteRecipe).not.toHaveBeenCalled();
      expect(within(dialog).getByText('Delete Jens67?')).toBeTruthy();

      await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
      expect(api.deleteRecipe).not.toHaveBeenCalled();

      await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
      await user.keyboard('{Escape}');
      expect(api.deleteRecipe).not.toHaveBeenCalled();

      await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
      await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
      expect(api.deleteRecipe).toHaveBeenCalledWith('jens67');
      const errDialog = await screen.findByRole('dialog', { name: 'Could not delete the recipe' });
      expect(errDialog.textContent).toContain(refusal);
      await user.click(within(errDialog).getByRole('button', { name: 'OK' }));

      await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
      await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
      expect(api.deleteRecipe).toHaveBeenCalledTimes(2);
    });
  });
});

describe('automatic starts and comparison labels', () => {
  function pairHost(snapshot: AppSnapshot): AppSnapshot {
    let generation = 0;
    snapshot.runtime.comparison_pair = {
      media_id: '',
      generation: 0,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    const slot = (target: string) =>
      target === 'original'
        ? { target_id: target, preview_data_url: '', width: 640, height: 480 }
        : {
            target_id: target,
            preview_data_url: `data:image/jpeg;base64,${target}`,
            width: 2560,
            height: 1920,
            preview_width: 2048,
            preview_height: 1536,
          };
    api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
      if (!pair) return;
      generation += 1;
      snapshot.runtime.comparison_pair = {
        media_id: mediaId,
        generation,
        showing: slot(pair.showing),
        against: slot(pair.against),
      };
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    return snapshot;
  }

  function completedJob(id: string, media = 'photo') {
    return {
      id,
      media_id: media,
      media_name: `${media}.png`,
      media_kind: 'image' as const,
      status: 'completed' as const,
      progress: 100,
      output_path: `/out/${id}.png`,
      error: '',
      created_at: 1,
    };
  }

  it('relaunching an already loaded file with auto_start must run only that file', async () => {
    const current = readySnapshot([image('photo1', true), image('photo2')]);
    current.settings.task = 'upscale';
    current.settings.batch_mode = true;
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async () => ['photo1']);
    api.saveSettings.mockImplementation(async (s: UiSettings) => {
      current.settings = structuredClone(s);
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/photo1.png'], preset: null, recipe: null, auto_start: true },
      ])
      .mockResolvedValueOnce([]);
    render(App);
    await waitFor(() => expect(api.startJobs).toHaveBeenCalled(), { timeout: 3_000 });
    const input = api.startJobs.mock.calls[0] as unknown as [StartBatchInput];
    expect(input[0].media_ids).toEqual(['photo1']);
  });

  it('a launch while the first file still probes keeps the first file queued', async () => {
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async (paths: string[]) => {
      for (const path of paths) {
        const id = path.split('/').at(-1)!.replace('.png', '');
        const item = image(id, current.media.length === 0);
        if (id === 'slow') item.probe_status = 'pending';
        current.media.push(item);
      }
      return paths.map((path) =>
        path
          .split('/')
          .at(-1)!
          .replace(/\.(png|mp4)$/, ''),
      );
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockImplementation(async (s: UiSettings) => {
      current.settings = structuredClone(s);
    });
    let listener: () => void = () => {};
    api.listenForLaunchIntent.mockImplementation(async (cb: () => void) => {
      listener = cb;
      return () => undefined;
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/slow.png'], preset: null, recipe: null, auto_start: true },
      ])
      .mockResolvedValueOnce([]);
    render(App);
    await waitFor(() => expect(api.addMedia).toHaveBeenCalledTimes(1));
    await new Promise((r) => setTimeout(r, 700));
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/fast.png'], preset: null, recipe: null, auto_start: true },
      ])
      .mockResolvedValueOnce([]);
    listener();
    await new Promise((r) => setTimeout(r, 700));
    current.media.find((m) => m.id === 'slow')!.probe_status = 'ready';
    nativeMenu?.('view.refresh-hardware');
    api.refreshCapabilities.mockResolvedValue(undefined);
    await waitFor(() => expect(api.startJobs).toHaveBeenCalled(), { timeout: 3_000 });
    const ids = (api.startJobs.mock.calls[0] as unknown as [StartBatchInput])[0].media_ids;
    expect(ids.sort()).toEqual(['fast', 'slow']);
  });

  it('with two saved results the split labels the showing side with its model', async () => {
    const snapshot = pairHost(readySnapshot([image('photo', true)]));
    snapshot.jobs = [completedJob('new'), completedJob('old')];
    api.listMediaResults.mockImplementation(async (id: string) =>
      historyOf(id, [
        row('new', { model_label: 'Model NEW' }),
        row('old', { model_label: 'Model OLD' }),
      ]),
    );
    await mountWith(snapshot);
    await waitFor(() =>
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('new'),
    );
    const labels = document.querySelector('.divider-labels');
    expect(labels?.textContent ?? '').toContain('Model NEW');
  });

  it('a saved edit size above the device limit leaves Edit usable (select shows the clamp)', async () => {
    const snapshot = editSnapshot(16);
    snapshot.settings.edit_max_dimension = 1024;
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Edit$/);
    await user.type(screen.getByLabelText('What to change'), 'Add snow');
    const select = document.querySelector('#edit-size') as HTMLSelectElement | null;
    if (select) expect(select.value).toBe('512');
    expect(
      (screen.getByRole('button', { name: 'Edit selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('a failed progress listener must not break the Retry comparison button', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    api.listenVideoComparisonProgress.mockRejectedValueOnce(new Error('ipc glitch'));
    await mountWith(snapshot);
    const retry = await screen.findByRole('button', { name: 'Try again' });
    api.prepareVideoComparison.mockClear();
    retry.click();
    await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalled(), { timeout: 2_000 });
  });

  it('auto start must not start a video job whose interpolation model is missing', async () => {
    const current = readySnapshot();
    current.settings.task = 'video';
    current.settings.video_interpolation = 'x2' as never;
    current.catalog.interpolation_models.forEach((m) => (m.installed = false));
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async (paths: string[]) => {
      for (const path of paths) {
        const id = path.split('/').at(-1)!.replace('.mp4', '');
        current.media.push(video(id, current.media.length === 0));
      }
      return paths.map((path) =>
        path
          .split('/')
          .at(-1)!
          .replace(/\.(png|mp4)$/, ''),
      );
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.saveSettings.mockImplementation(async (s: UiSettings) => {
      current.settings = structuredClone(s);
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/clip.mp4'], preset: null, recipe: null, auto_start: true },
      ])
      .mockResolvedValueOnce([]);
    render(App);
    await new Promise((r) => setTimeout(r, 1200));
    expect(api.startJobs).not.toHaveBeenCalled();
  });
});

it('waits for hardware detection before automatically starting an unavailable saved device', async () => {
  const current = readySnapshot([image('photo', true)]);
  current.settings.task = 'upscale';
  current.settings.selected_model_id = current.catalog.models.find(
    (model) => model.native_scale > 1 && !model.purposes.includes('face'),
  )!.model_id;
  current.capabilities.system_ram_total = 0;
  current.capabilities.devices = current.capabilities.devices.filter(
    (device) => device.id !== current.settings.device_id,
  );
  api.bootstrap.mockResolvedValue(structuredClone(current));
  api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
  // The file is already in the list: the host names its item.
  api.addMedia.mockResolvedValue(['photo']);
  api.takeLaunchIntents
    .mockResolvedValueOnce([
      { files: ['/private/photo.png'], preset: null, recipe: null, auto_start: true },
    ])
    .mockResolvedValueOnce([]);
  render(App);
  await new Promise((resolve) => setTimeout(resolve, 700));
  expect(api.startJobs).not.toHaveBeenCalled();
  current.capabilities.system_ram_total = 16 * 1024 ** 3;
  await chooseMenuItem('view.refresh-hardware');
  await waitFor(() => expect(api.startJobs).toHaveBeenCalled());
});

it('explains why the menu cannot start when the worker is unavailable', async () => {
  const snapshot = readySnapshot([image('photo', true)]);
  snapshot.runtime.worker = 'unavailable';
  await mountWith(snapshot);
  await chooseMenuItem('file.start');
  expect(screen.getByRole('dialog', { name: 'Cannot start yet' }).textContent).toMatch(
    /engine|worker/i,
  );
});

it('asks for a task before applying a preset', async () => {
  await mountWith(readySnapshot());
  await chooseMenuItem('preset.quick');
  expect(screen.getByRole('dialog', { name: 'Choose a task' }).textContent).toContain(
    'Choose a task before applying a preset.',
  );
});

it('does not ask for a catalog model under Your own file', async () => {
  const user = await mountWith(readySnapshot([image('photo', true)]));
  await user.click(screen.getByRole('radio', { name: 'Same size' }));
  await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
  await openRestoreLibrary(user);
  await user.click(screen.getByRole('button', { name: /Your own file/ }));
  expect(
    screen.queryByText('Select a model to see what it is for and where it comes from.'),
  ).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Watch the tutorial' }));
  expect(api.openCustomModelTutorial).toHaveBeenCalledTimes(1);
});

it('saves Run at low priority, Show in menu bar and Notify via setPreference even while a job is running', async () => {
  const snapshot = readySnapshot([image('photo', true)]);
  snapshot.settings.task = 'upscale';
  const user = await mountWith(snapshot);
  // Start a job so processing settings lock.
  const running = structuredClone(snapshot);
  running.runtime.active_job_id = 'job-1';
  api.refreshSnapshot.mockResolvedValue(running);
  (api.listenForStateChange.mock.calls[0][0] as () => void)();
  await waitFor(() =>
    expect(screen.getByRole('group', { name: 'Processing settings' }).matches(':disabled')).toBe(
      true,
    ),
  );

  await chooseMenuItem('app.settings');
  const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
  await user.click(within(settingsDialog).getByRole('switch', { name: /Show LocalSR in the/ }));
  expect(api.setPreference).toHaveBeenCalledWith('show_in_menu_bar', false);
  await user.click(
    within(settingsDialog).getByRole('switch', { name: 'Notify when a file finishes' }),
  );
  expect(api.setPreference).toHaveBeenCalledWith('notify_on_finish', false);

  await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
  // A refresh sees the changed preference only once the host receives the click.
  api.setPreference.mockImplementationOnce(async () => {
    api.refreshSnapshot.mockResolvedValue({
      ...running,
      settings: { ...running.settings, low_priority: true },
    });
  });
  await user.click(within(settingsDialog).getByRole('switch', { name: 'Run at low priority' }));
  expect(api.setPreference).toHaveBeenCalledWith('low_priority', true);
  expect(api.saveSettings).not.toHaveBeenCalledWith(
    expect.objectContaining({ low_priority: true }),
  );
  await user.click(
    within(settingsDialog).getByRole('switch', { name: 'Keep the computer awake while working' }),
  );
  expect(api.setPreference).toHaveBeenCalledWith('keep_awake', false);
  await waitFor(() =>
    expect(document.querySelector('.status-bar .status-note')?.textContent).toBe('Low priority'),
  );
});

describe('first-launch setup screen', () => {
  it('shows defaults, previews live, saves everything on Done', async () => {
    const snapshot = readySnapshot();
    snapshot.settings.privacy_choice_made = false;
    const user = await mountWith(snapshot);
    const dialog = await screen.findByRole('dialog', { name: 'Welcome to LocalSR' });
    expect(
      (
        within(dialog).getByRole('switch', {
          name: 'Check for updates when LocalSR starts',
        }) as HTMLInputElement
      ).checked,
    ).toBe(true);
    await user.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await user.click(within(dialog).getByRole('radio', { name: 'Light' }));
    await user.click(within(dialog).getByRole('switch', { name: 'Colour-blind friendly colours' }));
    await user.click(within(dialog).getByRole('switch', { name: 'High contrast' }));
    expect(document.documentElement.dataset).toMatchObject({
      theme: 'light',
      palette: 'colour-blind',
      contrast: 'high',
    });
    expect(api.setPrivacyChoice).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(api.setPrivacyChoice).toHaveBeenCalledTimes(1));
    expect(api.setPrivacyChoice).toHaveBeenCalledWith({
      appearance: 'light',
      colourBlindPalette: true,
      contrast: 'high',
      checkAtLaunch: true,
      anonymousCount: false,
      crashReports: false,
      showInMenuBar: true,
      completionSound: false,
    });
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Welcome to LocalSR' })).toBeNull(),
    );
  });

  it('saves the tray choice in the atomic setup command', async () => {
    const snapshot = readySnapshot();
    snapshot.settings.privacy_choice_made = false;
    const user = await mountWith(snapshot);
    const dialog = await screen.findByRole('dialog', { name: 'Welcome to LocalSR' });
    await user.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await user.click(within(dialog).getByRole('switch', { name: /Show LocalSR in the/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() =>
      expect(api.setPrivacyChoice).toHaveBeenCalledWith(
        expect.objectContaining({ showInMenuBar: false }),
      ),
    );
    expect(api.saveSettings).not.toHaveBeenCalledWith(
      expect.objectContaining({ show_in_menu_bar: false }),
    );
  });

  it('keeps choices on page two if saving fails', async () => {
    const snapshot = readySnapshot();
    snapshot.settings.privacy_choice_made = false;
    api.setPrivacyChoice.mockRejectedValueOnce(new Error('save failed'));
    const user = await mountWith(snapshot);
    const dialog = await screen.findByRole('dialog', { name: 'Welcome to LocalSR' });
    await user.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await user.click(
      within(dialog).getByRole('switch', { name: 'Play a sound when a file finishes' }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Done' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('save failed');
    expect(
      (
        within(dialog).getByRole('switch', {
          name: 'Play a sound when a file finishes',
        }) as HTMLInputElement
      ).checked,
    ).toBe(true);
  });

  it('enables finish notifications when sound is chosen', async () => {
    const snapshot = readySnapshot();
    snapshot.settings.privacy_choice_made = false;
    snapshot.settings.notify_on_finish = false;
    const user = await mountWith(snapshot);
    const dialog = await screen.findByRole('dialog', { name: 'Welcome to LocalSR' });
    await user.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await user.click(
      within(dialog).getByRole('switch', { name: 'Play a sound when a file finishes' }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() =>
      expect(api.setPrivacyChoice).toHaveBeenCalledWith(
        expect.objectContaining({ completionSound: true }),
      ),
    );
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Welcome to LocalSR' })).toBeNull(),
    );
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    expect(
      (
        within(settingsDialog).getByRole('switch', {
          name: 'Notify when a file finishes',
        }) as HTMLInputElement
      ).checked,
    ).toBe(true);
    expect(
      (
        within(settingsDialog).getByRole('switch', {
          name: 'Play a sound with the notification',
        }) as HTMLInputElement
      ).checked,
    ).toBe(true);
  });

  it('shows only crash reports for a Store build', async () => {
    const snapshot = readySnapshot();
    snapshot.settings.privacy_choice_made = false;
    const original = api.updateStatus.getMockImplementation();
    onTestFinished(() => {
      if (original) api.updateStatus.mockImplementation(original);
    });
    api.updateStatus.mockResolvedValue({ ...(await api.updateStatus()), managed_by_store: true });
    await mountWith(snapshot);
    const dialog = await screen.findByRole('dialog', { name: 'Welcome to LocalSR' });
    expect(within(dialog).getAllByRole('switch')).toHaveLength(1);
    expect(within(dialog).getByRole('switch', { name: 'Offer to report crashes' })).toBeTruthy();
  });

  it('does not show after a choice', async () => {
    await mountWith(readySnapshot());
    expect(screen.queryByRole('dialog', { name: 'Welcome to LocalSR' })).toBeNull();
  });

  it('finishes offline without stalling and reports a failed engine instead of saying it is still starting', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.privacy_choice_made = false;
    snapshot.settings.task = 'upscale';
    Object.assign(snapshot.runtime, {
      worker: 'failed',
      status_title: 'Engine unavailable',
      status_detail: 'The inference engine could not start.',
    });
    api.checkUpdateAtLaunch.mockImplementationOnce(() => new Promise(() => undefined));
    api.bootstrap.mockResolvedValue(snapshot);
    api.refreshSnapshot.mockResolvedValue(snapshot);

    const user = userEvent.setup();
    render(App);
    const dialog = await screen.findByRole('dialog', { name: 'Welcome to LocalSR' });
    await user.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await user.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Welcome to LocalSR' })).toBeNull(),
    );

    await chooseMenuItem('file.start');
    const blocked = await screen.findByRole('dialog', { name: 'Cannot start yet' });
    expect(blocked.textContent).not.toContain('not ready yet');
    expect(blocked.textContent).toMatch(/could not start|unavailable/i);
  });
});

describe('report a problem', () => {
  it('previews diagnostics and includes them only when selected', async () => {
    api.diagnosticSummary.mockResolvedValueOnce(
      JSON.stringify({ platform: 'linux', file: '/home/alice/private.jpg' }),
    );
    const user = await mountWith(readySnapshot());
    nativeMenu?.('help.report-problem');
    const dialog = await screen.findByRole('dialog', { name: 'Report a problem' });
    expect(
      within(dialog).getByText(
        'This opens a new GitHub issue in your browser. Nothing is sent until you submit it there.',
      ),
    ).toBeTruthy();
    await user.type(within(dialog).getByLabelText('What happened?'), 'It stopped');
    await user.click(within(dialog).getByRole('button', { name: 'Open GitHub Issue' }));
    await waitFor(() => expect(api.openBugReport).toHaveBeenCalled());
    let url = new URL(api.openBugReport.mock.calls.at(-1)![0]);
    expect(url.searchParams.get('what-happened')).toBe('It stopped');
    expect(url.searchParams.get('hardware')).not.toContain('alice');
    await user.click(within(dialog).getByLabelText('Include diagnostics'));
    await user.click(within(dialog).getByRole('button', { name: 'Open GitHub Issue' }));
    url = new URL(api.openBugReport.mock.calls.at(-1)![0]);
    expect(url.searchParams.has('hardware')).toBe(false);
  });
});

it('copies long report diagnostics and tells the user to paste them', async () => {
  api.diagnosticSummary.mockResolvedValueOnce(
    JSON.stringify({ platform: 'linux', detail: 'detail '.repeat(1600) }),
  );
  const user = await mountWith(readySnapshot());
  const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
  nativeMenu?.('help.report-problem');
  const dialog = await screen.findByRole('dialog', { name: 'Report a problem' });
  await user.click(within(dialog).getByRole('button', { name: 'Open GitHub Issue' }));
  await waitFor(() => expect(writeText).toHaveBeenCalled());
  expect(
    await within(dialog).findByText('Diagnostics were copied to your clipboard; paste them here.'),
  ).toBeTruthy();
  const url = new URL(api.openBugReport.mock.calls.at(-1)![0]);
  expect(url.searchParams.get('hardware')).toBe(
    'Diagnostics were copied to your clipboard; paste them here.',
  );
});

describe('crash reports', () => {
  const sampleReport = {
    id: 'c5d9cc41-a9a8-4679-8e7f-a2ca008b9a04',
    report: {
      app_version: '0.4.0-beta',
      build_target: 'aarch64-macos',
      os: 'macos',
      os_version: '24.3.0',
      architecture: 'aarch64',
      source: 'engine',
      message: 'The inference engine ended unexpectedly',
      exit: 'signal: 11',
      limitation: 'A native host crash such as a segmentation fault may not be captured.',
    },
  };

  it('shows the crash notice when enabled, lets the user review and send, then deletes the report', async () => {
    const snap = readySnapshot();
    snap.settings.crash_reports = true;
    api.listCrashReports.mockResolvedValueOnce([sampleReport]).mockResolvedValue([]);
    const user = await mountWith(snap);

    const notice = await screen.findByRole('dialog', {
      name: 'LocalSR quit unexpectedly last time.',
    });
    await user.click(within(notice).getByRole('button', { name: 'Review report…' }));

    const reportDialog = await screen.findByRole('dialog', { name: 'Report a problem' });
    expect(
      (within(reportDialog).getByLabelText('What happened?') as HTMLTextAreaElement).value,
    ).toBe('Crash: The inference engine ended unexpectedly');
    const preview = reportDialog.querySelector('textarea[readonly]') as HTMLTextAreaElement;
    expect(preview.value).toBe(JSON.stringify(sampleReport.report, null, 2));

    await user.click(within(reportDialog).getByRole('button', { name: 'Open GitHub Issue' }));
    await waitFor(() => expect(api.openBugReport).toHaveBeenCalledTimes(1));
    expect(api.deleteCrashReport).toHaveBeenCalledWith(sampleReport.id);

    const url = new URL(api.openBugReport.mock.calls[0][0]);
    expect(url.searchParams.get('title')).toBe('Crash: The inference engine ended unexpectedly');
    expect(url.searchParams.get('operating-system')).toBe('macOS');
    expect(url.searchParams.get('hardware')).toContain('signal: 11');
  });

  it('redacts paths in the crash summary when reviewing an unredacted report', async () => {
    const snap = readySnapshot();
    snap.settings.crash_reports = true;
    api.listCrashReports.mockResolvedValueOnce([
      {
        ...sampleReport,
        report: {
          ...sampleReport.report,
          message: 'Failed while reading /Users/alice/Pictures/vacation.png',
        },
      },
    ]);
    const user = await mountWith(snap);

    const notice = await screen.findByRole('dialog', {
      name: 'LocalSR quit unexpectedly last time.',
    });
    await user.click(within(notice).getByRole('button', { name: 'Review report…' }));

    const reportDialog = await screen.findByRole('dialog', { name: 'Report a problem' });
    expect(
      (within(reportDialog).getByLabelText('What happened?') as HTMLTextAreaElement).value,
    ).toBe('Crash: Failed while reading ~/<path>');
  });

  it("Don't send deletes the report without opening an issue", async () => {
    const snap = readySnapshot();
    snap.settings.crash_reports = true;
    api.listCrashReports.mockResolvedValueOnce([sampleReport]).mockResolvedValue([]);
    const user = await mountWith(snap);

    const notice = await screen.findByRole('dialog', {
      name: 'LocalSR quit unexpectedly last time.',
    });
    await user.click(within(notice).getByRole('button', { name: "Don't send" }));
    await waitFor(() => expect(api.deleteCrashReport).toHaveBeenCalledWith(sampleReport.id));
    expect(api.openBugReport).not.toHaveBeenCalled();
    expect(
      screen.queryByRole('dialog', { name: 'LocalSR quit unexpectedly last time.' }),
    ).toBeNull();
  });

  it('does not show the crash notice when crash reports are off, but keeps stored reports in Diagnostics', async () => {
    const snap = readySnapshot();
    snap.settings.crash_reports = false;
    api.listCrashReports.mockResolvedValue([sampleReport]);
    await mountWith(snap);
    expect(
      screen.queryByRole('dialog', { name: 'LocalSR quit unexpectedly last time.' }),
    ).toBeNull();
    nativeMenu?.('view.performance');
    const dialog = await screen.findByRole('dialog', { name: 'Performance & Diagnostics' });
    expect(within(dialog).getByText('Stored crash reports: 1')).toBeTruthy();
    expect(
      within(dialog).getByText('Crash reports are off. Turn them on in Settings.'),
    ).toBeTruthy();
  });

  it('manages crash reports in Performance & Diagnostics and links to Settings when off', async () => {
    const snap = readySnapshot();
    snap.settings.crash_reports = true;
    api.listCrashReports.mockResolvedValue([sampleReport]);
    const user = await mountWith(snap);
    await screen.findByRole('dialog', {
      name: 'LocalSR quit unexpectedly last time.',
    });
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'LocalSR quit unexpectedly last time.' }),
      ).toBeNull(),
    );

    nativeMenu?.('view.performance');
    const dialog = await screen.findByRole('dialog', { name: 'Performance & Diagnostics' });
    const section = within(dialog).getByRole('region', { name: 'Crash reports' });
    expect(within(section).queryByLabelText('Offer to Report Crashes')).toBeNull();
    expect(within(section).getByText('Stored crash reports: 1')).toBeTruthy();

    api.listCrashReports.mockResolvedValueOnce([]).mockResolvedValue([]);
    await user.click(within(section).getByRole('button', { name: 'Delete all' }));
    await waitFor(() => expect(api.deleteAllCrashReports).toHaveBeenCalledTimes(1));
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Performance & Diagnostics' })).toBeNull(),
    );

    // Toggle crash reports off in Settings -> Privacy & updates, then re-open Diagnostics.
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Privacy & updates' }));
    await user.click(
      within(settingsDialog).getByRole('switch', { name: 'Offer to report crashes' }),
    );
    await waitFor(() => expect(api.setPreference).toHaveBeenCalledWith('crash_reports', false));
    await user.click(within(settingsDialog).getByRole('button', { name: 'Done' }));

    nativeMenu?.('view.performance');
    const offDialog = await screen.findByRole('dialog', { name: 'Performance & Diagnostics' });
    expect(
      within(offDialog).getByText('Crash reports are off. Turn them on in Settings.'),
    ).toBeTruthy();
    await user.click(within(offDialog).getByRole('button', { name: 'Open Settings' }));
    const reopened = await screen.findByRole('dialog', { name: 'Settings' });
    expect(
      within(reopened)
        .getByRole('tab', { name: 'Privacy & updates' })
        .getAttribute('aria-selected'),
    ).toBe('true');
  });

  it('toggles Audio noise with help tip, downloads DeepFilterNet3 on start, disables when silent, and saves in recipes', async () => {
    const media = { ...video('clip', true), has_audio: true };
    const snap = readySnapshot([media]);
    snap.settings.task = 'video';
    snap.settings.selected_model_id = 'span_photo_x4';
    const df3 = snap.catalog.audio_models?.[0];
    if (df3) df3.installed = false;
    const dpdf = snap.catalog.audio_models?.find((m) => m.model_id === 'dpdfnet8_48khz_hr');
    if (dpdf) dpdf.installed = false;
    const upscaler = snap.catalog.models.find((m) => m.model_id === 'span_photo_x4');
    if (upscaler) upscaler.installed = true;

    const user = await mountWith(snap);
    const audioRow = () => document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
    const toggle = within(audioRow()).getByRole('checkbox', {
      name: 'Audio noise',
    }) as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    expect(toggle.disabled).toBe(false);
    expect(within(audioRow()).queryByRole('button', { name: /^Audio noise options/ })).toBeNull();

    await user.click(within(audioRow()).getByRole('button', { name: 'About Audio noise' }));
    expect(
      await screen.findByText(/Removes background hum, wind, and hiss from speech/i),
    ).toBeTruthy();

    await user.click(toggle);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ video_clean_audio: true }),
      ),
    );
    expect(
      within(audioRow()).getByRole('button', { name: /^Audio noise options/ }).textContent,
    ).toContain('DeepFilterNet3');
    const audioGroup = screen.getByRole('radiogroup', { name: 'Audio model' });
    expect(within(audioGroup).getByText('Speech noise removal')).toBeTruthy();
    await user.click(document.querySelector('.foot-plan') as HTMLButtonElement);
    const planGroup = screen.getByRole('group', { name: 'Advanced settings' });
    expect(
      within(within(planGroup).getByRole('list', { name: 'Stages' })).getByText('DeepFilterNet3'),
    ).toBeTruthy();
    await user.keyboard('{Escape}');

    // Switching the radio to DPDFNet saves video_audio_model, updates summary & stages.
    await user.click(within(audioGroup).getByRole('radio', { name: /DPDFNet/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ video_audio_model: 'dpdfnet8_48khz_hr' }),
      ),
    );
    expect(within(audioGroup).getByText('Stronger speech noise removal')).toBeTruthy();
    await user.click(document.querySelector('.foot-plan') as HTMLButtonElement);
    const planGroup2 = screen.getByRole('group', { name: 'Advanced settings' });
    expect(
      within(within(planGroup2).getByRole('list', { name: 'Stages' })).getByText('DPDFNet'),
    ).toBeTruthy();

    // Save as recipe preserves video_clean_audio and video_audio_model.
    const toggledSnap = structuredClone(snap);
    toggledSnap.settings.video_clean_audio = true;
    toggledSnap.settings.video_audio_model = 'dpdfnet8_48khz_hr';
    api.refreshSnapshot.mockResolvedValue(toggledSnap);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByPlaceholderText('Name this setup'), 'Clean Speech');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(api.saveRecipe).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Clean Speech',
          video_clean_audio: true,
          video_audio_model: 'dpdfnet8_48khz_hr',
        }),
      ),
    );

    // Download on first use and start when clicking Download & start.
    const nextSnap = structuredClone(toggledSnap);
    const nextDpdf = nextSnap.catalog.audio_models?.find((m) => m.model_id === 'dpdfnet8_48khz_hr');
    if (nextDpdf) nextDpdf.installed = true;
    api.refreshSnapshot.mockResolvedValue(nextSnap);
    await user.click(screen.getByRole('button', { name: /Download .* start video/i }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith('dpdfnet8_48khz_hr', false));
    await waitFor(() =>
      expect(api.startJobs).toHaveBeenCalledWith(
        expect.objectContaining({
          task: 'video',
          video_clean_audio: true,
          video_audio_model: 'dpdfnet8_48khz_hr',
        }),
      ),
    );

    // Open Model Library -> Audio tab lists both models with their licences.
    nativeMenu?.('view.models');
    const dialog = await screen.findByRole('dialog', { name: 'Model library' });
    await user.click(within(dialog).getByRole('button', { name: /^Audio/ }));
    expect(within(dialog).getByRole('heading', { name: 'DeepFilterNet3' })).toBeTruthy();
    expect(within(dialog).getByText('MIT OR Apache-2.0')).toBeTruthy();
    expect(within(dialog).getByText('Apache-2.0')).toBeTruthy();
    expect(within(dialog).getByText(/about 100 MB/i)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'MIT OR Apache-2.0 ↗' }));
    expect(api.openModelLicense).toHaveBeenCalledWith('deepfilternet3');
    await user.click(within(dialog).getByRole('button', { name: /^DPDFNet\b/ }));
    expect(within(dialog).getByRole('heading', { name: 'DPDFNet' })).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Apache-2.0 ↗' }));
    expect(api.openModelLicense).toHaveBeenCalledWith('dpdfnet8_48khz_hr');
    await user.click(within(dialog).getByRole('button', { name: 'Close model library' }));

    // Video without audio disables Audio noise with its value text.
    const silentSnap = readySnapshot([{ ...video('silent', true), has_audio: false }]);
    silentSnap.settings.task = 'video';
    silentSnap.settings.video_clean_audio = true;
    cleanup();
    await mountWith(silentSnap);
    const silentRow = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
    const silentToggle = within(silentRow).getByRole('checkbox', {
      name: 'Audio noise',
    }) as HTMLInputElement;
    expect(silentToggle.disabled).toBe(true);
    expect(silentToggle.checked).toBe(false);
    expect(within(silentRow).getByText('No audio track')).toBeTruthy();
  });
});

describe('Concurrent model downloads in the Model Library', () => {
  it('runs multiple downloads with per-model progress, cancel, queue state, and isolated errors', async () => {
    const snapshot = readySnapshot();
    const ids = ['span_photo_x4', 'realplksr_nomoswebphoto_x4', 'swinir_m_real_x4_gan', 'hat_s_x4'];
    for (const model of snapshot.catalog.models) {
      if (ids.includes(model.model_id)) {
        model.installed = false;
        model.terms_acceptance_required = false;
      }
    }
    const pending = new Map<string, { resolve: () => void; reject: (error: Error) => void }>();
    api.downloadModel.mockImplementation(
      (id: string) =>
        new Promise<undefined>((resolve, reject) => {
          pending.set(id, { resolve: () => resolve(undefined), reject });
        }),
    );
    let hostSnapshot = structuredClone(snapshot);
    const user = await mountWith(snapshot);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(hostSnapshot));
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const sendWorker = (message: WorkerEnvelope) => {
      hostSnapshot = applyWorkerEnvelope(hostSnapshot, message);
      emitWorker(message);
    };
    api.cancelDownload.mockImplementation(async (id: string) => {
      sendWorker({ type: 'download-cancelled', data: { model_id: id } });
      pending.get(id)?.reject(new Error('download cancelled'));
      pending.delete(id);
      return undefined;
    });
    await chooseMenuItem('view.models');
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(dialog).getByRole('button', { name: /^Upscale photos/ }));

    const clickRowAndDownload = async (rowPattern: RegExp) => {
      await user.click(within(dialog).getByRole('button', { name: rowPattern }));
      const button = within(dialog).getByRole('button', { name: /^Download / });
      expect(button.hasAttribute('disabled')).toBe(false);
      expect(button.getAttribute('aria-disabled')).not.toBe('true');
      await user.click(button);
    };

    await clickRowAndDownload(/SPAN ×4/);
    sendWorker({ type: 'download-started', data: { model_id: 'span_photo_x4', total_bytes: 100 } });
    sendWorker({
      type: 'download-progress',
      data: { model_id: 'span_photo_x4', downloaded_bytes: 40, total_bytes: 100, progress: 40 },
    });

    await clickRowAndDownload(/RealPLKSR ×4 NomosWebPhoto/);
    sendWorker({
      type: 'download-started',
      data: { model_id: 'realplksr_nomoswebphoto_x4', total_bytes: 100 },
    });
    sendWorker({
      type: 'download-progress',
      data: {
        model_id: 'realplksr_nomoswebphoto_x4',
        downloaded_bytes: 75,
        total_bytes: 100,
        progress: 75,
      },
    });

    await clickRowAndDownload(/SwinIR ×4 Real/);
    sendWorker({
      type: 'download-started',
      data: { model_id: 'swinir_m_real_x4_gan', total_bytes: 100 },
    });

    await clickRowAndDownload(/HAT-S ×4/);
    sendWorker({ type: 'download-queued', data: { model_id: 'hat_s_x4', total_bytes: 100 } });

    expect(api.downloadModel).toHaveBeenCalledTimes(4);

    const downloadsPanel = () => within(dialog).getByRole('region', { name: 'Model downloads' });
    await waitFor(() =>
      expect(downloadsPanel().textContent).toContain('Downloads · 3 active · 1 waiting'),
    );
    expect(within(downloadsPanel()).getByText('40 of 100 B')).toBeTruthy();
    expect(within(downloadsPanel()).getByText('75 of 100 B')).toBeTruthy();
    expect(within(downloadsPanel()).queryByText('40%')).toBeNull();
    expect(within(downloadsPanel()).getByText(/Waiting/)).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: 'Waiting in queue · Cancel' })).toBeNull();
    expect(within(dialog).getAllByRole('button', { name: /Cancel/ })).toHaveLength(4);
    const detail = within(dialog).getByLabelText('Model details');
    const waitingDetailBtn = within(detail).getByRole('button', {
      name: 'Waiting…',
    }) as HTMLButtonElement;
    expect(waitingDetailBtn.disabled).toBe(true);
    const listRegion = within(dialog).getByRole('region', { name: 'Models' });
    expect(within(listRegion).getByRole('button', { name: /SPAN ×4/ }).textContent).toContain(
      'Downloading',
    );
    expect(within(listRegion).getByRole('button', { name: /SPAN ×4/ }).textContent).not.toContain(
      '40%',
    );

    await user.click(within(listRegion).getByRole('button', { name: /SPAN ×4/ }));
    const downloadingDetailBtn = within(detail).getByRole('button', {
      name: 'Downloading…',
    }) as HTMLButtonElement;
    expect(downloadingDetailBtn.disabled).toBe(true);

    // Cancel one active download while others keep running.
    await user.click(within(downloadsPanel()).getByRole('button', { name: /Cancel .*SwinIR/ }));
    expect(api.cancelDownload).toHaveBeenCalledWith('swinir_m_real_x4_gan');
    await waitFor(() => expect(within(downloadsPanel()).queryByText(/SwinIR/)).toBeNull());
    // No failure modal or error banner when cancelled intentionally.
    expect(within(dialog).queryByRole('alert')).toBeNull();
    expect(within(downloadsPanel()).getByText('40 of 100 B')).toBeTruthy();
    expect(within(downloadsPanel()).getByText('75 of 100 B')).toBeTruthy();

    // Fail one download: shows its own inline error without blocking others with a modal.
    sendWorker({
      type: 'download-failed',
      data: {
        model_id: 'realplksr_nomoswebphoto_x4',
        error_message: 'download checksum mismatch',
        reason: 'damaged',
        downloaded_bytes: 0,
        total_bytes: 100,
      },
    });
    pending.get('realplksr_nomoswebphoto_x4')?.reject(new Error('download checksum mismatch'));
    const alert = await within(downloadsPanel()).findByRole('alert');
    expect(alert.textContent).toContain(
      'Arrived damaged and was removed. Start again to download it once more.',
    );
    expect(
      within(alert).getByRole('button', { name: 'Try RealPLKSR ×4 NomosWebPhoto again' }),
    ).toBeTruthy();
    expect(screen.queryByRole('dialog', { name: 'Download failed' })).toBeNull();
    // Dismiss error cleanly.
    await user.click(within(alert).getByRole('button', { name: /Dismiss/ }));
    expect(within(downloadsPanel()).queryByRole('alert')).toBeNull();

    // Clean up remaining pending downloads.
    sendWorker({ type: 'download-completed', data: { model_id: 'span_photo_x4' } });
    pending.get('span_photo_x4')?.resolve();
    sendWorker({ type: 'download-completed', data: { model_id: 'hat_s_x4' } });
    pending.get('hat_s_x4')?.resolve();
  });

  it('shows the plain failure sentence in the library tray and retries with the first licence answer', async () => {
    const snapshot = readySnapshot();
    snapshot.catalog = structuredClone(snapshot.catalog);
    const hat = snapshot.catalog.models.find((model) => model.model_id === 'hat_s_x4')!;
    hat.installed = false;
    hat.terms_acceptance_required = true;
    let rejectFirst!: (error: Error) => void;
    api.downloadModel
      .mockImplementationOnce(
        () =>
          new Promise<undefined>((_resolve, reject) => {
            rejectFirst = reject;
          }),
      )
      .mockImplementationOnce(async () => undefined);

    const user = await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    await chooseMenuItem('view.models');
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(dialog).getByRole('button', { name: /^Upscale photos/ }));
    await user.click(within(dialog).getByRole('button', { name: /HAT-S ×4/ }));
    await user.click(within(dialog).getByRole('checkbox', { name: /reviewed.*license/i }));
    await user.click(within(dialog).getByRole('button', { name: /^Download / }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith('hat_s_x4', true));

    emitWorker({
      type: 'download-failed',
      data: {
        model_id: 'hat_s_x4',
        error_message: 'timeout',
        reason: 'offline',
        downloaded_bytes: 20_000_000,
        total_bytes: 64_000_000,
      },
    });
    rejectFirst(new Error('timeout'));

    const panel = await within(dialog).findByRole('region', { name: 'Model downloads' });
    const alert = await within(panel).findByRole('alert');
    expect(alert.querySelector('.library-download-error')?.textContent?.trim()).toBe(
      'No connection to the model server. Kept at 20 of 64 MB.',
    );

    // Selecting another row clears local termsAccepted; Try again still sends true from the first call.
    await user.click(within(dialog).getByRole('button', { name: /SPAN ×4/ }));
    await user.click(within(alert).getByRole('button', { name: 'Try HAT-S ×4 again' }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledTimes(2));
    expect(api.downloadModel).toHaveBeenLastCalledWith('hat_s_x4', true);
  });

  it('keeps an earlier download failure visible in the status bar when a queued download starts next', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    for (const model of snapshot.catalog.models) {
      if (['span_photo_x4', 'hat_s_x4'].includes(model.model_id)) {
        model.installed = false;
        model.terms_acceptance_required = false;
      }
    }
    const pending = new Map<string, { resolve: () => void; reject: (error: Error) => void }>();
    api.downloadModel.mockImplementation(
      (id: string) =>
        new Promise<undefined>((resolve, reject) => {
          pending.set(id, { resolve: () => resolve(undefined), reject });
        }),
    );
    let hostSnapshot = structuredClone(snapshot);
    const user = await mountWith(snapshot);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(hostSnapshot));
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const sendWorker = (message: WorkerEnvelope) => {
      hostSnapshot = applyWorkerEnvelope(hostSnapshot, message);
      emitWorker(message);
    };

    await chooseMenuItem('view.models');
    const dialog = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(dialog).getByRole('button', { name: /^Upscale photos/ }));
    await user.click(within(dialog).getByRole('button', { name: /SPAN ×4/ }));
    await user.click(within(dialog).getByRole('button', { name: /^Download / }));
    sendWorker({ type: 'download-started', data: { model_id: 'span_photo_x4', total_bytes: 100 } });

    await user.click(within(dialog).getByRole('button', { name: /HAT-S ×4/ }));
    await user.click(within(dialog).getByRole('button', { name: /^Download / }));
    sendWorker({ type: 'download-queued', data: { model_id: 'hat_s_x4', total_bytes: 100 } });
    await user.click(within(dialog).getByRole('button', { name: 'Close model library' }));

    // First download fails, immediately freeing the slot so the queued second download starts.
    sendWorker({
      type: 'download-failed',
      data: {
        model_id: 'span_photo_x4',
        error_message: 'SPAN ×4: download checksum mismatch',
        reason: 'damaged',
        downloaded_bytes: 0,
        total_bytes: 100,
      },
    });
    pending.get('span_photo_x4')?.reject(new Error('SPAN ×4: download checksum mismatch'));
    await Promise.resolve();
    await Promise.resolve();
    sendWorker({ type: 'download-started', data: { model_id: 'hat_s_x4', total_bytes: 100 } });

    // Once the second download finishes, the first download's failure must still be shown!
    hostSnapshot.catalog.models.find((m) => m.model_id === 'hat_s_x4')!.installed = true;
    sendWorker({ type: 'download-completed', data: { model_id: 'hat_s_x4' } });
    pending.get('hat_s_x4')?.resolve();

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toContain(
        'Download failed',
      ),
    );
  });

  it('joins an in-flight library download when Suggest asks for the same model instead of cancelling it', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features = [...snapshot.engine!.features, 'diagnosis'];
    snapshot.settings.task = 'upscale';
    snapshot.settings.suggestions = true;
    const diag = snapshot.catalog.models.find((m) => m.model_id === 'localsr_diagnosis_v2')!;
    diag.installed = false;
    diag.terms_acceptance_required = false;
    snapshot.runtime.autopilot = {
      plan_id: 'plan-diag-1',
      media_id: 'photo',
      quality: 'best',
      data_version: 'v',
      measured: true,
      check: 'model_missing',
      findings: [],
      regions: [],
      state: 'none',
      reason: { code: 'model_missing', args: { model_id: 'localsr_diagnosis_v2' } },
      notes: [],
      added_cost: 0,
      download_bytes: diag.size_bytes,
    };

    let finishDiag!: () => void;
    api.downloadModel.mockImplementation(
      () =>
        new Promise<undefined>((resolve) => {
          finishDiag = () => resolve(undefined);
        }),
    );
    let hostSnapshot = structuredClone(snapshot);
    const user = await mountWith(snapshot);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(hostSnapshot));
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const sendWorker = (message: WorkerEnvelope) => {
      hostSnapshot = applyWorkerEnvelope(hostSnapshot, message);
      emitWorker(message);
    };

    // Start downloading localsr_diagnosis_v2 via Suggest #1, then click Suggest again while active
    // (equivalent to library + Suggest or two clicks requesting the same model).
    await user.click(screen.getByRole('button', { name: 'Suggest' }));
    await waitFor(() =>
      expect(api.downloadModel).toHaveBeenCalledWith('localsr_diagnosis_v2', false),
    );
    sendWorker({
      type: 'download-started',
      data: { model_id: 'localsr_diagnosis_v2', total_bytes: diag.size_bytes },
    });

    await user.click(screen.getByRole('button', { name: 'Suggest' }));
    expect(api.cancelDownload).not.toHaveBeenCalled();
    expect(api.downloadModel).toHaveBeenCalledTimes(1);

    // Completing the shared download triggers autopilotCheck cleanly.
    hostSnapshot.catalog.models.find((m) => m.model_id === 'localsr_diagnosis_v2')!.installed =
      true;
    hostSnapshot.runtime.autopilot = {
      ...hostSnapshot.runtime.autopilot!,
      check: 'not_checked',
    };
    sendWorker({ type: 'download-completed', data: { model_id: 'localsr_diagnosis_v2' } });
    finishDiag();

    await waitFor(() => expect(api.requestDiagnosis).toHaveBeenCalledWith('photo'));
  });

  it('does not offer Edit when downloaded until required model terms are accepted', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'edit',
      edit_model_id: 'flux3_image_klein_q4_k_m',
      edit_speed: 'full',
    });
    snapshot.engine!.features = [...snapshot.engine!.features, 'image_edit'];
    snapshot.edit.runtime_path = '/tmp/sd-cli';
    const flux3 = snapshot.edit.models.find((m) => m.model_id === 'flux3_image_klein_q4_k_m')!;
    flux3.installed = false;
    flux3.terms_acceptance_required = true;
    snapshot.runtime.downloads = [
      {
        model_id: 'flux3_image_klein_q4_k_m',
        status: 'downloading',
        progress: 25,
        downloaded_bytes: 1_000_000_000,
        total_bytes: flux3.total_size_bytes,
      },
    ];

    const user = await mountWith(snapshot);
    const promptBox = screen.getByRole('textbox', { name: /instruction|what to change|prompt/i });
    await user.type(promptBox, 'Make the sky dramatic');

    // Terms are not accepted yet: Edit when downloaded must NOT be offered!
    expect(screen.queryByRole('button', { name: 'Edit when downloaded' })).toBeNull();

    // Accept the model license in the Edit panel: now Edit when downloaded becomes available.
    await user.click(screen.getByRole('checkbox', { name: /reviewed.*license/i }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Edit when downloaded' })).toBeTruthy(),
    );
  });

  it('clears cancelledDownloads after cancelling Start preparation so a later download-failed event is shown', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'quick';
    snapshot.settings.selected_model_id = 'localsr_quick_x4_v1';
    snapshot.catalog.models.find((m) => m.model_id === 'localsr_quick_x4_v1')!.installed = false;

    const pending = new Map<string, { resolve: () => void; reject: (err: Error) => void }>();
    api.downloadModel.mockImplementation(
      (id: string) =>
        new Promise<undefined>((resolve, reject) => {
          pending.set(id, { resolve: () => resolve(undefined), reject });
        }),
    );
    api.cancelDownload.mockImplementation(async (id: string) => {
      pending.get(id)?.reject(new Error('download cancelled'));
      return undefined;
    });
    const user = await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    await user.click(screen.getByRole('button', { name: /^Download .*then upscale$/ }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole('button', { name: 'Cancel download' }));
    await waitFor(() => expect(api.cancelDownload).toHaveBeenCalledWith('localsr_quick_x4_v1'));
    await screen.findByRole('button', { name: /^Download .*then upscale$/ });

    // A later download of the same model fails: its download-failed worker event must NOT be
    // swallowed by a stale entry left in cancelledDownloads!
    emitWorker({
      type: 'download-failed',
      data: {
        model_id: 'localsr_quick_x4_v1',
        error_message: 'LocalSR Photo S: download checksum mismatch',
        reason: 'damaged',
        downloaded_bytes: 0,
        total_bytes: 2_479_984,
      },
    });
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toContain(
        'Download failed',
      ),
    );
  });
});

describe('video Same size, Fix, and Output resolution', () => {
  const lastSaved = (): UiSettings => api.saveSettings.mock.calls.at(-1)![0] as UiSettings;

  it('switches a selected video to Same size without auto-ticking Noise, saves a recipe, and starts jobs', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.catalog.models.forEach((m) => (m.installed = true));
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
    });
    const persisted = structuredClone(snapshot);
    const user = await mountWith(snapshot);
    // Mirror the real host: saved settings survive addRecipe's refresh().
    api.saveSettings.mockImplementation(async (next: UiSettings) => {
      persisted.settings = structuredClone(next);
    });
    api.refreshSnapshot.mockImplementation(async () => structuredClone(persisted));

    // Switch video to Same size: nothing ticks itself.
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'video',
        video_task: 'denoise',
        fixes: [],
        selected_model_id: '',
      }),
    );

    // Tick Noise, then Compression (prefix fix) before Noise (primary restore).
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Compression' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'video',
        video_task: 'denoise',
        fixes: ['jpeg', 'noise'],
      }),
    );

    // Save recipe as a video same-size recipe.
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Video Restore Fix');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    const savedRecipe = api.saveRecipe.mock.calls.at(-1)![0] as Recipe;
    expect(savedRecipe).toMatchObject({
      name: 'Video Restore Fix',
      task: 'video',
      video_task: 'denoise',
      output_scale: 1,
      fixes: ['jpeg', 'noise'],
    });
    expect(savedRecipe.stages).toHaveLength(2);
    expect(savedRecipe.stages![0]).toMatchObject({
      kind: 'deblock',
      fix: 'jpeg',
    });
    expect(savedRecipe.stages![1]).toMatchObject({
      kind: 'restore',
      fix: 'noise',
    });

    // Start selected video with Same size + prefix fix.
    await user.click(screen.getByRole('button', { name: 'Start selected video' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs.mock.calls.at(-1)![0]).toMatchObject({
      task: 'video',
      video_task: 'denoise',
      fix_stages: [
        expect.objectContaining({ fix: 'jpeg' }),
        expect.objectContaining({ fix: 'noise' }),
      ],
    });
  });

  it('removes Output scale from Advanced and runs video Same size options-only without a chip', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.catalog.models.forEach((m) => (m.installed = true));
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
      video_clean_audio: false,
      deflicker: false,
      video_interpolation: 'off',
    });
    const user = await mountWith(snapshot);

    // The inline Advanced section is gone for video, and Output scale is not offered.
    expect(
      within(screen.getByRole('group', { name: 'Processing settings' })).queryByRole('button', {
        name: /^Advanced/,
      }),
    ).toBeNull();
    expect(screen.queryByLabelText('Output scale')).toBeNull();

    // Switch to Same size with nothing ticked: Noise stays off, Start disabled with video note.
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'video',
        video_task: 'denoise',
        fixes: [],
        selected_model_id: '',
      }),
    );
    expect((screen.getByRole('checkbox', { name: 'Noise' }) as HTMLInputElement).checked).toBe(
      false,
    );
    expect(
      screen.getByText(
        'Nothing to run. Pick what to fix, or turn on De-flicker, Frame rate or Clean up audio.',
      ),
    ).toBeTruthy();
    const startBtn = screen.getByRole('button', {
      name: 'Start selected video',
    }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(true);
    await openGreen2Advanced(user);
    expect(screen.queryByRole('list', { name: 'Stages' })?.textContent?.trim()).toBe('');
    await user.keyboard('{Escape}');

    // Turning on De-flicker enables Start with no restore model.
    await user.click(screen.getByRole('checkbox', { name: 'De-flicker' }));
    await waitFor(() => expect(startBtn.disabled).toBe(false));
    await user.click(startBtn);
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs.mock.calls.at(-1)![0]).toMatchObject({
      task: 'video',
      video_task: 'denoise',
      model_id: '',
      fix_stages: [],
      deflicker: true,
    });
  });

  it('migrates saved Upscale 1×, no-chip denoise states on load, and keeps Fix/Size tips and order', async () => {
    // 1) Saved photo Upscale 1× loads as Same size with the same fixes and last fix as model.
    const photo1x = readySnapshot([image('photo', true)]);
    Object.assign(photo1x.settings, {
      task: 'upscale',
      output_scale: 1,
      selected_model_id: 'span_photo_x4',
      fixes: ['blur', 'faces'],
      fix_stages: [{ fix: 'blur', model_id: 'nafnet_gopro_deblur' }],
    });
    const user1 = await mountWith(photo1x);
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'denoise',
        output_scale: 1,
        selected_model_id: 'nafnet_gopro_deblur',
        fixes: ['blur'],
      }),
    );
    expect(screen.getByRole('radio', { name: 'Same size' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    const sameSizeFixes = Array.from(cleanUpGroup().querySelectorAll('.fix-name')).map((el) =>
      el.textContent?.trim(),
    );
    expect(sameSizeFixes).toEqual(['Blur', 'JPEG artifacts', 'Noise', 'Colour']);
    await user1.click(screen.getByRole('button', { name: 'About Clean up' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Tick what is wrong with the photo so each fix runs at the original size before enlarging. Click a ticked row to change its model, strength, or painted area, and reorder fixes under Advanced settings.',
    );

    // Enlarging uses the same Clean up rows.
    await user1.click(screen.getByRole('radio', { name: '4×' }));
    const upscaleFixes = Array.from(cleanUpGroup().querySelectorAll('.fix-name')).map((el) =>
      el.textContent?.trim(),
    );
    expect(upscaleFixes).toEqual(['Blur', 'JPEG artifacts', 'Noise', 'Colour']);
    await user1.click(screen.getByRole('button', { name: 'About Size' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Same keeps the pixel size and runs only your ticked tools. 2× to 4× enlarges after clean-up, where the model runs at its native 4× scale and resizes smaller choices down. Custom sets an exact pixel edge or a print sheet size with PPI, fitting the photo without cropping.',
    );
    cleanup();

    // 2) Saved video Upscale 1× loads as video Same size, and recipes at 1× display "same size" / "video · same size".
    const video1x = readySnapshot([video('clip', true)]);
    Object.assign(video1x.settings, {
      task: 'video',
      video_task: 'upscale',
      output_scale: 1,
      selected_model_id: 'span_photo_x4',
      fixes: ['jpeg'],
      fix_stages: [{ fix: 'jpeg', model_id: 'fbcnn_color' }],
    });
    video1x.recipes = [
      {
        id: 'old-photo-1x',
        name: 'Old photo 1x',
        task: 'upscale',
        model_id: 'span_photo_x4',
        output_scale: 1,
        tile_size: 256,
        halo: 16,
        precision: 'fp32',
        safe_memory: true,
        fixes: ['blur'],
        stages: [
          { kind: 'restore', model_id: 'nafnet_gopro_deblur', fix: 'blur' },
          { kind: 'upscale', model_id: 'span_photo_x4' },
        ],
      },
      {
        id: 'old-vid-1x',
        name: 'Old video 1x',
        task: 'video',
        video_task: 'upscale',
        model_id: 'span_photo_x4',
        output_scale: 1,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: true,
        fixes: ['jpeg'],
        stages: [
          { kind: 'deblock', model_id: 'fbcnn_color', fix: 'jpeg' },
          { kind: 'video', model_id: 'span_photo_x4' },
        ],
      },
    ];
    const user2 = await mountWith(video1x);
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'video',
        video_task: 'denoise',
        output_scale: 1,
        selected_model_id: 'fbcnn_color',
        fixes: ['jpeg'],
      }),
    );
    await user2.click(screen.getByRole('button', { name: 'Recipes' }));
    const oldPhotoBtn = screen.getByRole('button', { name: /^Old photo 1x/ });
    expect(oldPhotoBtn.textContent).toContain('Blur');
    expect(oldPhotoBtn.textContent).not.toContain('1×');
    expect(oldPhotoBtn.textContent).not.toContain('FP32');
    const oldVidBtn = screen.getByRole('button', { name: /^Old video 1x/ });
    expect(oldVidBtn.textContent).toContain('Compression');
    expect(oldVidBtn.textContent).not.toContain('1×');
    expect(oldVidBtn.textContent).not.toContain('FP16');
    expect(oldVidBtn.getAttribute('aria-pressed')).toBe('false');
    await user2.click(oldVidBtn);
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull());
    await user2.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(screen.getByRole('button', { name: /^Old video 1x/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    await user2.click(screen.getByRole('button', { name: 'About Size' }));
    expect(screen.getByRole('tooltip').textContent).toContain(
      'Same keeps the resolution and runs only your ticked tools.',
    );
    cleanup();

    // 3) Saved no-chip video denoise gets the chip its model fits, else Noise.
    const noChipVideo = readySnapshot([video('clip', true)]);
    Object.assign(noChipVideo.settings, {
      task: 'video',
      video_task: 'denoise',
      output_scale: 1,
      selected_model_id: 'fbcnn_color',
      fixes: [],
      fix_stages: [],
    });
    await mountWith(noChipVideo);
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'video',
        video_task: 'denoise',
        selected_model_id: 'fbcnn_color',
        fixes: ['jpeg'],
        fix_stages: [{ fix: 'jpeg', model_id: 'fbcnn_color' }],
      }),
    );
  });
});

describe('Model folder and Windows CPU GPU download notice', () => {
  it('starts a ready launch after a model folder move finishes', async () => {
    const current = readySnapshot();
    current.settings.task = 'upscale';
    current.settings.selected_model_id = current.catalog.models.find(
      (model) => model.native_scale > 1 && !model.purposes.includes('face'),
    )!.model_id;
    let listener: () => void = () => {};
    api.listenForLaunchIntent.mockImplementation(async (cb) => {
      listener = cb;
      return () => undefined;
    });
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementation(async () => {
      current.media.push(image('photo', true));
      return ['photo'];
    });
    api.selectMedia.mockImplementation(async (id) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.chooseModelDirectory.mockResolvedValueOnce('/Volumes/SSD/models');
    let finishMove: () => void = () => {};
    api.setModelDirectory.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          finishMove = resolve;
        }),
    );
    const user = await mountWith(current);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Storage' }));
    await user.click(within(settingsDialog).getByRole('button', { name: /^Model folder / }));
    await waitFor(() => expect(api.setModelDirectory).toHaveBeenCalled());
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/photo.png'], preset: null, recipe: null, auto_start: true },
      ])
      .mockResolvedValueOnce([]);
    listener();
    await waitFor(() => expect(api.addMedia).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(api.startJobs).not.toHaveBeenCalled();
    finishMove();
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1), { timeout: 3000 });
  });

  it('chooses and resets the model folder from Settings', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.default_model_directory = '/Users/demo/Library/Application Support/LocalSR/models';
    const moved = structuredClone(snapshot);
    moved.settings.model_directory = '/Volumes/SSD/models';

    const user = await mountWith(snapshot);
    api.chooseModelDirectory.mockResolvedValueOnce('/Volumes/SSD/models');
    api.refreshSnapshot.mockResolvedValueOnce(moved).mockResolvedValueOnce(snapshot);

    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Storage' }));

    await user.click(within(settingsDialog).getByRole('button', { name: /^Model folder / }));
    await waitFor(() => expect(api.setModelDirectory).toHaveBeenCalledWith('/Volumes/SSD/models'));
    expect(await within(settingsDialog).findByText('/Volumes/SSD/models')).toBeTruthy();

    await user.click(within(settingsDialog).getByRole('button', { name: 'Reset to default' }));
    await waitFor(() => expect(api.resetModelDirectory).toHaveBeenCalledTimes(1));
    expect(
      await within(settingsDialog).findByText(
        '/Users/demo/Library/Application Support/LocalSR/models',
      ),
    ).toBeTruthy();
  });

  it('shows the missing-folder message once with two buttons and recovery actions in Model library', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'quick';
    snapshot.settings.selected_model_id = 'span_photo_x4';
    snapshot.settings.model_directory = '/Volumes/Unplugged/models';
    snapshot.model_directory_missing = true;

    const user = await mountWith(snapshot);

    // Shown once in the panel body, even after opening the Output sheet.
    await openOutputSheet(user);
    const alerts = screen.getAllByRole('alert', { name: 'Model folder unavailable' });
    expect(alerts).toHaveLength(1);
    expect(alerts[0].textContent?.replace(/\s+/g, ' ')).toContain(
      'Model folder not found: /Volumes/Unplugged/models. Reconnect the drive or choose another folder.',
    );
    const chooseBtn = within(alerts[0]).getByRole('button', { name: 'Choose folder…' });
    const defaultBtn = within(alerts[0]).getByRole('button', { name: 'Use default folder' });
    expect(chooseBtn.classList.contains('button')).toBe(true);
    expect(defaultBtn.classList.contains('button')).toBe(true);

    await chooseMenuItem('view.models');
    const dialog = await screen.findByRole('dialog', { name: 'Model library' });
    const libraryAlert = within(dialog).getByRole('alert', { name: 'Model folder unavailable' });
    expect(libraryAlert.textContent).toContain('Reconnect the drive');
    await within(libraryAlert).getByRole('button', { name: 'Reset to default' }).click();
    await waitFor(() => expect(api.resetModelDirectory).toHaveBeenCalledTimes(1));
  });

  it('shows moving progress inside the card, prevents closing Settings, and disables Upscale selected', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'quick';
    snapshot.settings.selected_model_id = 'span_photo_x4';
    snapshot.default_model_directory = '/Users/demo/Library/Application Support/LocalSR/models';

    let moveHandler:
      | ((p: {
          moved_bytes: number;
          total_bytes: number;
          moved_files: number;
          total_files: number;
          progress: number;
          current_file: string;
        }) => void)
      | undefined;
    api.listenForModelMove.mockImplementationOnce(async (cb) => {
      moveHandler = cb as typeof moveHandler;
      return () => undefined;
    });
    api.chooseModelDirectory.mockResolvedValueOnce('/Volumes/SSD/models');
    let resolveMove: () => void = () => undefined;
    api.setModelDirectory.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveMove = resolve;
        }),
    );

    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Storage' }));
    await user.click(within(settingsDialog).getByRole('button', { name: /^Model folder / }));

    moveHandler?.({
      moved_bytes: 47,
      total_bytes: 100,
      moved_files: 7,
      total_files: 15,
      progress: 46.8,
      current_file: 'model.pth',
    });

    expect(await within(settingsDialog).findByText('Moving 7 of 15 files…')).toBeTruthy();
    expect(within(settingsDialog).getByText('47%')).toBeTruthy();
    expect(settingsDialog.querySelector('progress.download-progress')).toBeTruthy();
    expect(
      (within(settingsDialog).getByRole('button', { name: 'Done' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    await user.keyboard('{Escape}');
    expect(screen.getByRole('dialog', { name: 'Settings' })).toBeTruthy();
    expect(document.querySelector('.enhance-pane .pane-heading span')?.textContent).toBe(
      'Moving models',
    );
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);

    resolveMove();
    await waitFor(() =>
      expect(
        (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
      ).toBe(false),
    );
    expect(
      (within(settingsDialog).getByRole('button', { name: 'Done' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('shows the dismissable GPU download notice, opens the download page, and remembers dismissal', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.gpu_download_notice =
      'Your AMD Radeon RX 7900 XT can run LocalSR much faster with the DirectML edition.';

    const user = await mountWith(snapshot);
    const notice = screen.getByText(
      'Your AMD Radeon RX 7900 XT can run LocalSR much faster with the DirectML edition.',
    );
    expect(notice).toBeTruthy();

    const bar = notice.closest('.gpu-download-notice') as HTMLElement;
    await user.click(within(bar).getByRole('button', { name: 'Open download page' }));
    expect(api.openDownloadPage).toHaveBeenCalledTimes(1);

    await user.click(within(bar).getByRole('button', { name: 'Not now' }));
    await waitFor(() => expect(api.dismissGpuDownloadNotice).toHaveBeenCalledTimes(1));
    expect(
      screen.queryByText(
        'Your AMD Radeon RX 7900 XT can run LocalSR much faster with the DirectML edition.',
      ),
    ).toBeNull();
  });

  it('offers Colour under Fix for photos and video across sizes', async () => {
    const snapshot = readySnapshot([image('photo', true), video('clip')]);
    const user = await mountWith(snapshot);
    const prevSelect = api.selectMedia.getMockImplementation();
    const prevSave = api.saveSettings.getMockImplementation();
    const prevRefresh = api.refreshSnapshot.getMockImplementation();
    onTestFinished(() => {
      if (prevSelect) api.selectMedia.mockImplementation(prevSelect);
      if (prevSave) api.saveSettings.mockImplementation(prevSave);
      if (prevRefresh) api.refreshSnapshot.mockImplementation(prevRefresh);
    });
    api.saveSettings.mockImplementation(async (next) => {
      snapshot.settings = structuredClone(next);
    });
    api.selectMedia.mockImplementation(async (id) => {
      snapshot.media = snapshot.media.map((m) => ({ ...m, selected: m.id === id }));
    });
    api.refreshSnapshot.mockImplementation(async () => structuredClone(snapshot));

    // Upscale offers Colour row with title, resolves DDColor for Quick and Best, and shows HelpTip.
    const colourBox = screen.getByRole('checkbox', { name: 'Colour' }) as HTMLInputElement;
    expect(colourBox.checked).toBe(false);
    expect(colourBox.closest('.fix-row')?.getAttribute('title')).toBe(
      'Adds colour to black-and-white photos',
    );
    await user.click(colourBox);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fixes: ['colour'],
          fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
        }),
      ),
    );
    const sheet = await openAdvancedSettings(user);
    const colourTip = within(sheet).getByRole('button', { name: 'About Colour' });
    await user.click(colourTip);
    expect(screen.getByRole('tooltip').textContent).toBe(
      "Adds colour to black-and-white photos, where colours are the model's guess. Colour photos get recoloured too.",
    );

    expect(screen.queryByRole('button', { name: 'Change the colour fix model' })).toBeNull();
    expect(within(screen.getByRole('list', { name: 'Stages' })).getByText('DDColor')).toBeTruthy();
    await user.keyboard('{Escape}');

    // Best uses the same model, and Same size runs it as the primary row labelled "Colour".
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
        }),
      ),
    );

    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    expect((screen.getByRole('checkbox', { name: 'Colour' }) as HTMLInputElement).checked).toBe(
      true,
    );
    await openAdvancedSettings(user);
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText('Colour')).toBeTruthy();
    expect(within(stages).queryByText('Restore')).toBeNull();
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          task: 'denoise',
          output_scale: 1,
          selected_model_id: 'ddcolor_modelscope',
        }),
      ),
    );

    // Switching to a video keeps Colour available under Fix, but the photo's
    // Colour choice is not carried over: a colour video would be recoloured.
    await user.click(screen.getByRole('button', { name: /▶\s*clip\.mp4/ }));
    await waitFor(() => expect(screen.getByRole('checkbox', { name: 'Colour' })).toBeTruthy());
    expect((screen.getByRole('checkbox', { name: 'Colour' }) as HTMLInputElement).checked).toBe(
      false,
    );
    expect(api.saveSettings).toHaveBeenLastCalledWith(
      expect.objectContaining({ task: 'video', fixes: [] }),
    );
    await user.click(screen.getByRole('radio', { name: '4×' }));
    expect(
      screen.getByRole('checkbox', { name: 'Colour' }).closest('.fix-row')?.getAttribute('title'),
    ).toBe('Adds colour to black-and-white videos');
    // The order sentence moved from the Fix tip to De-flicker's own tip.
    await user.click(screen.getByRole('button', { name: 'About De-flicker' }));
    expect(screen.getByRole('tooltip').textContent).toContain(
      'frame-by-frame shimmer in still areas after upscaling',
    );
  });
});

describe('portable copy', () => {
  it('says which copy this window is when another copy is started from another place', async () => {
    let secondCopy: ((copy: { other_path: string; own_path: string }) => void) | undefined;
    api.listenForSecondCopy.mockImplementationOnce(async (handler) => {
      secondCopy = handler;
      return () => undefined;
    });
    await mountWith(readySnapshot([image('photo', true)]));
    await waitFor(() => expect(secondCopy).toBeDefined());
    secondCopy!({ other_path: 'C:\\Program Files\\LocalSR', own_path: 'E:\\LocalSR' });
    const dialog = await screen.findByRole('dialog', {
      name: 'Only one LocalSR can run at a time',
    });
    expect(dialog.textContent).toContain(
      'You started another copy from C:\\Program Files\\LocalSR. This window belongs to the copy in E:\\LocalSR, which has its own settings and models. Quit it to use the other one.',
    );
  });

  it('shows the data folder in Settings and reveals it through the host', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.portable = {
      data_directory: '/Volumes/Stick/LocalSR/LocalSR-Data',
      folder_name: 'LocalSR-Data',
      free_bytes: 41_000_000_000,
    };
    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    const refreshes = api.refreshSnapshot.mock.calls.length;
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Storage' }));
    // The free space is read again when Storage opens.
    await waitFor(() => expect(api.refreshSnapshot.mock.calls.length).toBeGreaterThan(refreshes));
    expect(within(settingsDialog).getByText('41.0 GB free on this drive')).toBeTruthy();
    await user.click(
      within(settingsDialog).getByRole('button', { name: /^Show the data folder in / }),
    );
    expect(api.revealDataFolder).toHaveBeenCalledTimes(1);
  });
});

describe('Engine manager UI and recommendation card', () => {
  function windowsCpuSnapshot(): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    const demoEngines = structuredClone(demoSnapshot().engines!);
    snapshot.engines = demoEngines;
    return snapshot;
  }

  it('shows the GPU engine recommendation card only after first-launch setup, and remembers Not now', async () => {
    const snapshot = windowsCpuSnapshot();
    snapshot.settings.privacy_choice_made = false;

    const user = await mountWith(snapshot);
    expect(screen.getByRole('dialog', { name: 'Welcome to LocalSR' })).toBeTruthy();
    expect(screen.queryByText(/can run LocalSR much faster/)).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Continue' }));
    await user.click(screen.getByRole('button', { name: 'Done' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Welcome to LocalSR' })).toBeNull(),
    );

    const cardText =
      'Your NVIDIA GeForce RTX 4070 can run LocalSR much faster with the NVIDIA engine (4.6 GB).';
    const card = (await screen.findByText(cardText)).closest(
      '.engine-recommendation-card',
    ) as HTMLElement;
    expect(within(card).getByRole('button', { name: 'Download' })).toBeTruthy();
    await user.click(within(card).getByRole('button', { name: 'Not now' }));

    await waitFor(() => expect(api.dismissGpuDownloadNotice).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(cardText)).toBeNull();

    // Still reachable via Settings -> Performance -> Engine -> Change…
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    expect(within(settingsDialog).getByText('Engine')).toBeTruthy();
    await user.click(within(settingsDialog).getByRole('button', { name: 'Change…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Engine' });
    expect(within(dialog).getByText('NVIDIA CUDA')).toBeTruthy();
    expect(within(dialog).getByText('Recommended')).toBeTruthy();
  });

  it("offers a moved portable folder this version's engine and takes Not now for it", async () => {
    const snapshot = windowsCpuSnapshot();
    snapshot.settings.gpu_download_notice_dismissed = true;
    snapshot.engines!.installed.push({
      id: 'windows-x86_64-cuda-old',
      backend: 'cuda',
      bundled: false,
      active: true,
      path: '/LocalSR-Data/next/engines/windows-x86_64-cuda-old',
    });
    snapshot.engines!.offer_after_move = 'cuda';
    const user = await mountWith(snapshot);
    const cardText =
      'Your NVIDIA engine came with an earlier version of LocalSR. Download the one for this version (4.6 GB).';
    const card = (await screen.findByText(cardText)).closest(
      '.engine-recommendation-card',
    ) as HTMLElement;
    await user.click(within(card).getByRole('button', { name: 'Download' }));
    expect(api.installEngine).toHaveBeenCalledWith('cuda');
    await user.click(within(card).getByRole('button', { name: 'Not now' }));
    await waitFor(() => expect(api.dismissGpuDownloadNotice).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(cardText)).toBeNull();
  });

  it('guides a copy without any engine to download or import its own', async () => {
    const snapshot = windowsCpuSnapshot();
    snapshot.engines!.bundled_backend = 'cuda';
    snapshot.engines!.active_backend = 'cuda';
    snapshot.engines!.installed = [];
    const user = await mountWith(snapshot);
    const card = (
      await screen.findByText(
        'This copy has no engine yet. Download the NVIDIA engine (4.6 GB), or import its files under Settings › Performance › Engine.',
      )
    ).closest('.engine-recommendation-card') as HTMLElement;
    await user.click(within(card).getByRole('button', { name: 'Download' }));
    expect(api.installEngine).toHaveBeenCalledWith('cuda');
    // The Engine dialog names the copy's engine and imports one from files.
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    await user.click(within(settingsDialog).getByRole('button', { name: 'Change…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Engine' });
    expect(within(dialog).getByRole('button', { name: 'Import engine from file…' })).toBeTruthy();
  });

  it('hides the engine recommendation card while the update notice is visible', async () => {
    const snapshot = windowsCpuSnapshot();
    const user = await mountWith(snapshot);
    const cardText =
      'Your NVIDIA GeForce RTX 4070 can run LocalSR much faster with the NVIDIA engine (4.6 GB).';
    expect(screen.getByText(cardText)).toBeTruthy();

    updateState.set({
      configured: true,
      managed_by_store: false,
      managed_by_package_manager: false,
      channel: 'beta',
      target: 'windows-x86_64-cpu-native',
      stage: 'available',
      version: '0.6.0-beta',
      notes: '',
      size: 250 * 1024 ** 2,
      downloaded: 0,
      message: '',
      settings_recovery: false,
    });
    expect(await screen.findByText('LocalSR 0.6.0-beta is available')).toBeTruthy();
    expect(screen.queryByText(cardText)).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Close update notice' }));
    expect(await screen.findByText(cardText)).toBeTruthy();
  });

  it('explains why installed CUDA is unavailable and keeps removal available', async () => {
    const snapshot = windowsCpuSnapshot();
    const reason = 'The GeForce GTX 1070 cannot run this CUDA engine. Use DirectML.';
    const engines = snapshot.engines!;
    engines.recommendation = { backend: 'directml', cuda_unavailable_reason: reason };
    engines.installed.push({
      id: 'windows-x86_64-cuda-old',
      backend: 'cuda',
      bundled: false,
      active: false,
      path: '',
      needs_reinstall: false,
    });

    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    await user.click(within(settingsDialog).getByRole('button', { name: 'Change…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Engine' });
    expect(within(dialog).getByText(reason)).toBeTruthy();
    const cuda = within(dialog).getByText('NVIDIA CUDA').closest('li')!;
    expect(within(cuda).getByText('Unavailable on this computer')).toBeTruthy();
    expect(within(cuda).queryByRole('button', { name: 'Use' })).toBeNull();
    expect(within(cuda).getByRole('button', { name: 'Remove' })).toBeTruthy();
  });

  it('shows fallback intro with HelpTip when no discrete GPU is recommended', async () => {
    const snapshot = windowsCpuSnapshot();
    snapshot.engines!.recommendation = { backend: 'cpu', adapter_name: null };

    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    await user.click(within(settingsDialog).getByRole('button', { name: 'Change…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Engine' });
    expect(
      within(dialog).getByText('Choose the engine LocalSR uses on this computer.'),
    ).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'About Engine' }));
    expect(within(dialog).getByRole('tooltip').textContent).toBe(
      'NVIDIA CUDA is fastest on NVIDIA cards. DirectML runs on AMD, Intel, and NVIDIA cards on Windows, and CPU runs everywhere at the slowest speed.',
    );
  });

  it('shows download progress, cancel, and plain-word errors on the recommendation card', async () => {
    const snapshot = windowsCpuSnapshot();
    let resolveInstall: () => void = () => undefined;
    api.installEngine.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveInstall = resolve;
        }),
    );

    const user = await mountWith(snapshot);
    const card = screen
      .getByText(
        'Your NVIDIA GeForce RTX 4070 can run LocalSR much faster with the NVIDIA engine (4.6 GB).',
      )
      .closest('.engine-recommendation-card') as HTMLElement;
    await user.click(within(card).getByRole('button', { name: 'Download' }));
    expect(api.installEngine).toHaveBeenCalledWith('cuda');

    engineStatusHandler?.({
      stage: 'downloading',
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-demo',
      downloaded: 2_150_000_000,
      total: 4_574_000_000,
      error: null,
    });
    expect(await screen.findByText('Downloading NVIDIA engine · 47%')).toBeTruthy();
    expect(within(card).getByText('2.1 of 4.6 GB')).toBeTruthy();
    expect(card.querySelector('progress')).toBeTruthy();

    await user.click(within(card).getByRole('button', { name: 'Cancel' }));
    expect(api.cancelEngineInstall).toHaveBeenCalledTimes(1);
    engineStatusHandler?.({
      stage: 'cancelled',
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-demo',
      downloaded: 2_150_000_000,
      total: 4_574_000_000,
      error: 'Engine download cancelled',
    });
    resolveInstall();
    await waitFor(() =>
      expect(within(card).getByRole('button', { name: 'Download' })).toBeTruthy(),
    );

    // Error state shows plain message and allows retry.
    api.installEngine.mockRejectedValueOnce(
      'network error: error sending request for url (https://example.com)',
    );
    await user.click(within(card).getByRole('button', { name: 'Download' }));
    const alert = await within(card).findByRole('alert');
    expect(alert.textContent).toBe(
      'Could not reach the download server. Check your internet connection and try again.',
    );
  });

  it('supports Download, Use, Remove, Cancel, error-in-row with Try again, and Import in the Engine dialog', async () => {
    const snapshot = windowsCpuSnapshot();
    snapshot.engines!.installed.push({
      id: 'windows-x86_64-directml-demo',
      backend: 'directml',
      bundled: false,
      active: false,
      path: '/engines/directml',
    });
    snapshot.engines!.catalog[1].installed = true;

    const afterUse = structuredClone(snapshot);
    afterUse.engines!.active_backend = 'directml';
    afterUse.engines!.installed[0].active = false;
    afterUse.engines!.installed[1].active = true;
    afterUse.engines!.catalog[1].active = true;
    afterUse.engines!.catalog[2].active = false;

    const afterRemove = structuredClone(snapshot);
    afterRemove.engines!.installed = [snapshot.engines!.installed[0]];
    afterRemove.engines!.catalog[1].installed = false;

    const afterImport = structuredClone(snapshot);
    afterImport.engines!.installed.push({
      id: 'windows-x86_64-cuda-imported',
      backend: 'cuda',
      bundled: false,
      active: true,
      path: '/engines/cuda',
    });
    afterImport.engines!.active_backend = 'cuda';
    afterImport.engines!.installed[0].active = false;
    afterImport.engines!.catalog[0].installed = true;
    afterImport.engines!.catalog[0].active = true;

    const user = await mountWith(snapshot);
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    await user.click(within(settingsDialog).getByRole('button', { name: 'Change…' }));

    const dialog = await screen.findByRole('dialog', { name: 'Engine' });
    const list = within(dialog).getByRole('list', { name: 'Available engines' });
    expect(within(list).getByText('NVIDIA CUDA')).toBeTruthy();
    expect(within(list).getByText('4.6 GB · Not installed')).toBeTruthy();
    expect(within(list).getByText('DirectML')).toBeTruthy();
    expect(within(list).getByText('451 MB · Installed')).toBeTruthy();
    expect(within(list).getByText('CPU')).toBeTruthy();
    expect(within(list).getByText('332 MB · Built in')).toBeTruthy();

    // Only Recommended and Active stay as badges.
    const badges = [...list.querySelectorAll('.engine-badge')].map((el) => el.textContent);
    expect(badges).toEqual(['Recommended', 'Active']);

    // Button classes: only recommended Download is primary, Use is plain compact, Remove is compact ghost danger.
    const cudaRowInitial = within(list).getByText('NVIDIA CUDA').closest('li') as HTMLElement;
    const directmlRow = within(list).getByText('DirectML').closest('li') as HTMLElement;
    const cudaDownloadBtn = within(cudaRowInitial).getByRole('button', { name: 'Download' });
    const directmlUseBtn = within(directmlRow).getByRole('button', { name: 'Use' });
    const directmlRemoveBtn = within(directmlRow).getByRole('button', { name: 'Remove' });
    expect(cudaDownloadBtn.classList.contains('primary')).toBe(true);
    expect(directmlUseBtn.classList.contains('primary')).toBe(false);
    expect(directmlUseBtn.classList.contains('compact')).toBe(true);
    expect(directmlRemoveBtn.classList.contains('ghost')).toBe(true);
    expect(directmlRemoveBtn.classList.contains('danger')).toBe(true);

    // Switch to DirectML
    api.refreshSnapshot.mockResolvedValueOnce(structuredClone(afterUse));
    await user.click(directmlUseBtn);
    await waitFor(() => expect(api.useEngine).toHaveBeenCalledWith('directml'));
    await waitFor(() => expect(within(directmlRow).getByText('Active')).toBeTruthy());

    // Switch back to CPU, then Remove DirectML
    api.refreshSnapshot.mockResolvedValueOnce(structuredClone(snapshot));
    const cpuRow = within(list).getByText('CPU').closest('li') as HTMLElement;
    await waitFor(() =>
      expect(
        (within(cpuRow).getByRole('button', { name: 'Use' }) as HTMLButtonElement).disabled,
      ).toBe(false),
    );
    await user.click(within(cpuRow).getByRole('button', { name: 'Use' }));
    await waitFor(() => expect(api.useEngine).toHaveBeenCalledWith('cpu'));

    api.refreshSnapshot.mockResolvedValueOnce(structuredClone(afterRemove));
    await waitFor(() =>
      expect(
        (within(directmlRow).getByRole('button', { name: 'Remove' }) as HTMLButtonElement).disabled,
      ).toBe(false),
    );
    await user.click(within(directmlRow).getByRole('button', { name: 'Remove' }));
    await waitFor(() =>
      expect(api.removeEngine).toHaveBeenCalledWith('windows-x86_64-directml-demo'),
    );

    // Import from file: cancel file picker does nothing, then valid pick imports and activates
    api.chooseEngineManifest.mockResolvedValueOnce(null);
    await waitFor(() =>
      expect(
        (
          within(dialog).getByRole('button', {
            name: 'Import engine from file…',
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(false),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Import engine from file…' }));
    expect(api.importEngine).not.toHaveBeenCalled();

    api.chooseEngineManifest.mockResolvedValueOnce('/downloads/cuda.engine-payload.json');
    api.refreshSnapshot.mockResolvedValueOnce(structuredClone(afterImport));
    await user.click(within(dialog).getByRole('button', { name: 'Import engine from file…' }));
    await waitFor(() =>
      expect(api.importEngine).toHaveBeenCalledWith('/downloads/cuda.engine-payload.json'),
    );
    const cudaRow = within(list).getByText('NVIDIA CUDA').closest('li') as HTMLElement;
    await waitFor(() => expect(within(cudaRow).getByText('Active')).toBeTruthy());

    // Error on remove displays inside the failing row boxed with .download-error and button reads Try again
    api.removeEngine.mockRejectedValueOnce('Not enough space on disk');
    api.refreshSnapshot.mockResolvedValueOnce(structuredClone(snapshot));
    await waitFor(() =>
      expect(
        (within(cpuRow).getByRole('button', { name: 'Use' }) as HTMLButtonElement).disabled,
      ).toBe(false),
    );
    await user.click(within(cpuRow).getByRole('button', { name: 'Use' }));
    await waitFor(() => expect(api.useEngine).toHaveBeenCalledTimes(3));
    const updatedDirectmlRow = within(list).getByText('DirectML').closest('li') as HTMLElement;
    await waitFor(() =>
      expect(
        (within(updatedDirectmlRow).getByRole('button', { name: 'Remove' }) as HTMLButtonElement)
          .disabled,
      ).toBe(false),
    );
    await user.click(within(updatedDirectmlRow).getByRole('button', { name: 'Remove' }));
    const removeAlert = await within(updatedDirectmlRow).findByRole('alert');
    expect(removeAlert.classList.contains('download-error')).toBe(true);
    expect(removeAlert.textContent).toBe('Not enough space on disk');
    expect(within(updatedDirectmlRow).getByRole('button', { name: 'Try again' })).toBeTruthy();

    // Download hides size meta during progress, supports Cancel, and renders download error inside row with Try again
    let resolveDialogInstall: () => void = () => undefined;
    api.installEngine.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveDialogInstall = resolve;
        }),
    );
    await waitFor(() =>
      expect(
        (within(cudaRow).getByRole('button', { name: 'Download' }) as HTMLButtonElement).disabled,
      ).toBe(false),
    );
    await user.click(within(cudaRow).getByRole('button', { name: 'Download' }));
    expect(api.installEngine).toHaveBeenCalledWith('cuda');
    engineStatusHandler?.({
      stage: 'downloading',
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-demo',
      downloaded: 2_150_000_000,
      total: 4_574_000_000,
      error: null,
    });
    expect(await within(cudaRow).findByText('2.1 of 4.6 GB')).toBeTruthy();
    expect(within(cudaRow).queryByText('4.6 GB · Not installed')).toBeNull();
    expect(within(cudaRow).queryByText('4.6 GB')).toBeNull();
    expect(cudaRow.querySelector('progress')).toBeTruthy();
    await user.click(within(cudaRow).getByRole('button', { name: 'Cancel' }));
    expect(api.cancelEngineInstall).toHaveBeenCalledTimes(1);
    engineStatusHandler?.({
      stage: 'cancelled',
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-demo',
      downloaded: 2_150_000_000,
      total: 4_574_000_000,
      error: 'Engine download cancelled',
    });
    resolveDialogInstall();
    await waitFor(() =>
      expect(within(cudaRow).getByRole('button', { name: 'Download' })).toBeTruthy(),
    );

    // Download error renders inside cudaRow with .download-error and button reads Try again
    api.installEngine.mockRejectedValueOnce(
      'network error: error sending request for url (https://example.com)',
    );
    await user.click(within(cudaRow).getByRole('button', { name: 'Download' }));
    const downloadAlert = await within(cudaRow).findByRole('alert');
    expect(downloadAlert.classList.contains('download-error')).toBe(true);
    expect(downloadAlert.textContent).toBe(
      'Could not reach the download server. Check your internet connection and try again.',
    );
    expect(within(cudaRow).getByRole('button', { name: 'Try again' })).toBeTruthy();
  });
});

describe('Linux AppImage menu prompt', () => {
  it('offers to add LocalSR to the applications menu only after first-launch setup, and remembers Not now', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.privacy_choice_made = false;
    snapshot.linux_menu_offer = true;

    const user = await mountWith(snapshot);
    expect(screen.getByRole('dialog', { name: 'Welcome to LocalSR' })).toBeTruthy();
    expect(screen.queryByText('Add LocalSR to your applications menu?')).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Continue' }));
    await user.click(screen.getByRole('button', { name: 'Done' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Welcome to LocalSR' })).toBeNull(),
    );

    const promptText = await screen.findByText('Add LocalSR to your applications menu?');
    const banner = promptText.closest('.linux-menu-notice') as HTMLElement;
    await user.click(within(banner).getByRole('button', { name: 'Not now' }));

    await waitFor(() => expect(api.dismissLinuxMenuPrompt).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('Add LocalSR to your applications menu?')).toBeNull();
  });

  it('installs the applications menu entry when accepted and removes it from Settings', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.linux_menu_offer = true;

    const user = await mountWith(snapshot);
    const banner = screen
      .getByText('Add LocalSR to your applications menu?')
      .closest('.linux-menu-notice') as HTMLElement;
    await user.click(within(banner).getByRole('button', { name: 'Add to menu' }));

    await waitFor(() => expect(api.installLinuxMenu).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('Add LocalSR to your applications menu?')).toBeNull();

    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(api.uninstallLinuxMenu).toHaveBeenCalledTimes(1));
  });
});

describe('custom checkpoint library', () => {
  it('names a checkpoint, renames it and selects it from the custom group', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    api.chooseCustomModel.mockReset().mockImplementation(async () => null);
    api.chooseCustomModel.mockResolvedValueOnce('/models/my_model.safetensors' as never);
    await openGreen2UpscalerLibrary(user);
    await user.click(screen.getByRole('button', { name: /Your own file/ }));
    await user.click(screen.getByRole('button', { name: 'Choose checkpoint…' }));
    await openGreen2Advanced(user);
    expect(within(screen.getByRole('list', { name: 'Stages' })).getByText('my model')).toBeTruthy();
    await user.keyboard('{Escape}');
    await openGreen2UpscalerLibrary(user);
    await user.click(screen.getByRole('button', { name: /Your own file/ }));
    await user.click(screen.getByRole('button', { name: 'Rename my model' }));
    const name = screen.getByRole('textbox', { name: 'Model name' });
    await user.clear(name);
    await user.type(name, 'My favourite');
    await user.click(screen.getByRole('button', { name: 'Save name' }));
    expect(api.saveSettings.mock.calls.at(-1)?.[0]).toMatchObject({
      custom_models: [{ path: '/models/my_model.safetensors', name: 'My favourite' }],
    });
    await user.click(screen.getByRole('button', { name: 'Use My favourite' }));
    await openGreen2Advanced(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('My favourite'),
    ).toBeTruthy();
  });
});

describe('remembered custom checkpoint consent', () => {
  it('checks consent again when reselecting the same checkpoint', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      selected_model_id: '__custom__',
      custom_model_path: '/models/mine.pth',
      custom_models: [{ path: '/models/mine.pth', name: 'Mine' }],
      quality: 'custom',
    });
    api.checkpointConsent.mockResolvedValue(true);
    const user = await mountWith(snapshot);
    await waitFor(() => expect(api.checkpointConsent).toHaveBeenCalledWith('/models/mine.pth'));
    await openGreen2UpscalerLibrary(user);
    await user.click(screen.getByRole('button', { name: /Your own file/ }));
    await user.click(screen.getByRole('button', { name: 'Use Mine' }));
    await waitFor(() =>
      expect(
        (screen.getByRole('checkbox', { name: /Allow this pickle-based/ }) as HTMLInputElement)
          .checked,
      ).toBe(true),
    );
  });
});

describe('older custom checkpoint settings', () => {
  it('shows a cleaned filename when the saved entry has no name', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      selected_model_id: '__custom__',
      custom_model_path: '/models/old_checkpoint.pth',
      custom_models: [{ path: '/models/old_checkpoint.pth' }],
      quality: 'custom',
    });
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('old checkpoint'),
    ).toBeTruthy();
  });
});

describe('checkpoint consent after a running job', () => {
  it('checks remembered consent once settings unlock', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      selected_model_id: '__custom__',
      custom_model_path: '/models/mine.pth',
      custom_models: [{ path: '/models/mine.pth', name: 'Mine' }],
      quality: 'custom',
      allow_unsafe_pickle_model: false,
    });
    snapshot.runtime.active_job_id = 'running';
    api.checkpointConsent.mockResolvedValue(true);
    await mountWith(snapshot);
    await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());
    const stopped = structuredClone(snapshot);
    stopped.runtime.active_job_id = '';
    api.refreshSnapshot.mockResolvedValue(stopped);
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() =>
      expect(
        (screen.getByRole('checkbox', { name: /Allow this pickle-based/ }) as HTMLInputElement)
          .checked,
      ).toBe(true),
    );
  });
});

describe('Settings sheet', () => {
  it('opens from app.settings and is ignored while another dialog or first-launch setup is open', async () => {
    const setupSnap = readySnapshot([image('photo', true)]);
    setupSnap.settings.privacy_choice_made = false;
    await mountWith(setupSnap);
    expect(await screen.findByRole('dialog', { name: 'Welcome to LocalSR' })).toBeTruthy();
    await chooseMenuItem('app.settings');
    expect(screen.queryByRole('dialog', { name: 'Settings' })).toBeNull();
    cleanup();

    const user = await mountWith(readySnapshot([image('photo', true)]));
    await chooseMenuItem('view.models');
    expect(await screen.findByRole('dialog', { name: 'Model library' })).toBeTruthy();
    await chooseMenuItem('app.settings');
    expect(screen.queryByRole('dialog', { name: 'Settings' })).toBeNull();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());

    await chooseMenuItem('app.settings');
    const dialog = await screen.findByRole('dialog', { name: 'Settings' });
    expect(dialog).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Settings' })).toBeNull());
  });

  it('stacks System Integrations above Settings and routes External FFmpeg Change… to Storage with focus', async () => {
    const snap = readySnapshot([video('clip', true)]);
    snap.settings.task = 'video';
    const user = await mountWith(snap);

    // Clicking External FFmpeg Change… in Output sheet opens Settings > Storage with #settings-ffmpeg focused.
    const output = await openOutputSheet(user);
    const ffmpegRow = within(output)
      .getByText('External FFmpeg')
      .closest('.field-row') as HTMLElement;
    await user.click(within(ffmpegRow).getByRole('button', { name: 'Change…' }));
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    expect(document.activeElement?.id).toBe('settings-ffmpeg');

    // Opening System Integrations from Settings > General stacks above Settings and closes back to it on Esc.
    await user.click(within(settingsDialog).getByRole('tab', { name: 'General' }));
    await user.click(within(settingsDialog).getByRole('button', { name: 'Manage…' }));
    const integrationsDialog = await screen.findByRole('dialog', { name: 'System Integrations' });
    expect(integrationsDialog).toBeTruthy();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'System Integrations' })).toBeNull(),
    );
    expect(screen.getByRole('dialog', { name: 'Settings' })).toBeTruthy();
  });
});

describe('Hardware and low priority in Advanced', () => {
  it('apply to this session and the next start without changing the defaults in Settings', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.device_id = 'mps';
    snapshot.settings.low_priority = false;
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    await user.selectOptions(screen.getByLabelText('Hardware'), 'cpu');
    await user.click(screen.getByRole('checkbox', { name: 'Run at low priority' }));
    expect(api.setRunLowPriority).toHaveBeenCalledWith(true);
    expect(api.saveSettings).not.toHaveBeenCalledWith(
      expect.objectContaining({ device_id: 'cpu' }),
    );
    expect(api.setPreference).not.toHaveBeenCalledWith('low_priority', true);
    expect(document.getElementById('advanced-session-choice')?.textContent).toContain(
      'For this session only',
    );

    await user.click(screen.getByRole('button', { name: 'Upscale selected' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalled());
    const input = api.startJobs.mock.calls.at(-1)?.[0] as { device: string };
    expect(input.device).toBe('cpu');

    // Settings still shows the defaults.
    await chooseMenuItem('app.settings');
    const settingsDialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settingsDialog).getByRole('tab', { name: 'Performance' }));
    expect(
      (
        within(settingsDialog).getByRole('switch', {
          name: 'Run at low priority',
        }) as HTMLInputElement
      ).checked,
    ).toBe(false);
  });
});

describe('Clearing the model cache', () => {
  it('asks first, and only Clear cache clears', async () => {
    api.getCacheSize.mockResolvedValue(3 * 1024 * 1024 * 1024);
    api.clearCache.mockResolvedValue(0);
    const user = await mountWith(readySnapshot([]));
    await chooseMenuItem('app.settings');
    const settings = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settings).getByRole('tab', { name: 'Storage' }));
    await user.click(await within(settings).findByRole('button', { name: 'Clear cache' }));
    const question = await screen.findByRole('dialog', { name: 'Clear the model cache?' });
    expect(question.textContent).toContain('3.2 GB');
    await user.click(within(question).getByRole('button', { name: 'Cancel' }));
    expect(api.clearCache).not.toHaveBeenCalled();

    await user.click(within(settings).getByRole('button', { name: 'Clear cache' }));
    const again = await screen.findByRole('dialog', { name: 'Clear the model cache?' });
    await user.click(within(again).getByRole('button', { name: 'Clear cache' }));
    await waitFor(() => expect(api.clearCache).toHaveBeenCalledTimes(1));
  });

  it('rebuilds thumbnails for inputs and outputs on demand after Clear cache', async () => {
    const state = readySnapshot([image('first', true), video('second', false)]);
    api.listAllMediaResults.mockResolvedValue([
      historyOf('first', [row('job-1')]),
      historyOf('second', [
        row('job-2', { kind: 'video', output_path: '/out/job-2.mp4', output_name: 'job-2.mp4' }),
      ]),
    ]);
    api.getCacheSize.mockResolvedValue(12 * 1024 * 1024);
    const user = await mountWith(state);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    const listener = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    api.clearCache.mockImplementationOnce(async () => {
      for (const item of state.media) item.preview_data_url = '';
      return 0;
    });
    api.probePath.mockImplementation(async (path: string) => {
      const item = state.media.find((entry) => entry.path === path);
      if (!item) return;
      item.preview_data_url = `data:image/jpeg;base64,rebuilt-${item.id}`;
      listener({
        type: 'media_info',
        data: {
          media_path: path,
          media_kind: item.kind,
          width: item.width,
          height: item.height,
          frame_count: item.frame_count,
          fps: item.fps,
          duration_seconds: item.duration_seconds,
          preview_url: item.preview_data_url,
        },
      });
    });

    await chooseMenuItem('app.settings');
    const settings = await screen.findByRole('dialog', { name: 'Settings' });
    await user.click(within(settings).getByRole('tab', { name: 'Storage' }));
    await user.click(await within(settings).findByRole('button', { name: 'Clear cache' }));
    const confirm = await screen.findByRole('dialog', { name: 'Clear the model cache?' });
    await user.click(within(confirm).getByRole('button', { name: 'Clear cache' }));
    await waitFor(() => expect(api.clearCache).toHaveBeenCalledTimes(1));

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Settings' })).toBeNull());

    await waitFor(() => {
      expect(api.probePath).toHaveBeenCalledWith('/private/first.png');
      expect(api.probePath).toHaveBeenCalledWith('/private/second.mp4');
    });

    const mediaPane = document.querySelector('aside.media-pane') as HTMLElement;
    await waitFor(() => {
      const imgs = [...mediaPane.querySelectorAll<HTMLImageElement>('.thumb img')];
      expect(imgs.map((el) => el.getAttribute('src'))).toEqual([
        'data:image/jpeg;base64,rebuilt-first',
        'data:image/jpeg;base64,rebuilt-second',
      ]);
    });

    await user.click(within(mediaPane).getByRole('tab', { name: /Outputs/i }));
    await waitFor(() => {
      const imgs = [...mediaPane.querySelectorAll<HTMLImageElement>('.thumb img')];
      expect(
        imgs.some((el) => el.getAttribute('src') === 'data:image/jpeg;base64,rebuilt-first'),
      ).toBe(true);
      expect(
        imgs.some((el) => el.getAttribute('src') === 'data:image/jpeg;base64,rebuilt-second'),
      ).toBe(true);
    });
  });
});

describe('Stopping a running job', () => {
  function runningVideoSnapshot(overrides: Partial<AppSnapshot['runtime']> = {}) {
    const clip = {
      ...video('clip', true),
      name: 'alpine-lake.mp4',
      frame_count: 288,
      fps: 24,
      duration_seconds: 12,
    };
    const snapshot = readySnapshot([clip]);
    snapshot.settings.task = 'video';
    snapshot.settings.stopped_job_result = 'ask';
    snapshot.runtime = {
      ...snapshot.runtime,
      active_job_id: 'video-job-1',
      progress: 40,
      frames_processed: 115,
      total_frames: 288,
      can_keep_partial: true,
      ...overrides,
    };
    snapshot.jobs = [
      {
        id: 'video-job-1',
        media_id: 'clip',
        media_name: 'alpine-lake.mp4',
        media_kind: 'video',
        status: 'running',
        progress: 40,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    return snapshot;
  }

  it('asks whether to keep or discard for a keepable video with ask, and Esc keeps the job running', async () => {
    const user = await mountWith(runningVideoSnapshot());
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' });
    expect(dialog.textContent).toContain('0:05 of 0:12 is finished.');
    expect(api.cancelJobs).not.toHaveBeenCalled();

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(api.cancelJobs).not.toHaveBeenCalled();
    expect(api.setPreference).not.toHaveBeenCalled();
  });

  it('falls back to Part of the video is finished when duration is unknown, and backdrop click keeps running', async () => {
    const snap = runningVideoSnapshot({ total_frames: 0 });
    snap.media[0].duration_seconds = 0;
    snap.media[0].frame_count = 0;
    const user = await mountWith(snap);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' });
    expect(dialog.textContent).toContain('Part of the video is finished.');

    const backdrop = dialog.parentElement as HTMLElement;
    await fireEvent.click(backdrop);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(api.cancelJobs).not.toHaveBeenCalled();
  });

  it('asks after real frame messages, where each finished frame is followed at once by the next start', async () => {
    // The window keeps only the newest progress message per 100 ms, so a frame's
    // completed message is usually replaced by the next frame's start.
    const snap = runningVideoSnapshot({ frames_processed: 0, can_keep_partial: undefined });
    const user = await mountWith(snap);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    for (let frame = 0; frame < 5; frame += 1) {
      emitWorker({
        type: 'video_frame_completed',
        data: { job_id: 'video-job-1', frames_processed: frame + 1, total_frames: 288 },
      });
      emitWorker({
        type: 'video_frame_started',
        data: { job_id: 'video-job-1', frame_index: frame + 1, total_frames: 288 },
      });
      emitWorker({
        type: 'video_tile_progress',
        data: {
          job_id: 'video-job-1',
          frame_index: frame + 1,
          completed_tiles: 3,
          total_tiles: 80,
          total_frames: 288,
        },
      });
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' })).toBeTruthy();
    expect(api.cancelJobs).not.toHaveBeenCalled();
  });

  it('counts a finished part of under a second in frames', async () => {
    const user = await mountWith(runningVideoSnapshot({ frames_processed: 2 }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' });
    expect(dialog.textContent).toContain('2 of 288 frames are finished.');
    expect(dialog.textContent).not.toContain('0:00');
  });

  it('asks for a video-model job (SeedVR) too', async () => {
    const snap = runningVideoSnapshot();
    snap.jobs[0].model_id = snap.catalog.video_models[0]?.model_id ?? 'seedvr2_3b';
    snap.runtime.video_memory = {
      peak_bytes: 1,
    } as unknown as AppSnapshot['runtime']['video_memory'];
    const user = await mountWith(snap);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' })).toBeTruthy();
  });

  it('Discard and Keep finished part call cancelJobs with keepPartial false/true and save preference when Dont ask again is ticked', async () => {
    const user = await mountWith(runningVideoSnapshot());
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' });
    await user.click(within(dialog).getByRole('button', { name: 'Discard' }));
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
    expect(api.setPreference).not.toHaveBeenCalled();

    cleanup();
    api.cancelJobs.mockClear();
    api.setPreference.mockClear();

    const user2 = await mountWith(runningVideoSnapshot());
    await user2.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog2 = await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' });
    await user2.click(within(dialog2).getByRole('checkbox', { name: "Don't ask again" }));
    await user2.click(within(dialog2).getByRole('button', { name: 'Keep finished part' }));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('stopped_job_result', 'keep'),
    );
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(true));
  });

  it('opens the modal for Cancel runs for this file on an active keepable video in a queue', async () => {
    const snap = runningVideoSnapshot();
    const second = { ...video('clip2'), name: 'second.mp4' };
    snap.media.push(second);
    snap.jobs.push({
      id: 'video-job-2',
      media_id: 'clip2',
      media_name: 'second.mp4',
      media_kind: 'video',
      status: 'queued',
      progress: 0,
      output_path: '',
      error: '',
      created_at: 2,
    });
    const user = await mountWith(snap);
    await user.click(await screen.findByRole('button', { name: 'Cancel runs for this file' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop alpine-lake.mp4?' });
    await user.click(within(dialog).getByRole('checkbox', { name: "Don't ask again" }));
    await user.click(within(dialog).getByRole('button', { name: 'Discard' }));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('stopped_job_result', 'discard'),
    );
    await waitFor(() => expect(api.cancelJobsForMedia).toHaveBeenCalledWith('clip', false));
  });

  it('cancels at once without modal for photos, 0 finished frames, FFV1-master, temporal engines, or keep/discard settings', async () => {
    // Photo job cancels at once.
    const photoSnap = readySnapshot([image('photo', true)]);
    photoSnap.settings.stopped_job_result = 'ask';
    photoSnap.runtime.active_job_id = 'img-1';
    photoSnap.jobs = [
      {
        id: 'img-1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        progress: 50,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    let user = await mountWith(photoSnap);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
    cleanup();
    api.cancelJobs.mockClear();

    // 0 finished frames cancels at once.
    user = await mountWith(runningVideoSnapshot({ frames_processed: 0 }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
    cleanup();
    api.cancelJobs.mockClear();

    // Non-keepable video (FFV1-master or temporal) cancels at once.
    user = await mountWith(runningVideoSnapshot({ can_keep_partial: false }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
    cleanup();
    api.cancelJobs.mockClear();

    // Setting 'keep' cancels at once with keepPartial true.
    const keepSnap = runningVideoSnapshot();
    keepSnap.settings.stopped_job_result = 'keep';
    user = await mountWith(keepSnap);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(true));
    cleanup();
    api.cancelJobs.mockClear();

    // Setting 'discard' cancels at once with keepPartial false.
    const discardSnap = runningVideoSnapshot();
    discardSnap.settings.stopped_job_result = 'discard';
    user = await mountWith(discardSnap);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
  });
});

describe('Stopping a running photo', () => {
  function runningPhotoSnapshot(overrides: Partial<AppSnapshot['runtime']> = {}) {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.stopped_job_result = 'ask';
    snapshot.runtime = {
      ...snapshot.runtime,
      active_job_id: 'img-1',
      progress: 30,
      can_keep_partial: true,
      ...overrides,
    };
    snapshot.jobs = [
      {
        id: 'img-1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        progress: 30,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    return snapshot;
  }
  /** The engine's tile count, as the window receives it (one pulse per 100 ms is kept). */
  async function reportTiles(completed: number, total: number, unit?: string): Promise<void> {
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    emitWorker({
      type: 'progress',
      data: {
        job_id: 'img-1',
        percentage: 30,
        completed_tiles: completed,
        total_tiles: total,
        ...(unit ? { unit } : {}),
      },
    });
    await new Promise((resolve) => setTimeout(resolve, 150));
  }

  it('asks once a tile is finished, says how many are, and keeps or discards as answered', async () => {
    const user = await mountWith(runningPhotoSnapshot());
    await reportTiles(12, 40);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop photo.png?' });
    expect(dialog.textContent).toContain(
      '12 of 40 tiles are finished. If you keep it, the photo is saved at full size with the rest left as in the original.',
    );
    expect(api.cancelJobs).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole('button', { name: 'Keep finished part' }));
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(true));
    expect(api.setPreference).not.toHaveBeenCalled();
  });

  it('says "is" of a single finished tile', async () => {
    const user = await mountWith(runningPhotoSnapshot());
    await reportTiles(1, 40);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop photo.png?' });
    expect(dialog.textContent).toContain('1 of 40 tiles is finished. If you keep it,');
  });

  it('keeps the tile count through a refresh of the snapshot, which has none', async () => {
    const user = await mountWith(runningPhotoSnapshot());
    await reportTiles(3, 40);
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await new Promise((resolve) => setTimeout(resolve, 150));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop photo.png?' });
    expect(dialog.textContent).toContain('3 of 40 tiles are finished.');
    await user.click(within(dialog).getByRole('button', { name: 'Discard' }));
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
  });

  it('cancels at once before the first tile, for the steps of an edit, and when the host cannot keep a photo', async () => {
    // No tile is finished yet: there is nothing to keep.
    let user = await mountWith(runningPhotoSnapshot());
    await reportTiles(0, 40);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
    cleanup();
    api.cancelJobs.mockClear();
    api.listenForWorker.mockClear();

    // An Edit counts steps, not tiles.
    user = await mountWith(runningPhotoSnapshot());
    await reportTiles(12, 40, 'steps');
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
    cleanup();
    api.cancelJobs.mockClear();
    api.listenForWorker.mockClear();

    // A host that does not keep photos says nothing, or says no.
    for (const can_keep_partial of [undefined, false]) {
      user = await mountWith(runningPhotoSnapshot({ can_keep_partial }));
      await reportTiles(12, 40);
      await user.click(screen.getByRole('button', { name: 'Cancel' }));
      expect(screen.queryByRole('dialog')).toBeNull();
      await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
      cleanup();
      api.cancelJobs.mockClear();
      api.listenForWorker.mockClear();
    }
  });

  /** A stage starts, as the window hears it; `primary` marks the main model's. */
  async function startStage(index: number, step: string, primary: boolean): Promise<void> {
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    emitWorker({
      type: 'stage_started',
      data: { job_id: 'img-1', stage_index: index, stage_count: 3, step, primary },
    });
    await new Promise((resolve) => setTimeout(resolve, 150));
  }

  it('offers the photo without the steps still to run once the main model is done', async () => {
    const user = await mountWith(runningPhotoSnapshot());
    await startStage(0, 'upscale', true);
    await reportTiles(40, 40);
    await startStage(1, 'sharpen', false);
    await reportTiles(0, 0);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop photo.png?' });
    expect(dialog.textContent).toContain(
      'The main model is done. If you keep it, the photo is saved without the steps still to run.',
    );
    expect(dialog.textContent).not.toContain('tiles');
    await user.click(within(dialog).getByRole('button', { name: 'Keep finished part' }));
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(true));
  });

  it('cancels at once during a step before the main model, whatever tiles it counts', async () => {
    const user = await mountWith(runningPhotoSnapshot());
    await startStage(0, 'noise', false);
    await reportTiles(3, 4);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
  });

  it('follows the saved answer without asking', async () => {
    const keep = runningPhotoSnapshot();
    keep.settings.stopped_job_result = 'keep';
    let user = await mountWith(keep);
    await reportTiles(12, 40);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(true));
    cleanup();
    api.cancelJobs.mockClear();
    api.listenForWorker.mockClear();

    const discard = runningPhotoSnapshot();
    discard.settings.stopped_job_result = 'discard';
    user = await mountWith(discard);
    await reportTiles(12, 40);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
  });

  it('says what was kept when the stopped photo is saved, not that it finished', async () => {
    const current = runningPhotoSnapshot();
    current.settings.stopped_job_result = 'keep';
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    render(App);
    const user = userEvent.setup();
    const strong = () => document.querySelector('.status-copy strong')?.textContent ?? '';
    await waitFor(() => expect(strong()).toMatch(/^Ready/));
    await reportTiles(12, 40);
    // The host marks the job as stopping and, once the engine has saved the part, as completed.
    api.cancelJobs.mockImplementation(async () => {
      current.jobs[0].status = 'cancelling';
    });
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(strong()).toBe('Stopping…'));
    current.runtime.active_job_id = '';
    current.jobs[0] = { ...current.jobs[0], status: 'completed', output_path: '/out/photo.png' };
    (api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void)({
      type: 'job_completed',
      data: {
        job_id: 'img-1',
        output_path: '/out/photo_partial.png',
        partial: true,
        finished_tiles: Array.from({ length: 12 }, (_, index) => [index * 256, 0, 256, 256]),
        total_tiles: 40,
      },
    });
    await waitFor(() => expect(strong()).toBe('Stopped, kept 12 of 40 tiles'));
    await waitFor(() =>
      expect(document.querySelector('.status-detail')!.textContent).toBe(
        'Stopped. 0 of 1 finished, 1 kept unfinished.',
      ),
    );
  });

  it('updates the open stop dialog live from tile_update and progress and omits the 8 s kill promise while saving kept tiles', async () => {
    const current = runningPhotoSnapshot();
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    render(App);
    const user = userEvent.setup();
    await waitFor(() => expect(api.listenForWorker).toHaveBeenCalled());
    await reportTiles(26, 96);
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop photo.png?' });
    expect(dialog.textContent).toContain('26 of 96 tiles are finished.');

    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    // Fast edge tiles emit tile_update even when progress is sampled away within 100 ms.
    emitWorker({
      type: 'tile_update',
      data: {
        job_id: 'img-1',
        phase: 'completed',
        completed_tiles: 28,
        total_tiles: 96,
        output_x: 0,
        output_y: 0,
        output_width: 64,
        output_height: 256,
        image_width: 2560,
        image_height: 1920,
      },
    });
    await waitFor(() => expect(dialog.textContent).toContain('28 of 96 tiles are finished.'));
    // A sampled progress pulse older than the tile must not move the count backwards.
    await reportTiles(27, 96);
    expect(dialog.textContent).toContain('28 of 96 tiles are finished.');

    emitWorker({
      type: 'progress',
      data: { job_id: 'img-1', percentage: 30, completed_tiles: 29, total_tiles: 96 },
    });
    await waitFor(() => expect(dialog.textContent).toContain('29 of 96 tiles are finished.'));

    api.cancelJobs.mockImplementation(async () => {
      current.jobs[0].status = 'cancelling';
      current.runtime.status_title = 'Cancelling';
      current.runtime.status_detail = 'Finishing the current step and saving the finished part…';
    });
    await user.click(within(dialog).getByRole('button', { name: 'Keep finished part' }));
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Stopping…'),
    );
    const stoppingText = document.querySelector('.status-detail')?.textContent ?? '';
    expect(stoppingText).toContain('saving the finished part');
    expect(stoppingText).not.toContain('up to 8 s');

    current.runtime.active_job_id = '';
    current.jobs[0] = {
      ...current.jobs[0],
      status: 'completed',
      output_path: '/out/photo_partial.png',
    };
    emitWorker({
      type: 'job_completed',
      data: {
        job_id: 'img-1',
        output_path: '/out/photo_partial.png',
        partial: true,
        finished_tiles: Array.from({ length: 31 }, (_, index) => [index * 256, 0, 256, 256]),
        total_tiles: 96,
      },
    });
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe(
        'Stopped, kept 31 of 96 tiles',
      ),
    );
  });

  it('tells why nothing can be kept in the status bar when a multi-step photo is cancelled during step 1 with Ask', async () => {
    const current = runningPhotoSnapshot();
    current.settings.stopped_job_result = 'ask';
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    render(App);
    const user = userEvent.setup();
    await waitFor(() => expect(api.listenForWorker).toHaveBeenCalled());
    await startStage(0, 'jpeg', false);
    await reportTiles(3, 4);

    api.cancelJobs.mockImplementation(async () => {
      current.jobs[0].status = 'cancelling';
      current.runtime.status_title = 'Cancelling';
    });
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));
    await waitFor(() =>
      expect(document.querySelector('.status-detail')?.textContent).toContain(
        'Nothing can be kept before the main model starts.',
      ),
    );

    current.runtime.active_job_id = '';
    current.runtime.status_title = 'Cancelled';
    current.runtime.status_detail = 'Temporary output was cleaned up.';
    current.jobs = [{ ...current.jobs[0], status: 'cancelled', progress: 0 }];
    (api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void)({
      type: 'job_cancelled',
      data: { job_id: 'img-1' },
    });
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Cancelled'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toContain(
      'Nothing can be kept before the main model starts.',
    );
  });

  it('keeps Interrupted title and hides stop notes for items not part of the stop, and clears stop notes on the next stop', async () => {
    const current = readySnapshot([image('p1', true), image('p2'), image('p3')]);
    current.settings.task = 'upscale';
    current.settings.stopped_job_result = 'ask';
    current.runtime.active_job_id = 'j2';
    current.runtime.status_title = 'Processing';
    current.runtime.status_detail = 'Running step 1…';
    current.runtime.main_model = 'waiting';
    current.jobs = [
      {
        id: 'j0',
        media_id: 'p1',
        media_name: 'p1.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/p1_old.png',
        error: '',
        created_at: 1000,
        elapsed_seconds: 12,
      },
      {
        id: 'j1',
        media_id: 'p1',
        media_name: 'p1.png',
        media_kind: 'image',
        status: 'interrupted',
        progress: 20,
        output_path: '',
        error: 'The desktop host stopped before the job finished.',
        created_at: 2000,
      },
      {
        id: 'j2',
        media_id: 'p2',
        media_name: 'p2.png',
        media_kind: 'image',
        status: 'running',
        progress: 10,
        output_path: '',
        error: '',
        created_at: 2000,
      },
      {
        id: 'j3',
        media_id: 'p3',
        media_name: 'p3.png',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 2000,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(current));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media = current.media.map((item) => ({ ...item, selected: item.id === id }));
    });
    render(App);
    const user = userEvent.setup();
    await waitFor(() => expect(api.listenForWorker).toHaveBeenCalled());

    api.cancelJobs.mockImplementation(async () => {
      current.jobs = current.jobs.map((job) =>
        job.id === 'j2'
          ? { ...job, status: 'cancelling' }
          : job.id === 'j3'
            ? { ...job, status: 'cancelled' }
            : job,
      );
      current.runtime.status_title = 'Cancelling';
    });
    await user.click(screen.getByRole('button', { name: 'Cancel queue' }));
    await waitFor(() => expect(api.cancelJobs).toHaveBeenCalledWith(false));

    current.runtime.active_job_id = '';
    current.runtime.status_title = 'Cancelled';
    current.runtime.status_detail = 'Temporary output was cleaned up.';
    current.runtime.main_model = '';
    current.jobs = current.jobs.map((job) =>
      job.id === 'j2' || job.id === 'j3' ? { ...job, status: 'cancelled', progress: 0 } : job,
    );
    (api.listenForStateChange.mock.calls[0][0] as () => void)();

    // p1 was Interrupted before this stop and still has an older completed output:
    // its status title must be Interrupted and it must not show the cancel note.
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Interrupted'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toBe(
      'LocalSR closed before this job finished.',
    );

    // p2 was the active job stopped before the main model started: it keeps the cannot-keep note.
    await user.click(screen.getAllByRole('button', { name: /p2\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Cancelled'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toBe(
      'Nothing can be kept before the main model starts.',
    );

    // p3 was queued in the same stop, never started: it shows the stopped summary (0 of 2),
    // not p2's cannot-keep note and not counting p1's earlier interrupted job.
    await user.click(screen.getAllByRole('button', { name: /p3\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.status-detail')?.textContent).toBe(
        'Stopped. 0 of 2 finished.',
      ),
    );

    // A later stop where Discard is chosen must clear the previous cannot-keep note.
    current.runtime.active_job_id = 'j4';
    current.runtime.status_title = 'Processing';
    current.runtime.status_detail = 'Running main model…';
    current.runtime.main_model = 'running';
    current.runtime.can_keep_partial = true;
    current.runtime.tiles_completed = 2;
    current.runtime.tiles_total = 10;
    current.jobs = [
      ...current.jobs,
      {
        id: 'j4',
        media_id: 'p3',
        media_name: 'p3.png',
        media_kind: 'image',
        status: 'running',
        progress: 20,
        output_path: '',
        error: '',
        created_at: 3000,
      },
    ];
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toContain('Processing'),
    );

    api.cancelJobs.mockImplementation(async () => {
      current.jobs = current.jobs.map((job) =>
        job.id === 'j4' ? { ...job, status: 'cancelling' } : job,
      );
      current.runtime.status_title = 'Cancelling';
    });
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Discard' }));
    await waitFor(() => expect(api.cancelJobs).toHaveBeenLastCalledWith(false));

    current.runtime.active_job_id = '';
    current.runtime.status_title = 'Cancelled';
    current.runtime.main_model = '';
    current.jobs = current.jobs.map((job) =>
      job.id === 'j4' ? { ...job, status: 'cancelled', progress: 0 } : job,
    );
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Cancelled'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toBe('Stopped. 0 of 1 finished.');
  });
});

describe('Size decides', () => {
  const lastSaved = (): UiSettings => api.saveSettings.mock.calls.at(-1)![0] as UiSettings;

  it('switches photo between 4×, Same size (with and without fixes) and 2×', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);

    // Noise ticked, Size -> Same size: Content disabled, Upscale row gone, last row Fix noise, Restore selected.
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'denoise',
        output_scale: 1,
        selected_model_id: 'denoise_realplksr_1x',
      }),
    );
    const contentSame = green2Content();
    expect(contentSame.getAttribute('title')).toBe(
      'Content chooses the upscaler. Nothing is enlarged at Same size.',
    );
    expect(contentSame.disabled).toBe(true);
    await openGreen2Advanced(user);
    expect(within(screen.getByRole('list', { name: 'Stages' })).queryByText(/Upscale/)).toBeNull();
    expect(within(screen.getByRole('list', { name: 'Stages' })).getByText('Noise')).toBeTruthy();
    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: 'Quick' }).getAttribute('title')).toContain(
      'Faster models',
    );
    expect(screen.getByRole('button', { name: 'Best' }).getAttribute('title')).toContain(
      'Slower, more careful models',
    );
    expect(screen.getByRole('button', { name: 'Restore selected' })).toBeTruthy();

    // Untick Noise at Same size: nothing to run, Start disabled, no card download lines, no header Change….
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        fix_stages: [],
        selected_model_id: '',
      }),
    );
    expect((screen.getByRole('checkbox', { name: 'Noise' }) as HTMLInputElement).checked).toBe(
      false,
    );
    expect(
      screen.getByText('Nothing to run. Pick what to fix, or choose a larger size.'),
    ).toBeTruthy();
    const startBtn = screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(true);
    expect(document.querySelectorAll('.recipe-grid small')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: 'Change…' })).toBeNull();

    // Tick Blur: Start enabled, row Fix blur, selected_model_id nafnet_reds_deblur.
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'nafnet_reds_deblur',
      }),
    );
    expect(startBtn.disabled).toBe(false);
    await openGreen2Advanced(user);
    expect(within(screen.getByRole('list', { name: 'Stages' })).getByText('Blur')).toBeTruthy();
    await user.keyboard('{Escape}');

    // Size -> 2×: Blur stays ticked, Content enabled again, row Upscale 2×.
    await user.click(screen.getByRole('radio', { name: '2×' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'upscale',
        output_scale: 2,
        fixes: ['blur'],
      }),
    );
    const content2x = green2Content();
    expect(content2x.disabled).toBe(false);
    expect([...content2x.options].map((option) => option.textContent?.trim())).toEqual(
      expect.arrayContaining([
        expect.stringMatching(/^Photo/),
        expect.stringMatching(/^Illustration/),
      ]),
    );
    await openGreen2Advanced(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('Upscale 2×'),
    ).toBeTruthy();
    await user.keyboard('{Escape}');

    // Best then Illustration at 2× keep output_scale at 2.
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await waitFor(() => expect(lastSaved()).toMatchObject({ quality: 'best', output_scale: 2 }));
    await user.selectOptions(green2Content(), 'illustration');
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({ content: 'illustration', output_scale: 2 }),
    );
  });

  it('clamps scale to a 2× upscaler and disables 3× and 4× with a tooltip', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    const library = await openGreen2UpscalerLibrary(user);
    await user.click(within(library).getByRole('button', { name: /Real-ESRGAN ×2/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'realesrgan_x2plus',
        output_scale: 2,
      }),
    );
    for (const label of ['3×', '4×']) {
      const radio = screen.getByRole('radio', { name: label }) as HTMLButtonElement;
      expect(radio.disabled).toBe(true);
      expect(radio.getAttribute('title')).toBe('This model enlarges up to 2×.');
    }
  });

  async function useInLibrary(user: ReturnType<typeof userEvent.setup>, rowName: RegExp) {
    await openFromUpscalerRow(user);
    const library = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('button', { name: rowName }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
  }
  const fixStageModels = () =>
    Object.fromEntries(lastSaved().fix_stages.map((stage) => [stage.fix, stage.model_id]));

  it('an upscaler chosen for this job keeps Quick pressed and comes back after Same size', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'hat_l_x4_imagenet',
        quality: 'quick',
      }),
    );
    expect(screen.getByRole('button', { name: /^Quick/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() => expect(fixStageModels().noise).toBeTruthy());
    expect(lastSaved()).toMatchObject({ selected_model_id: 'hat_l_x4_imagenet', quality: 'quick' });

    // Same size keeps Quick, and Quick's own fix model.
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'denoise',
        quality: 'quick',
        selected_model_id: 'denoise_realplksr_1x',
      }),
    );

    // Back to 4× brings the upscaler chosen for this job.
    await user.click(screen.getByRole('radio', { name: '4×' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'upscale',
        output_scale: 4,
        quality: 'quick',
        selected_model_id: 'hat_l_x4_imagenet',
      }),
    );

    // Pressing Quick forgets it, also at Same size and back.
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await user.click(screen.getByRole('radio', { name: '4×' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'upscale',
        quality: 'quick',
        selected_model_id: 'localsr_quick_x4_v1',
      }),
    );
  });

  it("a fix ticked after an upscaler pick takes Quick's model, not Best's", async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() => expect(fixStageModels().noise).toBe('denoise_realplksr_1x'));
    expect(lastSaved().quality).toBe('quick');
  });

  it('an upscaler pick at 2× keeps 2×', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await user.click(screen.getByRole('radio', { name: '2×' }));
    await waitFor(() => expect(lastSaved().output_scale).toBe(2));
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        selected_model_id: 'hat_l_x4_imagenet',
        output_scale: 2,
        quality: 'quick',
      }),
    );
  });

  it('pressing Quick again forgets the picks, and Best does too', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await waitFor(() => expect(lastSaved().selected_model_id).toBe('hat_l_x4_imagenet'));
    // The pressed segment too.
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await waitFor(() => expect(lastSaved().selected_model_id).toBe('localsr_quick_x4_v1'));
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await waitFor(() => expect(lastSaved().selected_model_id).toBe('hat_l_x4_imagenet'));
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await waitFor(() => expect(lastSaved().quality).toBe('best'));
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await waitFor(() => expect(lastSaved()).toMatchObject({ quality: 'quick' }));
    expect(lastSaved().selected_model_id).toBe('localsr_quick_x4_v1');
  });

  const changedLine = () => document.querySelector('.changed-line') as HTMLElement | null;

  it('the line counts the picks in the plan', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    // No pick: no line.
    expect(green2CustomLine()).toBeNull();
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await waitFor(() => expect(green2CustomLine()).not.toBeNull());
    expect(green2CustomLine()!.textContent).toContain('1 custom');
    expect(green2CustomLine()!.getAttribute('title')).toBe(
      'Upscaler: HAT-L ×4 ImageNet in place of LocalSR Photo S',
    );
    // A pick holds through ticking another fix, and the count stays.
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() => expect(fixStageModels().noise).toBe('denoise_realplksr_1x'));
    expect(green2CustomLine()!.textContent).toContain('1 custom');
    // Pressing Best is a Quality press: the picks are forgotten and the line goes.
    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await waitFor(() => expect(green2CustomLine()).toBeNull());
  });

  it('Reset removes them and the line', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await waitFor(() => expect(green2CustomLine()).not.toBeNull());
    const reset = within(green2CustomLine()!).getByRole('button', {
      name: 'Reset custom models to preset',
    });
    expect(reset.getAttribute('title')).toBe("Back to Quick's models");
    expect(reset.textContent).toBe('Reset');
    await user.click(reset);
    await waitFor(() => expect(lastSaved().selected_model_id).toBe('localsr_quick_x4_v1'));
    expect(green2CustomLine()).toBeNull();
    expect(screen.getByRole('button', { name: /^Quick/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
  });

  it('the marked row carries its hidden text, its title and the preset name', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await waitFor(() => expect(green2UpscalerName()?.querySelector('.pick-mark')).not.toBeNull());
    const row = green2UpscalerName()!;
    expect(row.textContent).toContain('HAT-L ×4 ImageNet');
    expect(row.querySelector('.visually-hidden')!.textContent).toBe(', chosen by you');
    expect(row.getAttribute('title')).toBe('Chosen by you. Quick uses LocalSR Photo S.');
    // An unchanged row has no mark.
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    const noise = await within(screen.getByRole('group', { name: 'Clean up' })).findByRole(
      'button',
      {
        name: 'RealPLKSR Denoise',
      },
    );
    expect(noise.querySelector('.pick-mark')).toBeNull();
  });

  it('says Custom model, chosen by you, with Reset to Best, when neither segment is pressed', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = 'hat_l_x4_imagenet';
    await mountWith(snapshot);
    const line = green2CustomLine()!;
    expect(line.querySelector('span')!.textContent?.trim()).toBe('Custom model');
    expect(line.getAttribute('title')).toBe('Chosen by you. Pick Quick or Best to go back.');
    // The new panel offers Reset here too: it goes back to Best's models.
    const reset = within(line).getByRole('button', { name: 'Reset custom models to preset' });
    expect(reset.getAttribute('title')).toBe('Switch back to automatic preset models');
  });

  it('forgets a pick that was saved before a restart: only a live pick is counted', async () => {
    // What a pick leaves in the saved settings after a restart: another model in the plan,
    // no pick behind it.
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.quality = 'quick';
    snapshot.settings.selected_model_id = 'hat_l_x4_imagenet';
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }];
    snapshot.settings.fixes = ['noise'];
    await mountWith(snapshot);
    expect(changedLine()).toBeNull();
    expect(document.querySelector('.pick-mark')).toBeNull();
  });

  it('nothing is written to preset_pins', async () => {
    const user = await mountWith(readySnapshot([image('photo', true)]));
    await useGreen2Upscaler(user, /HAT-L ×4 ImageNet/);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await user.click(screen.getByRole('radio', { name: '4×' }));
    await waitFor(() => expect(lastSaved().selected_model_id).toBe('hat_l_x4_imagenet'));
    for (const call of api.saveSettings.mock.calls) {
      expect((call[0] as UiSettings).preset_pins).toEqual({});
    }
  });

  it("a recipe's own models hold through a later tick", async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.recipes = [
      {
        id: 'scunet',
        name: 'Scunet',
        task: 'upscale',
        quality: 'quick',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 8,
        precision: 'fp32',
        safe_memory: false,
        fixes: ['noise'],
        stages: [
          { kind: 'restore', model_id: 'scunet_color_real_psnr', fix: 'noise' },
          { kind: 'upscale', model_id: 'localsr_quick_x4_v1' },
        ],
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: /^Scunet/ }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull());
    await waitFor(() => expect(fixStageModels().noise).toBe('scunet_color_real_psnr'));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() => expect(Object.keys(fixStageModels())).toContain('blur'));
    // Quick would have chosen RealPLKSR Denoise: the recipe's model held.
    expect(fixStageModels().noise).toBe('scunet_color_real_psnr');
    expect(lastSaved().quality).toBe('quick');
    // Pressing Quick forgets it.
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await waitFor(() => expect(fixStageModels().noise).toBe('denoise_realplksr_1x'));
  }, 20_000);

  it('switches fix models between Quick and Best, shows Same size downloads, and honours Use for Noise · Quick', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    for (const id of ['denoise_realplksr_1x', 'nafnet_sidd_width64']) {
      snapshot.catalog.models.find((m) => m.model_id === id)!.installed = false;
    }
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    expect(
      screen
        .getByRole('button', { name: /^Quick/ })
        .getAttribute('title')
        ?.includes('30 MB download'),
    ).toBeTruthy();
    expect(
      screen
        .getByRole('button', { name: /^Best/ })
        .getAttribute('title')
        ?.includes('464 MB download'),
    ).toBeTruthy();

    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('NAFNet SIDD Width64'),
    ).toBeTruthy();
    await user.keyboard('{Escape}');

    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('RealPLKSR Denoise'),
    ).toBeTruthy();

    // Pin SCUNet Color for Noise · Quick, switch Best -> Quick, then Back to the default.
    let library = await openRestoreLibrary(user);
    await user.click(within(library).getByRole('button', { name: /SCUNet Color/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for Noise · Quick' }));
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('SCUNet Color'),
    ).toBeTruthy();
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText(/Your pick/),
    ).toBeTruthy();
    await user.keyboard('{Escape}');

    await user.click(screen.getByRole('button', { name: /^Best/ }));
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('NAFNet SIDD Width64'),
    ).toBeTruthy();
    await user.keyboard('{Escape}');

    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('SCUNet Color'),
    ).toBeTruthy();

    library = await openRestoreLibrary(user);
    await user.click(within(library).getByRole('button', { name: 'Back to the default' }));
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('RealPLKSR Denoise'),
    ).toBeTruthy();
    expect(lastSaved().preset_pins).toEqual({});
  });

  it('handles video Same size with interpolation only and all video options off', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.catalog.interpolation_models.forEach((m) => (m.installed = true));
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      output_scale: 4,
      video_clean_audio: false,
      deflicker: false,
      video_interpolation: 'off',
    });
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    const startBtn = screen.getByRole('button', {
      name: 'Start selected video',
    }) as HTMLButtonElement;
    expect((screen.getByRole('checkbox', { name: 'Noise' }) as HTMLInputElement).checked).toBe(
      false,
    );
    expect(startBtn.disabled).toBe(true);
    expect(
      screen.getByText(
        'Nothing to run. Pick what to fix, or turn on De-flicker, Frame rate or Clean up audio.',
      ),
    ).toBeTruthy();

    await user.selectOptions(screen.getByLabelText('Frames'), 'x2:after_upscale');
    await waitFor(() => expect(startBtn.disabled).toBe(false));
    await user.click(startBtn);
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs.mock.calls.at(-1)![0]).toMatchObject({
      task: 'video',
      video_task: 'denoise',
      model_id: '',
      fix_stages: [],
      video_interpolation: 'x2',
    });
  });

  it('keeps 2× and Same size across a round trip through Edit', async () => {
    const snapshot = editSnapshot(36);
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('radio', { name: '2×' }));
    await chooseTask(user, /^Edit$/);
    await chooseTask(user, /^Upscale & restore$/);
    await waitFor(() => expect(lastSaved()).toMatchObject({ task: 'upscale', output_scale: 2 }));
    expect(screen.getByRole('radio', { name: '2×' }).getAttribute('aria-checked')).toBe('true');

    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await chooseTask(user, /^Edit$/);
    await chooseTask(user, /^Upscale & restore$/);
    await waitFor(() => expect(lastSaved()).toMatchObject({ task: 'denoise', output_scale: 1 }));
    expect(screen.getByRole('radio', { name: 'Same size' }).getAttribute('aria-checked')).toBe(
      'true',
    );
  });

  it('applies a task: denoise recipe and migrates loaded no-chip photo denoise settings', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.recipes = [
      {
        id: 'denoise-r',
        name: 'Clean photo',
        task: 'denoise',
        quality: 'quick',
        model_id: 'denoise_realplksr_1x',
        output_scale: 1,
        tile_size: 256,
        halo: 8,
        precision: 'fp16',
        safe_memory: false,
        fixes: ['noise'],
        stages: [{ kind: 'restore', model_id: 'denoise_realplksr_1x', fix: 'noise' }],
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    const recipeBtn = screen.getByRole('button', { name: /^Clean photo/ });
    expect(recipeBtn.textContent).toContain('Noise');
    await user.click(recipeBtn);
    expect(screen.getByRole('radio', { name: 'Same size' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    cleanup();

    const loaded = readySnapshot([image('photo', true)]);
    Object.assign(loaded.settings, {
      task: 'denoise',
      output_scale: 1,
      selected_model_id: 'denoise_realplksr_1x',
      fixes: [],
      fix_stages: [],
    });
    const loadedUser = await mountWith(loaded);
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        task: 'denoise',
        fixes: ['noise'],
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      }),
    );
    expect((screen.getByRole('checkbox', { name: 'Noise' }) as HTMLInputElement).checked).toBe(
      true,
    );
    await openAdvancedSettings(loadedUser);
    expect(within(screen.getByRole('list', { name: 'Stages' })).getByText('Noise')).toBeTruthy();
    await loadedUser.keyboard('{Escape}');
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('shows scale and target choices in Size when SeedVR2 is chosen', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    const user = await mountWith(snapshot);
    const library = await openGreen2UpscalerLibrary(user);
    // SeedVR2-3B is what Quick takes for a video now; the 7B one is chosen by hand.
    await user.click(within(library).getByRole('button', { name: /^SeedVR2-7B\d quantisations/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));

    // The scales and the shorter-edge targets now sit in Size: 2×, 3×, 4× and the Target popover.
    const size = await screen.findByRole('radiogroup', { name: 'Size' });
    expect(
      within(size)
        .getAllByRole('radio')
        .map((radio) => radio.textContent?.trim()),
    ).toEqual(['2×', '3×', '4×', 'Target ▾']);
    await user.click(within(size).getByRole('radio', { name: '3×' }));
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({ output_scale: 3, video_target_resolution: 0 }),
    );
    await user.click(within(size).getByRole('radio', { name: /^Target/ }));
    const target = screen.getByRole('group', { name: 'Target resolution' });
    expect(
      within(target)
        .getAllByRole('button')
        .map((button) => button.textContent),
    ).toEqual(['256p', '512p', '720p', '1080p', '1440p', '2160p']);
    await user.click(within(target).getByRole('button', { name: '512p' }));
    await waitFor(() => expect(lastSaved()).toMatchObject({ video_target_resolution: 512 }));
    expect(
      screen.getAllByTitle(
        'Chosen by you. Fix, Same size, De-flicker and Frame rate need a frame-by-frame model: pick Quick or Best to go back.',
      ),
    ).toHaveLength(2);
  });
});

describe('host job plan client in App', () => {
  it('shows an error with Try again, disables Start, and recovers when Try again succeeds', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.selected_model_id = 'span_photo_x4';
    planFetch.mock.mockRejectedValueOnce(new Error('host unavailable'));

    const user = await mountWith(snapshot);
    const note = await screen.findByText('Could not work out the plan.');
    expect(note.getAttribute('role')).toBe('status');
    expect(note.getAttribute('title')).toBe('host unavailable');

    const startBtn = screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(true);
    expect(startBtn.title).toBe('Could not work out the plan. Try again.');
    expect(api.recordFrontendError).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(startBtn.disabled).toBe(false));
    expect(screen.queryByText('Could not work out the plan.')).toBeNull();
    await openAdvancedSettings(user);
    expect(
      within(screen.getByRole('list', { name: 'Stages' })).getByText('Upscale 4×'),
    ).toBeTruthy();
  });

  it('waits for a pending plan before calling startJobs once when Start is clicked', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.selected_model_id = 'span_photo_x4';

    const user = await mountWith(snapshot);
    await waitFor(() => expect(green2PlanLine()).toBe('Upscale 4×'));

    let resolveNext!: (stages: import('./lib/plan').PlanStage[]) => void;
    const pending = new Promise<import('./lib/plan').PlanStage[]>((resolve) => {
      resolveNext = resolve;
    });
    const baseImpl = planFetch.defaultImpl!;
    planFetch.mock.mockImplementationOnce(() => pending);

    await user.click(screen.getByRole('radio', { name: '2×' }));
    const startBtn = screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(false);

    await user.click(startBtn);
    expect(api.startJobs).not.toHaveBeenCalled();

    const nextStages = await baseImpl(
      snapshot,
      { ...snapshot.settings, output_scale: 2 },
      { has_audio: false },
    );
    resolveNext(nextStages);

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs.mock.calls[0][0]).toMatchObject({ output_scale: 2 });
  });
});

describe('Enhance panel head, Recipes menu, and Task row', () => {
  it('shows Recipes in the head instead of Quick · Photo · 4×, and Locked while running when busy', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    expect(screen.queryByText('Quick · Photo · 4×')).toBeNull();
    const trigger = screen.getByRole('button', { name: 'Recipes' });
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(trigger.hasAttribute('aria-haspopup')).toBe(false);

    await user.click(trigger);
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    const menu = screen.getByRole('group', { name: 'Recipes' });
    expect(trigger.getAttribute('aria-controls')).toBe(menu.id);
    // With nothing of your own the menu lists the workflows that fit.
    expect(within(menu).getByRole('button', { name: /^Old scan/ })).toBeTruthy();
    expect(within(menu).queryByText('No recipes yet.')).toBeNull();

    cleanup();
    const running = readySnapshot([image('photo', true)]);
    running.runtime.active_job_id = 'job-1';
    await mountWith(running);
    expect(screen.getByText('Locked while running')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Recipes' })).toBeNull();
  });

  it('opens Recipes with a saved recipe, applies and closes, saves on Enter, cancels field on Escape, and has no delete button', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.recipes = [
      {
        id: 'phone',
        name: 'Phone photos',
        task: 'upscale',
        model_id: 'span_photo_x4',
        output_scale: 4,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: true,
      },
    ];
    const user = await mountWith(snapshot);
    const trigger = screen.getByRole('button', { name: 'Recipes' });

    // Keyboard open moves focus inside; Escape closes and returns focus to the trigger.
    trigger.focus();
    await user.keyboard('{Enter}');
    const menu = screen.getByRole('group', { name: 'Recipes' });
    const phoneBtn = within(menu).getByRole('button', { name: /^Phone photos/ });
    expect(phoneBtn.textContent).toContain('Upscale 4×');
    expect(within(menu).queryByRole('button', { name: /^Delete / })).toBeNull();
    expect(within(menu).getByRole('button', { name: 'Browse recipes…' })).toBeTruthy();
    expect(document.activeElement).toBe(phoneBtn);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull();
    expect(document.activeElement).toBe(trigger);

    // Clicking the recipe applies it and closes the menu.
    await user.click(trigger);
    await user.click(screen.getByRole('button', { name: /^Phone photos/ }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          selected_model_id: 'span_photo_x4',
          precision: 'fp16',
        }),
      ),
    );
    expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull();

    // Save current as recipe… focuses the Recipe name field; Escape closes the field, Enter saves.
    await user.click(trigger);
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    let nameField = screen.getByRole('textbox', { name: 'Recipe name' });
    expect(document.activeElement).toBe(nameField);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('textbox', { name: 'Recipe name' })).toBeNull();
    expect(screen.getByRole('group', { name: 'Recipes' })).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    nameField = screen.getByRole('textbox', { name: 'Recipe name' });
    await user.type(nameField, 'Crisp 4x{Enter}');
    await waitFor(() =>
      expect(api.saveRecipe).toHaveBeenCalledWith(expect.objectContaining({ name: 'Crisp 4x' })),
    );
  });

  it('Save current as recipe keeps ticked Faces and re-applies it after unticking and changing size', async () => {
    const faceStage = { step: 'faces', model_id: 'codeformer_v0_1_0', params: { strength: 0.7 } };
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 2;
    snapshot.settings.step_stages = [faceStage];
    let savedRecipe: Recipe | undefined;
    api.saveRecipe.mockImplementationOnce(async (recipe: Recipe) => {
      savedRecipe = recipe;
    });
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: '2×' }));
    api.refreshSnapshot.mockImplementationOnce(async () => ({
      ...structuredClone(snapshot),
      settings: {
        ...structuredClone(snapshot.settings),
        task: 'upscale',
        output_scale: 4,
        step_stages: [],
      },
      recipes: savedRecipe ? [savedRecipe] : [],
    }));
    const trigger = screen.getByRole('button', { name: 'Recipes' });
    await user.click(trigger);
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Portraits 2x{Enter}');

    await waitFor(() =>
      expect(api.saveRecipe).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Portraits 2x',
          output_scale: 2,
          step_stages: [faceStage],
        }),
      ),
    );

    if (!screen.queryByRole('group', { name: 'Recipes' })) {
      await user.click(screen.getByRole('button', { name: 'Recipes' }));
    }
    const menu = screen.getByRole('group', { name: 'Recipes' });
    const btn = await within(menu).findByRole('button', { name: /^Portraits 2x/ });
    expect(btn.textContent).toContain('Upscale 2× → Faces');
    await user.click(btn);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          output_scale: 2,
          step_stages: [faceStage],
        }),
      ),
    );
  });

  it('Recipes menu shows plan-line subtitles, caps at six rows for seven or more, and calls Browse recipes…', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.recipes = [
      {
        id: 'r1',
        name: 'Pinned scan',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 32,
        precision: 'fp16',
        safe_memory: false,
        fixes: ['jpeg', 'noise'],
        stages: [
          { kind: 'deblock', model_id: 'fbcnn_color', fix: 'jpeg' },
          { kind: 'restore', model_id: 'denoise_realplksr_1x', fix: 'noise' },
          { kind: 'upscale', model_id: 'localsr_quick_x4_v1' },
        ],
      },
      {
        id: 'r2',
        name: 'Clean only',
        task: 'denoise',
        model_id: 'denoise_realplksr_1x',
        output_scale: 1,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: false,
        fixes: ['noise'],
        stages: [{ kind: 'restore', model_id: 'denoise_realplksr_1x', fix: 'noise' }],
      },
      {
        id: 'r3',
        name: 'Fast 2x',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 2,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: false,
      },
      {
        id: 'r4',
        name: 'Recent four',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: false,
      },
      {
        id: 'r5',
        name: 'Recent five',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: false,
      },
      {
        id: 'r6',
        name: 'Recent six',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: false,
      },
      {
        id: 'r7',
        name: 'Hidden seven',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: false,
      },
    ];
    snapshot.settings.recipe_pins = ['r1'];
    snapshot.settings.recipe_recent = ['r3', 'r2', 'r4', 'r5', 'r6'];
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    const menu = screen.getByRole('group', { name: 'Recipes' });
    const rows = menu.querySelectorAll('.saved-recipe button');
    expect(rows).toHaveLength(6);
    expect(rows[0].textContent).toContain('Pinned scan');
    expect(rows[0].textContent).toContain('JPEG → Noise → Upscale 4×');
    expect(rows[0].querySelector('.recipe-pin svg')).not.toBeNull();
    expect(rows[1].textContent).toContain('Fast 2x');
    expect(rows[1].textContent).toContain('Upscale 2×');
    expect(within(menu).queryByRole('button', { name: /^Hidden seven/ })).toBeNull();
    expect(within(menu).queryByRole('button', { name: /^Delete / })).toBeNull();

    await user.click(within(menu).getByRole('button', { name: 'Browse recipes…' }));
    expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull();
    expect(screen.getByRole('dialog', { name: 'Recipes' })).toBeTruthy();
  });

  it('opens the Recipes library, applies with ↓ ↓ Enter recording recipe_recent, and supports Pin, Duplicate, and Rename', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.recipes = [
      {
        id: 'r1',
        name: 'Alpha',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 32,
        precision: 'fp16',
        safe_memory: false,
      },
      {
        id: 'r2',
        name: 'Beta',
        task: 'upscale',
        model_id: 'span_photo_x4',
        output_scale: 2,
        tile_size: 512,
        halo: 32,
        precision: 'fp32',
        safe_memory: true,
      },
    ];
    const user = await mountWith(snapshot);
    api.saveSettings.mockImplementation(async (nextSettings) => {
      snapshot.settings = structuredClone(nextSettings);
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    api.saveRecipe.mockImplementation(async (recipe) => {
      const idx = snapshot.recipes.findIndex((entry) => entry.id === recipe.id);
      if (idx >= 0) snapshot.recipes[idx] = structuredClone(recipe);
      else snapshot.recipes.push(structuredClone(recipe));
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    const trigger = screen.getByRole('button', { name: 'Recipes' });

    await user.click(trigger);
    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    expect(screen.getByRole('dialog', { name: 'Recipes' })).toBeTruthy();

    await user.keyboard('{ArrowDown}{ArrowDown}{Enter}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Recipes' })).toBeNull());
    expect(document.activeElement).toBe(trigger);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          selected_model_id: 'span_photo_x4',
          output_scale: 2,
          recipe_recent: ['r2'],
        }),
      ),
    );

    await user.click(trigger);
    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    const dialog = screen.getByRole('dialog', { name: 'Recipes' });

    await user.click(within(dialog).getByRole('button', { name: 'Pin' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ recipe_pins: ['r2'] }),
      ),
    );

    await user.click(within(dialog).getByRole('button', { name: 'Duplicate' }));
    await waitFor(() =>
      expect(api.saveRecipe).toHaveBeenCalledWith(expect.objectContaining({ name: 'Beta copy' })),
    );
    const copyId = api.saveRecipe.mock.calls.at(-1)![0].id;

    await user.click(within(dialog).getByRole('button', { name: 'Rename' }));
    const renameField = within(dialog).getByRole('textbox', { name: 'Recipe name' });
    await user.clear(renameField);
    await user.type(renameField, 'Beta copy renamed{Enter}');
    await waitFor(() =>
      expect(api.saveRecipe).toHaveBeenCalledWith(
        expect.objectContaining({ id: copyId, name: 'Beta copy renamed' }),
      ),
    );
  });

  it('shows the Task row with Edit disabled on video, no caption paragraph, and the video tip', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    const user = await mountWith(snapshot);
    const group = screen.getByRole('group', { name: 'Task' });
    expect(
      (within(group).getByRole('button', { name: 'Edit' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(document.querySelector('.task-caption')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'About Task' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Upscale & restore enlarges videos, cleans them up, or both. Edit is for photos.',
    );
  });
});

describe('Enhance panel foot', () => {
  it('shows the plan line in run order with its accessible name for Noise and Blur at 4×', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    await waitFor(() => expect(green2PlanLine()).toBe('Blur → Noise → Upscale 4×'));
    const planEl = foot.querySelector('.foot-plan') as HTMLElement;
    expect(planEl.getAttribute('aria-label')).toBe(
      'Advanced settings: Plan: Blur, Noise, Upscale 4×',
    );
    expect(
      planEl.querySelector('.foot-advanced-value')?.textContent?.replace(/\s+/g, ' ').trim(),
    ).toBe('3 steps');
  });

  it('shows Nothing to run and its note at Same size with no fixes, and disables Start', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    expect(
      await within(foot).findByText('Nothing to run. Pick what to fix, or choose a larger size.'),
    ).toBeTruthy();
    expect(within(foot).getByText('Nothing to run')).toBeTruthy();
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('runs an added step alone at Same size with no fixes, and enables Start', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.step_stages = [{ step: 'grain', params: { strength: 40 } }];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    await waitFor(() => expect(green2PlanLine()).toBe('Film grain'));
    expect(
      foot.querySelector('.foot-advanced-value')?.textContent?.replace(/\s+/g, ' ').trim(),
    ).toBe('1 step');
    expect(
      within(foot).queryByText('Nothing to run. Pick what to fix, or choose a larger size.'),
    ).toBeNull();
    expect(within(foot).queryByText('Nothing to run')).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('shows terms in the foot without Download model, gates Start, and hides the block while downloading', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.catalog = structuredClone(snapshot.catalog);
    snapshot.settings.task = 'upscale';
    snapshot.settings.selected_model_id = 'hat_s_x4';
    const model = snapshot.catalog.models.find((entry) => entry.model_id === 'hat_s_x4')!;
    model.installed = false;
    model.terms_acceptance_required = true;
    const user = await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    expect(within(foot).getByText('Upscale · HAT-S ×4')).toBeTruthy();
    const terms = within(foot).getByRole('checkbox', {
      name: 'I reviewed the model license and restrictions.',
    }) as HTMLInputElement;
    expect(terms.checked).toBe(false);
    expect(within(foot).queryByRole('button', { name: /^Download model/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /then upscale$/ })).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);

    await user.click(terms);
    expect(terms.checked).toBe(true);
    const downloadAndStart = (await screen.findByRole('button', {
      name: /then upscale$/,
    })) as HTMLButtonElement;
    expect(downloadAndStart.disabled).toBe(false);

    emitWorker({
      type: 'download-started',
      data: { model_id: 'hat_s_x4', total_bytes: model.size_bytes },
    });
    emitWorker({
      type: 'download-progress',
      data: {
        model_id: 'hat_s_x4',
        downloaded_bytes: Math.round(model.size_bytes * 0.09),
        total_bytes: model.size_bytes,
        progress: 9,
      },
    });
    await waitFor(() => expect(within(foot).queryByText('Upscale · HAT-S ×4')).toBeNull());
    expect(foot.querySelector('progress, [role="progressbar"]')).toBeNull();
  });

  it('shows pending download cost for non-downloading models, hides at zero, and shows the 3-sentence tip', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.catalog = structuredClone(snapshot.catalog);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'localsr_quick_x4_v1',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    const upscaler = snapshot.catalog.models.find(
      (model) => model.model_id === 'localsr_quick_x4_v1',
    )!;
    const denoiser = snapshot.catalog.models.find(
      (model) => model.model_id === 'denoise_realplksr_1x',
    )!;
    upscaler.installed = false;
    denoiser.installed = false;

    await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    // The foot cost line holds only measured run time; Start and row notes carry pending downloads.
    expect(foot.querySelector('.foot-cost')).toBeNull();
    expect(
      within(green2Upscale()).getByText(`${formatBytes(upscaler.size_bytes)} download`),
    ).toBeTruthy();
    expect(
      await screen.findByRole('button', {
        name: `Download ${formatBytes(upscaler.size_bytes + denoiser.size_bytes)}, then upscale`,
      }),
    ).toBeTruthy();

    emitWorker({
      type: 'download-started',
      data: { model_id: 'denoise_realplksr_1x', total_bytes: denoiser.size_bytes },
    });
    await waitFor(() =>
      expect(
        within(green2Upscale()).getByText(`${formatBytes(upscaler.size_bytes)} download`),
      ).toBeTruthy(),
    );
    expect(
      screen.queryByRole('button', {
        name: `Download ${formatBytes(upscaler.size_bytes + denoiser.size_bytes)}, then upscale`,
      }),
    ).toBeNull();

    emitWorker({
      type: 'download-started',
      data: { model_id: 'localsr_quick_x4_v1', total_bytes: upscaler.size_bytes },
    });
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Upscale when downloaded' })).toBeTruthy(),
    );
    expect(
      within(green2Upscale()).queryByText(`${formatBytes(upscaler.size_bytes)} download`),
    ).toBeNull();
    expect(foot.querySelector('.foot-cost')).toBeNull();
  });

  it('shows the measured run time on the cost line, and nothing without one', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, { task: 'upscale', quality: 'quick', fixes: ['noise'] });
    api.estimateStart.mockResolvedValue(40);
    await mountWith(snapshot);
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    // The estimate waits for the plan and a 400 ms debounce on real timers.
    await waitFor(() => expect(within(foot).getByText('about 40 s')).toBeTruthy(), {
      timeout: 4000,
    });
    expect(foot.querySelector('.foot-cost-download')).toBeNull();
    const [mediaIds, input] = api.estimateStart.mock.calls[0];
    expect(mediaIds).toEqual(['photo']);
    expect(input.task).toBe('upscale');
  });

  it('a window closed before the run-time request is due never asks the host', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, { task: 'upscale', quality: 'quick', fixes: ['noise'] });
    api.estimateStart.mockResolvedValue(40);
    await mountWith(snapshot);
    await waitFor(() => expect(green2PlanLine()).toContain('Upscale'));
    expect(api.estimateStart).not.toHaveBeenCalled();
    cleanup();
    await new Promise((resolve) => setTimeout(resolve, 900));
    expect(api.estimateStart).not.toHaveBeenCalled();
  });

  it('shows no time while the host has no estimate or fails', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, { task: 'upscale', quality: 'quick', fixes: ['noise'] });
    api.estimateStart.mockResolvedValue(null);
    await mountWith(snapshot);
    await waitFor(() => expect(api.estimateStart).toHaveBeenCalled(), { timeout: 4000 });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(document.querySelector('.panel-foot')?.textContent).not.toContain('about');
    expect(document.querySelector('.foot-cost')).toBeNull();
  });

  it('shows no percentage or Waiting in Plan sheet Stages while models download', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.catalog = structuredClone(snapshot.catalog);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'localsr_quick_x4_v1',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    for (const id of ['localsr_quick_x4_v1', 'denoise_realplksr_1x']) {
      snapshot.catalog.models.find((model) => model.model_id === id)!.installed = false;
    }
    snapshot.runtime.downloads = [
      {
        model_id: 'localsr_quick_x4_v1',
        status: 'downloading',
        progress: 42,
        downloaded_bytes: 10_000_000,
        total_bytes: 25_000_000,
      },
      {
        model_id: 'denoise_realplksr_1x',
        status: 'queued',
        progress: 0,
        downloaded_bytes: 0,
        total_bytes: 28_000_000,
      },
    ];
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    const stages = screen.getByRole('list', { name: 'Stages' });
    expect(within(stages).getByText('LocalSR Photo S')).toBeTruthy();
    expect(within(stages).getByText('RealPLKSR Denoise')).toBeTruthy();
    expect(stages.textContent).not.toMatch(/\d+%|Waiting/);
  });

  it('leaves no whitespace inside .panel-foot when Edit has nothing to show in the foot', async () => {
    const snapshot = editSnapshot(16);
    snapshot.settings.task = 'edit';
    snapshot.settings.edit_model_id = 'flux2_klein_4b_q4_0';
    snapshot.edit.models.find((model) => model.model_id === 'flux2_klein_4b_q4_0')!.installed =
      true;
    await mountWith(snapshot);
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    expect(foot.children.length).toBe(0);
    expect(Array.from(foot.childNodes).some((node) => node.nodeType === Node.TEXT_NODE)).toBe(
      false,
    );
  });

  it('shows Working out the plan… on first load and dims the plan line after 400 ms on reload', async () => {
    let resolveFirst!: (stages: import('./lib/plan').PlanStage[]) => void;
    const firstPromise = new Promise<import('./lib/plan').PlanStage[]>((resolve) => {
      resolveFirst = resolve;
    });
    const baseImpl = planFetch.defaultImpl!;
    planFetch.mock.mockImplementationOnce(() => firstPromise);
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.selected_model_id = 'span_photo_x4';

    await mountWith(snapshot);
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    const planEl = foot.querySelector('.foot-plan') as HTMLElement;
    expect(planEl.getAttribute('aria-label')).toBe('Advanced settings: Working out the plan…');
    expect(within(foot).getByText('Preparing…')).toBeTruthy();

    const firstStages = await baseImpl(snapshot, snapshot.settings, {
      has_audio: false,
    });
    resolveFirst(firstStages);
    await waitFor(() => expect(green2PlanLine()).toBe('Upscale 4×'));

    let resolveSecond!: (stages: import('./lib/plan').PlanStage[]) => void;
    const secondPromise = new Promise<import('./lib/plan').PlanStage[]>((resolve) => {
      resolveSecond = resolve;
    });
    planFetch.mock.mockImplementationOnce(() => secondPromise);
    vi.useFakeTimers();
    try {
      await fireEvent.click(screen.getByRole('checkbox', { name: 'Noise' }));
      await tick();
      await Promise.resolve();
      await tick();
      expect(planEl.getAttribute('aria-busy')).toBe('true');
      expect(planEl.classList.contains('dimmed')).toBe(false);

      await vi.advanceTimersByTimeAsync(400);
      await tick();
      expect(planEl.classList.contains('dimmed')).toBe(true);
    } finally {
      vi.useRealTimers();
    }

    const secondStages = await baseImpl(
      snapshot,
      {
        ...snapshot.settings,
        fixes: ['noise'],
        fix_stages: [{ fix: 'noise', model_id: 'nafnet_sidd_width64' }],
      },
      { has_audio: false },
    );
    resolveSecond(secondStages);
    await waitFor(() => expect(green2PlanLine()).toBe('Noise → Upscale 4×'));
    expect(planEl.hasAttribute('aria-busy')).toBe(false);
    expect(planEl.classList.contains('dimmed')).toBe(false);
  });
});

describe('Result', () => {
  const lastSaved = (): UiSettings => api.saveSettings.mock.calls.at(-1)![0] as UiSettings;

  it('shows task and quality first, and size and the model in the Result block', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    const user = await mountWith(snapshot);
    const task = screen.getByRole('group', { name: 'Task' });
    const preset = screen.getByRole('group', { name: 'Preset' });
    // Preset sits in the first section under Task and Recipes.
    expect(task.compareDocumentPosition(preset) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(preset.closest('section')).toBe(task.closest('section'));
    expect(preset.querySelectorAll('button')).toHaveLength(2);
    const upscale = green2Upscale();
    expect(within(upscale).queryByRole('group', { name: 'Preset' })).toBeNull();
    expect(within(upscale).getByRole('radiogroup', { name: 'Size' })).toBeTruthy();
    expect(within(upscale).getByRole('radio', { name: 'Same size' })).toBeTruthy();
    await openGreen2UpscalerLibrary(user);
    expect(screen.getByRole('dialog', { name: 'Model library' })).toBeTruthy();
  });

  it('puts Quality under Task for a video as well', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    await mountWith(snapshot);
    const task = screen.getByRole('group', { name: 'Task' });
    const preset = screen.getByRole('group', { name: 'Preset' });
    expect(task.compareDocumentPosition(preset) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(green2Upscale()).queryByRole('group', { name: 'Preset' })).toBeNull();
  });

  it('names what Quick and Best do in the segment titles and the tip', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    const user = await mountWith(snapshot);
    const preset = screen.getByRole('group', { name: 'Preset' });
    expect(within(preset).getByRole('button', { name: 'Quick' }).getAttribute('title')).toMatch(
      /^Faster models/,
    );
    expect(within(preset).getByRole('button', { name: 'Best' }).getAttribute('title')).toMatch(
      /^Slower, more careful models/,
    );
    await user.click(screen.getByRole('button', { name: 'About Preset' }));
    const tip = screen.getByRole('tooltip').textContent ?? '';
    expect(tip).toContain('Quick picks faster models and Best picks slower models');
    expect(tip).toContain('you can change any model in its row.');
  });

  it('the Upscaler row names the model and opens the library', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    const user = await mountWith(snapshot);
    const upscale = green2Upscale();
    const row = within(upscale).getByText('Model').closest('.upscale-model-row') as HTMLElement;
    expect(green2UpscalerName()?.textContent?.trim()).toBe('LocalSR Photo S');
    expect(within(row).queryByText('Models…')).toBeNull();
    // The row sits under Size, and the label has its own tip.
    const size = within(upscale).getByRole('radiogroup', { name: 'Size' }).closest('.panel-row')!;
    expect(size.nextElementSibling).toBe(row);
    await user.click(within(row).getByRole('button', { name: 'About Model' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Model that enlarges the picture. Preset picks a starting model for this hardware, and Choose others… opens the Model library with examples, speeds, and licences.',
    );
    await user.click(within(row).getByRole('button', { name: 'Choose others…' }));
    expect(await screen.findByRole('dialog', { name: 'Model library' })).toBeTruthy();
  });

  it('the Upscaler list has four models and choosing one calls pickUpscaler', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    const user = await mountWith(snapshot);
    const sheet = await openGreen2Advanced(user);
    const select = within(sheet).getByRole('combobox', {
      name: 'Upscale model',
    }) as HTMLSelectElement;
    const options = Array.from(select.options);
    expect(options.length).toBeGreaterThanOrEqual(5);
    // Quick's, then Best's, then the library's order, with Choose others… at the end.
    expect(options[0].textContent?.trim()).toMatch(/^LocalSR Photo S · Quick/);
    expect(options[1].textContent?.trim()).toMatch(/^RealPLKSR ×4 NomosWebPhoto · Best/);
    expect(select.value).toBe('localsr_quick_x4_v1');
    expect(options.at(-1)?.value).toBe('__library__');
    expect(within(sheet).getByRole('button', { name: 'Library…' })).toBeTruthy();
    // Choosing one is a pick: Quick stays pressed, the sheet stays open, the line counts it.
    const candidate = options.find(
      (opt) =>
        opt.value !== 'localsr_quick_x4_v1' &&
        opt.value !== 'realplksr_nomoswebphoto_x4' &&
        opt.value !== '__library__' &&
        !opt.disabled,
    )!;
    await user.selectOptions(select, candidate.value);
    await waitFor(() =>
      expect(lastSaved()).toMatchObject({
        quality: 'quick',
        selected_model_id: candidate.value,
      }),
    );
    expect(screen.getByRole('group', { name: 'Advanced settings' })).toBeTruthy();
    expect(select.value).toBe(candidate.value);
    expect(screen.getByRole('button', { name: /^Quick/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    expect(green2CustomLine()!.textContent).toContain('1 custom');
    // The saved defaults are untouched.
    for (const call of api.saveSettings.mock.calls) {
      expect((call[0] as UiSettings).preset_pins).toEqual({});
    }
  });

  it('with an own file it is listed first', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = '__custom__';
    snapshot.settings.custom_model_path = '/models/mine.safetensors';
    const user = await mountWith(snapshot);
    const sheet = await openGreen2Advanced(user);
    const select = within(sheet).getByRole('combobox', {
      name: 'Upscale model',
    }) as HTMLSelectElement;
    expect(select.value).toBe('__custom__');
    expect(select.options[0].value).toBe('__custom__');
    expect(select.options[0].textContent?.trim()).toBe('mine');
    // Choosing a catalog model swaps it in, as today: no preset is pressed, so it is no pick.
    await user.selectOptions(select, select.options[1].value);
    await waitFor(() => expect(lastSaved().selected_model_id).not.toBe('__custom__'));
    expect(lastSaved().quality).toBe('custom');
  });

  it('has no Upscaler row at Same size, and calls a SeedVR2 or FlashVSR model a video model', async () => {
    const same = readySnapshot([image('photo', true)]);
    same.settings.task = 'upscale';
    same.settings.output_scale = 1;
    await mountWith(same);
    expect(within(green2Upscale()).queryByRole('button', { name: 'Choose others…' })).toBeNull();
    expect(within(green2Upscale()).queryByText('Model')).toBeNull();
    cleanup();
    const clip = readySnapshot([video('clip', true)]);
    clip.settings.task = 'video';
    clip.settings.selected_video_model_id = clip.catalog.video_models[0].model_id;
    await mountWith(clip);
    const upscale = green2Upscale();
    expect(within(upscale).getByText('Model')).toBeTruthy();
    expect(within(upscale).getByText(/Several frames at once · Labs/)).toBeTruthy();
    expect(within(upscale).getByRole('button', { name: 'Choose others…' })).toBeTruthy();
  });

  it('saves Frames target and order together and shows the resulting rate', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.settings.task = 'video';
    const user = await mountWith(snapshot);
    await user.selectOptions(screen.getByLabelText('Frames'), 'x2:before_upscale');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          video_interpolation: 'x2',
          video_interpolation_order: 'before_upscale',
        }),
      ),
    );
    expect(green2Upscale().querySelector('.field-value')?.textContent).toContain('48 fps');
  });
});

describe('Slow motion', () => {
  function slowSnapshot(options: { feature?: boolean; hasAudio?: boolean } = {}) {
    const snapshot = readySnapshot([
      { ...video('clip', true), duration_seconds: 12, has_audio: options.hasAudio ?? true },
    ]);
    snapshot.settings.task = 'video';
    snapshot.settings.video_container = 'mp4';
    snapshot.settings.video_codec = 'av1';
    snapshot.settings.video_crf = 18;
    snapshot.settings.output_directory = '/Users/demo/Desktop';
    if (options.feature !== false) snapshot.engine!.features.push('video_slow_motion');
    return snapshot;
  }
  const head = () => green2Upscale().querySelector('.panel-head-value')?.textContent ?? '';
  const planLineText = () => green2PlanLine();

  it('offers the group with the clip length times the factor', async () => {
    await mountWith(slowSnapshot());
    const frames = screen.getByLabelText('Frames') as HTMLSelectElement;
    const group = frames.querySelector('optgroup[label="Slow motion (no sound)"]');
    expect(Array.from(group?.querySelectorAll('option') ?? []).map((o) => o.textContent)).toEqual([
      '2× slower · 24 s',
      '4× slower · 48 s',
    ]);
  });

  it('has no such group when the engine does not list the feature', async () => {
    await mountWith(slowSnapshot({ feature: false }));
    expect(
      (screen.getByLabelText('Frames') as HTMLSelectElement).querySelector(
        'optgroup[label^="Slow"]',
      ),
    ).toBeNull();
  });

  it('writes the target, the order and the flag, and changes the head, plan and Output line', async () => {
    const user = await mountWith(slowSnapshot());
    await user.selectOptions(screen.getByLabelText('Frames'), 'slow:x2');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          video_interpolation: 'x2',
          video_interpolation_order: 'after_upscale',
          video_slow_motion: true,
        }),
      ),
    );
    expect(head()).toMatch(/ · 24 s$/);
    expect(head()).not.toContain('fps');
    await waitFor(() => expect(planLineText()).toMatch(/Slow motion 2×\s*$/));
    expect(document.querySelector('.foot-output')?.textContent).toContain(
      'MP4 · AV1 · CRF 18 · no sound · Desktop',
    );

    await user.selectOptions(screen.getByLabelText('Frames'), 'x2:after_upscale');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ video_slow_motion: false }),
      ),
    );
    expect(head()).toMatch(/ · 48 fps$/);
  });

  it('shows no sound in Output and disables Audio noise in slow motion while keeping the setting', async () => {
    const snapshot = slowSnapshot();
    snapshot.settings.video_clean_audio = true;
    snapshot.settings.video_interpolation = 'x2';
    snapshot.settings.video_slow_motion = true;
    await mountWith(snapshot);
    const trigger = document.querySelector('.foot-output') as HTMLButtonElement;
    expect(trigger.textContent).toContain('no sound');
    expect(trigger.textContent).not.toContain('sound cleaned');
    const audioRow = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
    const tick = within(audioRow).getByRole('checkbox', {
      name: 'Audio noise',
    }) as HTMLInputElement;
    expect(tick.disabled).toBe(true);
    expect(tick.checked).toBe(false);
    expect(within(audioRow).getByText('No sound in slow motion')).toBeTruthy();
    expect(api.saveSettings).not.toHaveBeenCalledWith(
      expect.objectContaining({ video_clean_audio: false }),
    );
  });

  it('says nothing about sound for a video without any', async () => {
    const snapshot = slowSnapshot({ hasAudio: false });
    snapshot.settings.video_interpolation = 'x2';
    snapshot.settings.video_slow_motion = true;
    await mountWith(snapshot);
    expect(document.querySelector('.foot-output')?.textContent).not.toContain('no sound');
  });

  it('saves the flag in a recipe', async () => {
    const snapshot = slowSnapshot();
    snapshot.settings.video_interpolation = 'x2';
    snapshot.settings.video_slow_motion = true;
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Slow');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    expect(api.saveRecipe).toHaveBeenCalledWith(
      expect.objectContaining({ video_interpolation: 'x2', video_slow_motion: true }),
    );
  }, 20_000);

  it('keeps the Frames select disabled while HDR is kept', async () => {
    const snapshot = slowSnapshot();
    snapshot.settings.selected_model_id = 'hat_s_x4';
    snapshot.settings.video_hdr_mode = 'preserve';
    snapshot.media = [{ ...snapshot.media[0], hdr_format: 'HLG' }];
    const user = await mountWith(snapshot);
    await user.click(document.querySelector('.foot-output') as HTMLButtonElement);
    expect((screen.getByLabelText('Colour output') as HTMLSelectElement).value).toBe('preserve');
    expect((screen.getByLabelText('Frames') as HTMLSelectElement).disabled).toBe(true);
  });

  it('with Scan at Double rate, the head shows the doubled rate and the length', async () => {
    const snapshot = slowSnapshot();
    snapshot.engine!.features.push('video_deinterlace');
    snapshot.media = [{ ...snapshot.media[0], fps: 25, field_order: 'bff' }];
    snapshot.settings.video_interpolation = 'x2';
    snapshot.settings.video_slow_motion = true;
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'field', parity: 'auto' } },
    ];
    const user = await mountWith(snapshot);
    expect(head()).toMatch(/ · 50 fps · 24 s$/);
    await waitFor(() =>
      expect(planLineText()).toMatch(/Deinterlace to 50 fps → .*Slow motion 2×\s*$/),
    );
    const frames = screen.getByLabelText('Frames') as HTMLSelectElement;
    expect(frames.selectedOptions[0].textContent).toBe('2× slower · 24 s');
    expect(Array.from(frames.options).map((option) => option.textContent)).toContain(
      '2× · 100 fps',
    );
    const sheet = await openGreen2Advanced(user);
    expect(within(sheet).getByText('2× slower · after upscaling · Labs')).toBeTruthy();
  });
});

describe('Plan sheet', () => {
  it('opens from the plan line with Noise and Blur, reorders stages while keeping the Fix list, and closes on Escape', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));

    const trigger = document.querySelector('.foot-plan') as HTMLButtonElement;
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    await user.click(trigger);
    expect(trigger.getAttribute('aria-expanded')).toBe('true');

    const sheet = screen.getByRole('group', { name: 'Advanced settings' });
    expect(trigger.getAttribute('aria-controls')).toBe(sheet.id);
    expect(within(sheet).getByText('Plan')).toBeTruthy();
    expect(within(sheet).getByText('This run')).toBeTruthy();
    const stages = within(sheet).getByRole('list', { name: 'Stages' });
    expect(within(sheet).queryByRole('button', { name: /Change the upscaler/ })).toBeNull();
    expect(within(sheet).getByRole('combobox', { name: 'Upscale model' })).toBeTruthy();
    expect(within(stages).getAllByRole('listitem')).toHaveLength(3);

    await user.click(within(sheet).getByRole('button', { name: 'Move the blur fix later' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ fixes: ['noise', 'blur'] }),
      ),
    );
    const fixLabels = Array.from(cleanUpGroup().querySelectorAll('.fix-name')).map((el) =>
      el.textContent?.trim(),
    );
    expect(fixLabels).toEqual(['Blur', 'JPEG artifacts', 'Noise', 'Colour']);

    // This run controls live inside the sheet.
    for (const label of ['Hardware', 'Tile', 'Halo', 'Precision']) {
      expect(within(sheet).getByLabelText(label)).toBeTruthy();
    }
    expect(within(sheet).getByRole('checkbox', { name: 'Safe memory mode' })).toBeTruthy();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group', { name: 'Advanced settings' })).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('opens while a job is running with selects disabled and Run at low priority active', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.runtime.active_job_id = 'job-1';
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: /^Advanced settings:/ }));
    const sheet = screen.getByRole('group', { name: 'Advanced settings' });
    for (const label of ['Hardware', 'Tile', 'Halo', 'Precision']) {
      expect((within(sheet).getByLabelText(label) as HTMLSelectElement).disabled).toBe(true);
    }
    expect(
      (within(sheet).getByRole('checkbox', { name: 'Safe memory mode' }) as HTMLInputElement)
        .disabled,
    ).toBe(true);
    const lowPriority = within(sheet).getByRole('checkbox', { name: 'Run at low priority' });
    expect(lowPriority.matches(':disabled')).toBe(false);
    await user.click(lowPriority);
    expect(api.setRunLowPriority).toHaveBeenCalledWith(true);
  });
});

describe('Output sheet and line', () => {
  it('shows PNG · Desktop for photo, opens Format/metadata/Save to, and updates to JPEG 98 · Desktop', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_format = 'png';
    snapshot.settings.jpeg_quality = 98;
    snapshot.settings.output_directory = '/Users/demo/Desktop';
    const user = await mountWith(snapshot);

    const trigger = document.querySelector('.foot-output') as HTMLButtonElement;
    expect(trigger.textContent).toContain('Output');
    expect(trigger.textContent).toContain('PNG · Desktop');
    expect(trigger.getAttribute('aria-expanded')).toBe('false');

    const sheet = await openOutputSheet(user);
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    expect(trigger.getAttribute('aria-controls')).toBe(sheet.id);
    expect(within(sheet).getByLabelText('Format')).toBeTruthy();
    expect(
      within(sheet).getByRole('checkbox', { name: 'Preserve safe metadata and colour profile' }),
    ).toBeTruthy();
    expect(within(sheet).getByRole('button', { name: 'Save to /Users/demo/Desktop' })).toBeTruthy();
    expect(within(sheet).queryByLabelText(/quality/)).toBeNull();

    await user.selectOptions(within(sheet).getByLabelText('Format'), 'jpg');
    expect(within(sheet).getByLabelText(/^JPEG quality/)).toBeTruthy();
    expect(trigger.textContent).toContain('JPEG 98 · Desktop');

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group', { name: 'Output' })).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('shows MP4 · AV1 · CRF 18 · Desktop for video and omits sound cleaned when Audio noise is ticked', async () => {
    const snapshot = readySnapshot([{ ...video('clip', true), has_audio: true }]);
    snapshot.settings.task = 'video';
    snapshot.settings.video_container = 'mp4';
    snapshot.settings.video_codec = 'av1';
    snapshot.settings.video_crf = 18;
    snapshot.settings.output_directory = '/Users/demo/Desktop';
    const user = await mountWith(snapshot);

    const trigger = document.querySelector('.foot-output') as HTMLButtonElement;
    expect(trigger.textContent).toContain('MP4 · AV1 · CRF 18 · Desktop');

    const sheet = await openOutputSheet(user);
    expect(within(sheet).getByLabelText('Container')).toBeTruthy();
    expect(within(sheet).getByLabelText('Video format')).toBeTruthy();
    expect(within(sheet).getByText('External FFmpeg')).toBeTruthy();
    expect(within(sheet).getByLabelText(/Video quality · CRF/)).toBeTruthy();
    expect(within(sheet).queryByRole('checkbox', { name: 'Clean up audio' })).toBeNull();
    expect(document.getElementById('audio-model')).toBeNull();

    const audioRow = document.querySelector('[data-step="audio_denoise"]') as HTMLElement;
    await user.click(within(audioRow).getByRole('checkbox', { name: 'Audio noise' }));
    expect(trigger.textContent).toContain('MP4 · AV1 · CRF 18 · Desktop');
    expect(trigger.textContent).not.toContain('sound cleaned');
  });

  it('offers Colour output in the Output sheet for HDR video and saves Preserve with FP32 and deflicker off', async () => {
    const media = { ...video('hdr', true), hdr_format: 'HLG' as const };
    const snapshot = readySnapshot([media]);
    snapshot.settings.task = 'video';
    snapshot.settings.selected_model_id = 'hat_s_x4';
    snapshot.settings.video_hdr_mode = 'tone_map';
    snapshot.settings.deflicker = true;
    const user = await mountWith(snapshot);

    const sheet = await openOutputSheet(user);
    const colour = within(sheet).getByLabelText('Colour output') as HTMLSelectElement;
    await user.selectOptions(colour, 'preserve');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          video_hdr_mode: 'preserve',
          precision: 'fp32',
          deflicker: false,
        }),
      ),
    );
  });
});

describe('Edit panel layout', () => {
  it('shows prompt, model line, and Advanced Size, steps, seed with no plan or Output line', async () => {
    const snapshot = editSnapshot(36);
    const user = await mountWith(snapshot);
    await chooseTask(user, /^Edit$/);

    expect(screen.getByLabelText('What to change')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Change the edit model' })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Advanced.*Size, steps, seed/ })).toBeTruthy();
    expect(document.querySelector('.foot-plan')).toBeNull();
    expect(document.querySelector('.foot-output')).toBeNull();
  });
});

describe('Fix list', () => {
  it('lists photo checkboxes in engine order without Faces, and shows row value buttons when ticked', async () => {
    const snapshot = readySnapshot([
      { ...image('photo', true), name: 'lake.jpg', width: 1600, height: 1067 },
    ]);
    const user = await mountWith(snapshot);

    const section = screen.getByRole('region', { name: 'Clean up' });
    expect(within(section).getByText('Clean up')).toBeTruthy();
    expect(screen.getByText('1600 × 1067 · JPEG')).toBeTruthy();

    const group = screen.getByRole('group', { name: 'Clean up' });
    const boxes = within(group).getAllByRole('checkbox') as HTMLInputElement[];
    expect(
      boxes.map((box) => box.closest('.fix-row')?.querySelector('.fix-name')?.textContent),
    ).toEqual(['Blur', 'JPEG artifacts', 'Noise', 'Colour']);
    expect(boxes.every((box) => !box.checked)).toBe(true);
    expect(within(group).queryByRole('checkbox', { name: 'Faces' })).toBeNull();

    await user.click(within(group).getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [expect.objectContaining({ fix: 'noise' })],
        }),
      ),
    );
    const noiseBtn = await within(group).findByRole('button', { name: 'RealPLKSR Denoise' });
    expect(noiseBtn.textContent?.trim()).toBe('RealPLKSR Denoise');

    await user.click(within(group).getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [
            expect.objectContaining({ fix: 'blur' }),
            expect.objectContaining({ fix: 'noise' }),
          ],
        }),
      ),
    );
    expect(
      Array.from(group.querySelectorAll('.fix-name')).map((el) => el.textContent?.trim()),
    ).toEqual(['Blur', 'JPEG artifacts', 'Noise', 'Colour']);
  });

  it('names the model without its download size on a ticked row whose model is missing', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.catalog = structuredClone(snapshot.catalog);
    const denoise = snapshot.catalog.models.find((m) => m.model_id === 'denoise_realplksr_1x')!;
    denoise.installed = false;
    denoise.size_bytes = 28 * 1024 * 1024;
    const user = await mountWith(snapshot);

    const group = screen.getByRole('group', { name: 'Clean up' });
    await user.click(within(group).getByRole('checkbox', { name: 'Noise' }));
    const value = await within(group).findByRole('button', { name: 'RealPLKSR Denoise' });
    expect(value.textContent?.trim()).toBe('RealPLKSR Denoise');
    // The redesign puts the download total on Start.
    expect(
      await screen.findByRole('button', { name: 'Download 29 MB, then upscale' }),
    ).toBeTruthy();
  });

  it('shows Compression, De-flicker with Labs, Video/Animation Content, and disables De-flicker when HDR is preserved', async () => {
    const media = {
      ...video('clip', true),
      width: 1920,
      height: 1080,
      fps: 24,
      duration_seconds: 12,
      hdr_format: 'HLG' as const,
    };
    const snapshot = readySnapshot([media]);
    snapshot.settings.task = 'video';
    snapshot.settings.selected_model_id = 'hat_s_x4';
    const user = await mountWith(snapshot);

    expect(screen.getByText('1920 × 1080 · 24 fps · 12 s · HLG')).toBeTruthy();
    const content = green2Content();
    expect([...content.options].map((option) => option.textContent?.trim())).toEqual(
      expect.arrayContaining([
        expect.stringMatching(/^Video/),
        expect.stringMatching(/^Animation/),
      ]),
    );

    const group = screen.getByRole('group', { name: 'Clean up & detail' });
    expect(within(group).getByRole('checkbox', { name: 'Compression' })).toBeTruthy();
    const motion = screen.getByRole('group', { name: 'Motion & timing' });
    const deflicker = within(motion).getByRole('checkbox', {
      name: 'De-flicker',
    }) as HTMLInputElement;
    expect(deflicker.closest('.fix-row')?.querySelector('.fix-tag')?.textContent).toBe('Labs');
    expect(deflicker.disabled).toBe(false);

    await user.click(deflicker);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ deflicker: true }),
      ),
    );

    const sheet = await openOutputSheet(user);
    await user.selectOptions(within(sheet).getByLabelText('Colour output'), 'preserve');
    await waitFor(() => expect(deflicker.disabled).toBe(true));
    expect(deflicker.checked).toBe(false);
    expect(deflicker.closest('.fix-row')?.getAttribute('title')).toBe(
      'Not available while HDR is preserved.',
    );
  });

  it('keeps all rows visible and shows the one-fix engine note in the foot', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features = snapshot.engine!.features.filter(
      (feature) => feature !== 'image_multi_fix',
    );
    const user = await mountWith(snapshot);

    const group = screen.getByRole('group', { name: 'Clean up' });
    await user.click(within(group).getByRole('checkbox', { name: 'Noise' }));
    await user.click(within(group).getByRole('checkbox', { name: 'Blur' }));

    const foot = document.querySelector('.panel-foot') as HTMLElement;
    expect(
      within(foot).getByText('This engine runs one fix at a time. Update LocalSR to run several.'),
    ).toBeTruthy();
  });
});

it('does not call a result Original when its result list is unavailable', async () => {
  const snapshot = readySnapshot([image('other'), image('photo', true)]);
  snapshot.settings.task = 'upscale';
  snapshot.jobs = [
    {
      id: 'done',
      media_id: 'photo',
      media_name: 'photo.png',
      media_kind: 'image',
      status: 'completed',
      progress: 100,
      output_path: '/out/photo_up.png',
      error: '',
      created_at: 1,
    },
  ];
  snapshot.runtime.last_output_path = '/out/photo_up.png';
  snapshot.runtime.result_preview_data_url = 'data:image/jpeg;base64,result';
  snapshot.runtime.comparison_pair = {
    media_id: '',
    generation: 0,
    showing: { target_id: '', preview_data_url: '' },
    against: { target_id: '', preview_data_url: '' },
  };
  api.listMediaResults.mockRejectedValue(new Error('history unavailable'));

  await mountWith(snapshot);

  // The newest result is still compared, as before result histories existed.
  expect(await screen.findByRole('slider', { name: 'Before and after comparison' })).toBeTruthy();
  const labels = [...document.querySelectorAll('.divider-labels span')].map((span) =>
    span.textContent?.trim(),
  );
  expect(labels).not.toEqual(['Original', 'Original']);
  expect(document.querySelector('.result-image')?.getAttribute('alt')).not.toBe(
    'Showing: Original',
  );
});

describe('Download status bar, Start, and failures', () => {
  it('shows the real model name, byte progress, and aria-valuetext for an edit model without checksum text', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.runtime.downloads = [
      {
        model_id: 'flux2_klein_4b_q4_0',
        status: 'downloading',
        progress: 9,
        downloaded_bytes: 454_000_000,
        total_bytes: 4_900_000_000,
        phase: 'downloading',
        received_bytes: 454_000_000,
      },
    ];
    await mountWith(snapshot);

    expect(document.querySelector('.status-copy strong')?.textContent).toBe(
      'Downloading FLUX.2 klein 4B · 9%',
    );
    expect(document.body.textContent).not.toContain('flux2_klein_4b_q4_0');
    expect(document.body.textContent).not.toContain('Checked against');
    expect(document.querySelector('.status-detail')?.textContent).toBe('454 MB of 4.9 GB');
    const bar = screen.getByRole('progressbar', { name: 'Download progress' });
    expect(bar.getAttribute('aria-valuetext')?.startsWith('9%, 454 MB of 4.9 GB')).toBe(true);
  });

  it('shows time left over 5 s, Waiting for the connection after 9 s of silence, and Verifying after 2 s', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    onTestFinished(() => {
      vi.useRealTimers();
    });
    vi.useFakeTimers();

    const total = 4_900_000_000;
    emitWorker({
      type: 'download-started',
      data: { model_id: 'flux2_klein_4b_q4_0', total_bytes: total },
    });
    await tick();

    for (let sec = 1; sec <= 5; sec += 1) {
      await vi.advanceTimersByTimeAsync(1000);
      emitWorker({
        type: 'download-progress',
        data: {
          model_id: 'flux2_klein_4b_q4_0',
          downloaded_bytes: sec * 12_000_000,
          total_bytes: total,
          progress: (sec * 12_000_000 * 100) / total,
          phase: 'downloading',
          received_bytes: sec * 12_000_000,
        },
      });
      await tick();
    }
    expect(document.querySelector('.status-detail')?.textContent).toMatch(/about \d+ min left$/);

    await vi.advanceTimersByTimeAsync(9000);
    await tick();
    expect(document.querySelector('.status-detail')?.textContent).toContain(
      'Waiting for the connection…',
    );

    emitWorker({
      type: 'download-progress',
      data: {
        model_id: 'flux2_klein_4b_q4_0',
        downloaded_bytes: total,
        total_bytes: total,
        progress: 100,
        phase: 'verifying',
        received_bytes: 60_000_000,
      },
    });
    await tick();
    await vi.advanceTimersByTimeAsync(2000);
    await tick();
    expect(document.querySelector('.status-detail')?.textContent).toContain('Verifying…');
  });

  it('shows Cancel download beside Upscale when downloaded when a plan model downloads externally, and ignores cancel errors', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'quick';
    snapshot.settings.selected_model_id = 'localsr_quick_x4_v1';
    snapshot.catalog.models.find((m) => m.model_id === 'localsr_quick_x4_v1')!.installed = false;
    snapshot.runtime.downloads = [
      {
        model_id: 'localsr_quick_x4_v1',
        status: 'downloading',
        progress: 20,
        downloaded_bytes: 5_000_000,
        total_bytes: 25_000_000,
      },
    ];
    api.cancelDownload.mockRejectedValueOnce(new Error('that model is not being downloaded'));
    const user = await mountWith(snapshot);

    const cancelBtn = screen.getByRole('button', { name: 'Cancel download' });
    // The plan's model is already downloading: Start waits for it instead of refusing.
    const startBtn = screen.getByRole('button', {
      name: 'Upscale when downloaded',
    }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(false);
    expect(startBtn.getAttribute('aria-pressed')).toBe('false');

    await user.click(cancelBtn);
    await waitFor(() => expect(api.cancelDownload).toHaveBeenCalledWith('localsr_quick_x4_v1'));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('disarms Upscale when downloaded when that download is cancelled from the model library', async () => {
    const state = readySnapshot([image('photo', true)]);
    state.settings.task = 'upscale';
    state.settings.quality = 'quick';
    state.settings.selected_model_id = 'localsr_quick_x4_v1';
    state.catalog.models.find((m) => m.model_id === 'localsr_quick_x4_v1')!.installed = false;
    state.runtime.downloads = [
      {
        model_id: 'localsr_quick_x4_v1',
        status: 'downloading',
        progress: 20,
        downloaded_bytes: 5_000_000,
        total_bytes: 25_000_000,
      },
    ];
    const user = await mountWith(state);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    const listener = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    const armBtn = screen.getByRole('button', { name: 'Upscale when downloaded' });
    await user.click(armBtn);
    expect(screen.getByRole('button', { name: 'Starts when downloaded' })).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Choose others…' }));
    const library = await screen.findByRole('dialog', { name: 'Model library' });
    api.cancelDownload.mockImplementationOnce(async () => {
      state.runtime.downloads = [];
      listener({
        type: 'download-cancelled',
        data: {
          model_id: 'localsr_quick_x4_v1',
          downloaded_bytes: 5_000_000,
          total_bytes: 25_000_000,
        },
      });
    });
    await user.click(within(library).getByRole('button', { name: /Cancel .* download/i }));
    await waitFor(() => expect(api.cancelDownload).toHaveBeenCalledWith('localsr_quick_x4_v1'));

    // If the user starts that download again or installs it later, it must NOT still be armed.
    state.runtime.downloads = [
      {
        model_id: 'localsr_quick_x4_v1',
        status: 'downloading',
        progress: 5,
        downloaded_bytes: 1_000_000,
        total_bytes: 25_000_000,
      },
    ];
    listener({
      type: 'download-started',
      data: { model_id: 'localsr_quick_x4_v1', total_bytes: 25_000_000 },
    });
    const footer = document.querySelector('footer.status-bar') as HTMLElement;
    await waitFor(() =>
      expect(within(footer).getByRole('button', { name: 'Upscale when downloaded' })).toBeTruthy(),
    );

    const refreshesBefore = api.refreshSnapshot.mock.calls.length;
    state.catalog.models.find((m) => m.model_id === 'localsr_quick_x4_v1')!.installed = true;
    state.runtime.downloads = [];
    listener({ type: 'download-completed', data: { model_id: 'localsr_quick_x4_v1' } });
    await waitFor(() =>
      expect(api.refreshSnapshot.mock.calls.length).toBeGreaterThan(refreshesBefore),
    );
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('keeps the job title and adds an extra line without Cancel download when a job runs during a download', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.jobs = [
      {
        id: 'job-1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        output_path: '',
        progress: 31,
        error: '',
        created_at: 1,
      },
    ];
    snapshot.runtime.active_job_id = 'job-1';
    snapshot.runtime.status_title = 'Processing';
    snapshot.runtime.progress = 31;
    snapshot.runtime.downloads = [
      {
        model_id: 'denoise_realplksr_1x',
        status: 'downloading',
        progress: 40,
        downloaded_bytes: 12_000_000,
        total_bytes: 29_559_554,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(snapshot));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    render(App);

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Processing · 31%'),
    );
    expect(screen.getByText(/^Also downloading RealPLKSR Denoise · \d+%$/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Cancel download/ })).toBeNull();
  });

  it('shows the idle summary when status_title is Download stopped with a selected photo', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.runtime.status_title = 'Download stopped';
    api.bootstrap.mockResolvedValue(structuredClone(snapshot));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    render(App);

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Download stopped'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toMatch(/→.*GPU$/);
  });

  it('asks for all missing Start models at once, shows then-verb, cancels all, and starts once all resolve', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'localsr_quick_x4_v1',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    for (const model of snapshot.catalog.models) {
      if (['localsr_quick_x4_v1', 'denoise_realplksr_1x'].includes(model.model_id)) {
        model.installed = false;
      }
    }
    const pending = new Map<string, { resolve: () => void; reject: (err: Error) => void }>();
    api.downloadModel.mockImplementation(
      (id: string) =>
        new Promise<undefined>((resolve, reject) => {
          pending.set(id, { resolve: () => resolve(undefined), reject });
        }),
    );
    api.cancelDownload.mockImplementation(async (id: string) => {
      pending.get(id)?.reject(new Error('download cancelled'));
      return undefined;
    });
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: /^Download .*then upscale$/ }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledTimes(2));
    expect(api.downloadModel).toHaveBeenCalledWith('denoise_realplksr_1x', false);
    expect(api.downloadModel).toHaveBeenCalledWith('localsr_quick_x4_v1', false);
    expect(document.querySelector('.status-detail')?.textContent).toMatch(/then upscale$/);

    await user.click(screen.getByRole('button', { name: 'Cancel downloads' }));
    await waitFor(() => expect(api.cancelDownload).toHaveBeenCalledTimes(2));
    expect(api.startJobs).not.toHaveBeenCalled();

    pending.clear();
    api.downloadModel.mockImplementation(async (id: string) => {
      snapshot.catalog.models.find((m) => m.model_id === id)!.installed = true;
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
      return undefined;
    });
    await user.click(await screen.findByRole('button', { name: /^Download .*then upscale$/ }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
  });

  it('shows · then upscale all 7 while downloading a batch of 7 photos', async () => {
    const photos = Array.from({ length: 7 }, (_, i) => image(`p${i + 1}`, i === 0));
    const snapshot = readySnapshot(photos);
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'quick';
    snapshot.settings.selected_model_id = 'localsr_quick_x4_v1';
    snapshot.catalog.models.find((m) => m.model_id === 'localsr_quick_x4_v1')!.installed = false;
    api.downloadModel.mockImplementation(() => new Promise<undefined>(() => {}));
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('button', { name: /^Download .*then upscale all 7$/ }));
    await waitFor(() =>
      expect(document.querySelector('.status-detail')?.textContent).toMatch(/then upscale all 7$/),
    );
  });

  it('shows failure lines by cause without a dialog, clears on retry, and offers Open library for non-plan models', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'localsr_quick_x4_v1',
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    for (const model of snapshot.catalog.models) {
      if (['localsr_quick_x4_v1', 'denoise_realplksr_1x'].includes(model.model_id)) {
        model.installed = false;
      }
    }
    const pending = new Map<string, { resolve: () => void; reject: (err: Error) => void }>();
    api.downloadModel.mockImplementation(
      (id: string) =>
        new Promise<undefined>((resolve, reject) => {
          pending.set(id, { resolve: () => resolve(undefined), reject });
        }),
    );
    const user = await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    await user.click(screen.getByRole('button', { name: /^Download .*then upscale$/ }));
    await waitFor(() => expect(pending.size).toBe(2));

    emitWorker({
      type: 'download-failed',
      data: {
        model_id: 'localsr_quick_x4_v1',
        error_message: 'timeout',
        reason: 'offline',
        downloaded_bytes: 12_000_000,
        total_bytes: 25_000_000,
      },
    });
    pending.get('localsr_quick_x4_v1')?.reject(new Error('timeout'));
    pending.get('denoise_realplksr_1x')?.resolve();

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe(
        'Download interrupted',
      ),
    );
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('LocalSR Photo S');
    expect(alert.textContent).toContain('kept at');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(api.startJobs).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /^Download .*then upscale$/ })).toBeTruthy();

    // Retry clears the failure line at download-queued.
    pending.clear();
    await user.click(screen.getByRole('button', { name: /^Download .*then upscale$/ }));
    emitWorker({
      type: 'download-queued',
      data: { model_id: 'localsr_quick_x4_v1', total_bytes: 25_000_000 },
    });
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());

    // Damaged reason.
    emitWorker({
      type: 'download-failed',
      data: {
        model_id: 'localsr_quick_x4_v1',
        error_message: 'checksum mismatch',
        reason: 'damaged',
        downloaded_bytes: 0,
        total_bytes: 25_000_000,
      },
    });
    pending.get('localsr_quick_x4_v1')?.reject(new Error('checksum mismatch'));
    pending.get('denoise_realplksr_1x')?.resolve();
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toContain('arrived damaged and was removed'),
    );

    // Disk full reason.
    pending.clear();
    await user.click(screen.getByRole('button', { name: /^Download .*then upscale$/ }));
    emitWorker({
      type: 'download-failed',
      data: {
        model_id: 'localsr_quick_x4_v1',
        error_message: 'not enough disk space: needs 50 MB',
        reason: 'disk_full',
        downloaded_bytes: 0,
        total_bytes: 25_000_000,
      },
    });
    pending.get('localsr_quick_x4_v1')?.reject(new Error('not enough disk space: needs 50 MB'));
    pending.get('denoise_realplksr_1x')?.resolve();
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toBe('Not enough disk space: needs 50 MB.'),
    );

    // Failed model not in the plan offers Open library link.
    emitWorker({
      type: 'download-queued',
      data: { model_id: 'hat_l_x4_imagenet', total_bytes: 100_000_000 },
    });
    emitWorker({
      type: 'download-failed',
      data: {
        model_id: 'hat_l_x4_imagenet',
        error_message: 'HTTP 503',
        reason: 'server',
        downloaded_bytes: 0,
        total_bytes: 100_000_000,
      },
    });
    const openLink = await screen.findByRole('button', { name: 'Open library' });
    await user.click(openLink);
    expect(await screen.findByRole('dialog', { name: 'Model library' })).toBeTruthy();
  });
});

/** A host whose snapshot follows what the window saves and selects, as the real one does. */
function followingHost(base: AppSnapshot): AppSnapshot {
  const host = structuredClone(base);
  api.saveSettings.mockImplementation(async (settings: UiSettings) => {
    host.settings = structuredClone(settings);
  });
  api.selectMedia.mockImplementation(async (id: string) => {
    host.media = host.media.map((media) => ({ ...media, selected: media.id === id }));
  });
  api.refreshSnapshot.mockImplementation(async () => structuredClone(host));
  return host;
}

describe('Download, then start: only what Start was pressed for', () => {
  const BEST = 'realplksr_nomoswebphoto_x4';

  /** One photo upscale whose Best model still needs its download, held open until `finish`. */
  async function pressDownloadThenUpscale(media: MediaItem[], base?: AppSnapshot) {
    const snapshot = base ?? readySnapshot(media);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      batch_mode: false,
      quality: 'best',
      selected_model_id: BEST,
    });
    snapshot.catalog.models.find((model) => model.model_id === BEST)!.installed = false;
    let finish!: () => void;
    api.downloadModel.mockImplementationOnce(
      () =>
        new Promise<undefined>((resolve) => {
          finish = () => resolve(undefined);
        }),
    );
    const user = await mountWith(snapshot);
    const host = followingHost(snapshot);
    const only = screen.queryByRole('button', { name: /^Only this one$/ });
    if (only) await user.click(only);
    else
      await user.click(screen.getByRole('button', { name: /^Download [\d.]+ MB, then upscale$/ }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith(BEST, false));
    const done = () => {
      host.catalog.models.find((model) => model.model_id === BEST)!.installed = true;
      finish();
    };
    return { user, host, done };
  }

  async function expectPressStart(): Promise<void> {
    const note = () => document.querySelector('.status-detail')?.textContent;
    // Whichever comes first: a start, or the line that asks for one.
    await waitFor(() =>
      expect(
        api.startJobs.mock.calls.length + api.startEdit.mock.calls.length > 0 ||
          note() === 'Downloaded. Press Start.',
      ).toBe(true),
    );
    expect(api.startJobs).not.toHaveBeenCalled();
    expect(api.startEdit).not.toHaveBeenCalled();
    expect(note()).toBe('Downloaded. Press Start.');
    expect(document.querySelector('.status-detail')?.getAttribute('role')).toBe('status');
  }

  it('starts the photo it was pressed for when nothing changed', async () => {
    const { done } = await pressDownloadThenUpscale([image('first', true), image('second')]);
    done();
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    const input = api.startJobs.mock.calls[0][0] as StartBatchInput;
    expect(input.task).toBe('upscale');
    expect(input.media_ids).toEqual(['first']);
    expect(document.querySelector('.status-detail')?.textContent).not.toBe(
      'Downloaded. Press Start.',
    );
  });

  it('still starts after another model was chosen during the download', async () => {
    const { user, done } = await pressDownloadThenUpscale([image('first', true)]);
    await user.click(screen.getByRole('button', { name: 'Quick' }));
    done();
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    const input = api.startJobs.mock.calls[0][0] as StartBatchInput;
    expect(input.media_ids).toEqual(['first']);
    expect(input.model_id).not.toBe(BEST);
  });

  it('does not upscale a photo selected during the download', async () => {
    const { user, done } = await pressDownloadThenUpscale([image('first', true), image('second')]);
    await user.click(screen.getByRole('button', { name: /^second\.png/ }));
    done();
    await expectPressStart();
  });

  it('does not start a video looked at during the download', async () => {
    const { user, done } = await pressDownloadThenUpscale([image('photo', true), video('clip')]);
    await user.click(screen.getByRole('button', { name: /^▶ clip\.mp4/ }));
    done();
    await expectPressStart();
  });

  it('does not start a half-typed edit after switching to Edit during the download', async () => {
    const { user, done } = await pressDownloadThenUpscale([], editSnapshot(36));
    await chooseTask(user, /^Edit$/);
    await user.type(screen.getByLabelText('What to change'), 'Remove the');
    done();
    await expectPressStart();
  });
});

describe('Presets, recipes and workflows while a run locks the settings', () => {
  const MODEL = 'realesrgan_x4plus';

  function runningSnapshot(): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'custom',
      selected_model_id: MODEL,
      output_scale: 4,
      precision: 'fp32',
      tile_size: 256,
      halo: 32,
      safe_memory: false,
      recipe_pins: ['two'],
    });
    snapshot.recipes = [
      {
        id: 'two',
        name: 'Half size',
        task: 'upscale',
        model_id: MODEL,
        output_scale: 2,
        tile_size: 256,
        halo: 32,
        precision: 'fp32',
        safe_memory: false,
      } as Recipe,
    ];
    snapshot.jobs = [
      {
        id: 'job-1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        progress: 10,
        output_path: '',
        error: '',
        created_at: Date.now(),
        model_id: MODEL,
        model_label: 'x',
        elapsed_seconds: 0,
      } as unknown as JobRecord,
    ];
    snapshot.runtime.active_job_id = 'job-1';
    return snapshot;
  }

  async function expectLocked(): Promise<void> {
    const dialog = await screen.findByRole('dialog', { name: 'Settings are locked' });
    expect(dialog.textContent).toContain('Finish or cancel the run to change settings.');
  }

  it('a pinned recipe shortcut changes nothing, so Update never offers to overwrite the recipe', async () => {
    const snapshot = runningSnapshot();
    const user = await mountWith(snapshot);
    const host = followingHost(snapshot);
    api.saveSettings.mockClear();
    await chooseMenuItem('preset.recipe.two');
    await expectLocked();
    expect(api.saveSettings).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'OK' }));
    // The queue ends.
    host.runtime.active_job_id = '';
    host.jobs = host.jobs.map((job) => ({ ...job, status: 'completed', progress: 100 }));
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Recipes' })).toBeTruthy());
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(screen.queryByRole('button', { name: 'Update “Half size”' })).toBeNull();
    expect(api.saveRecipe).not.toHaveBeenCalled();
  });

  it('Quick, Best and a pinned workflow say why nothing changes', async () => {
    const snapshot = runningSnapshot();
    const user = await mountWith(snapshot);
    followingHost(snapshot);
    api.saveSettings.mockClear();
    for (const action of ['preset.quick', 'preset.best', 'preset.recipe.workflow.old-scan']) {
      await chooseMenuItem(action);
      await expectLocked();
      await user.click(screen.getByRole('button', { name: 'OK' }));
    }
    expect(api.saveSettings).not.toHaveBeenCalled();
  });
});

describe('A refresh in flight and a newer settings change', () => {
  it('keeps the change on screen and in the next save', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    const user = await mountWith(snapshot);
    await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());
    const hostBefore = structuredClone(snapshot);
    const saved = api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings | undefined;
    if (saved) hostBefore.settings = structuredClone(saved);
    // A refresh asked for just before the click; the host answers it after the click.
    let answer!: (value: AppSnapshot) => void;
    api.refreshSnapshot.mockImplementationOnce(
      () =>
        new Promise<AppSnapshot>((resolve) => {
          answer = resolve;
        }),
    );
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() => expect(answer).toBeTypeOf('function'));
    api.saveSettings.mockClear();
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    expect((api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings).fixes).toEqual(['noise']);
    answer(structuredClone(hostBefore));
    await tick();
    await tick();
    expect((screen.getByRole('checkbox', { name: 'Noise' }) as HTMLInputElement).checked).toBe(
      true,
    );
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    expect([...(api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings).fixes].sort()).toEqual([
      'blur',
      'noise',
    ]);
  });
});

describe('Job progress while a model downloads', () => {
  it('shows the pulse that waits when a download message comes in, instead of dropping it', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.jobs = [
      {
        id: 'j1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 1,
        model_id: 'localsr_quick_x4_v1',
        model_label: 'Quick',
      } as unknown as JobRecord,
    ];
    snapshot.runtime.active_job_id = 'j1';
    await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const bar = () =>
      document.querySelector('[aria-label="Job progress"]')?.getAttribute('aria-valuenow');
    emitWorker({
      type: 'progress',
      data: { job_id: 'j1', percentage: 40, completed_tiles: 40, total_tiles: 100 },
    });
    // The host reports a download every second, so one always comes within the pulse's wait.
    emitWorker({
      type: 'download-progress',
      data: {
        model_id: 'seedvr2_3b',
        downloaded_bytes: 4 * 1024 * 1024,
        total_bytes: 3e9,
        progress: 0.1,
        phase: 'downloading',
        received_bytes: 4 * 1024 * 1024,
      },
    });
    await new Promise((resolve) => setTimeout(resolve, 150));
    await tick();
    expect(bar()).toBe('40');
  });

  it('updates the sidebar running row live from progress events with no refresh while another file is selected', async () => {
    const first = image('first', true);
    const clip = video('clip', false);
    const snapshot = readySnapshot([first, clip]);
    snapshot.settings.task = 'upscale';
    snapshot.runtime.active_job_id = 'job-clip';
    snapshot.runtime.progress = 10;
    snapshot.runtime.status_title = 'Enhancing video';
    snapshot.runtime.job_steps = [
      {
        kind: 'stabilise',
        fix: '',
        model_id: '',
        state: 'done',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'restore',
        fix: 'noise',
        model_id: 'denoise_realplksr_1x',
        state: 'done',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'video',
        fix: '',
        model_id: 'span_photo_x4',
        state: 'running',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'deflicker',
        fix: '',
        model_id: '',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'interpolate',
        fix: '',
        model_id: 'rife_4_26',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'audio_denoise',
        fix: '',
        model_id: 'deepfilternet3',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
    ];
    snapshot.jobs = [
      {
        id: 'job-clip',
        media_id: clip.id,
        media_name: clip.name,
        media_kind: 'video',
        status: 'running',
        progress: 10,
        output_path: '',
        error: '',
        created_at: 1,
        model_label: 'SPAN ×4',
      } as unknown as JobRecord,
    ];
    api.bootstrap.mockResolvedValue(structuredClone(snapshot));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    render(App);
    await screen.findByText('Step 3 of 6 · 10%');
    api.refreshSnapshot.mockClear();

    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    const queueState = () =>
      document.querySelectorAll('.media-row')[1]?.querySelector('.queue-state')?.textContent;
    const statusText = () => document.querySelector('.status-copy strong')?.textContent ?? '';

    expect(queueState()).toBe('Step 3 of 6 · 10%');
    expect(statusText()).toContain('10%');

    emitWorker({
      type: 'progress',
      data: { job_id: 'job-clip', percentage: 40, completed_tiles: 4, total_tiles: 10 },
    });
    await waitFor(() => expect(queueState()).toBe('Step 3 of 6 · 40%'));
    expect(statusText()).toContain('40%');
    expect(api.refreshSnapshot).not.toHaveBeenCalled();

    emitWorker({
      type: 'stage_started',
      data: { job_id: 'job-clip', stage_index: 3, stage_count: 6, step: 'deflicker' },
    });
    await waitFor(() => expect(queueState()).toBe('Step 4 of 6'));
    expect(
      document
        .querySelectorAll('.media-row')[1]
        ?.querySelector('[role="progressbar"]')
        ?.hasAttribute('aria-valuenow'),
    ).toBe(false);

    emitWorker({
      type: 'progress',
      data: { job_id: 'job-clip', percentage: 75, completed_tiles: 3, total_tiles: 4 },
    });
    await waitFor(() => expect(queueState()).toBe('Step 4 of 6 · 75%'));
    expect(statusText()).toContain('75%');
    expect(api.refreshSnapshot).not.toHaveBeenCalled();
  });
});

describe('Quick and Best shortcuts in Edit', () => {
  it('do not toggle Lightning and say Edit has no Quick or Best, even when Lightning is offered', async () => {
    const snapshot = qualitySnapshot(16, ['model', 'file']);
    await mountWith(snapshot);
    followingHost(snapshot);
    const sw = screen.getByRole('switch', { name: 'Lightning' }) as HTMLInputElement;
    expect(sw.checked).toBe(true);
    await chooseMenuItem('preset.best');
    const dialog = await screen.findByRole('dialog', { name: 'No Quick or Best here' });
    expect(dialog.textContent).not.toContain('Choose a task');
    expect(sw.checked).toBe(true);
  });

  it('say Edit has no Quick or Best on FLUX.2 klein, instead of asking for a task', async () => {
    const snapshot = qualitySnapshot(16, ['model', 'file'], 'flux2_klein_4b_q4_0');
    await mountWith(snapshot);
    await chooseMenuItem('preset.quick');
    const dialog = await screen.findByRole('dialog', { name: 'No Quick or Best here' });
    expect(dialog.textContent).not.toContain('Choose a task');
  });
});

describe('Step names', () => {
  it('shows the viewer label, status bar title and plan line marks for a four-step job running step 2, and hides label and marks when another file is selected', async () => {
    const first = image('photo', true);
    const second = image('other', false);
    const snapshot = readySnapshot([first, second]);
    snapshot.settings = {
      ...snapshot.settings,
      task: 'upscale',
      output_scale: 4,
      fixes: ['jpeg', 'colour', 'noise'],
      fix_stages: [
        { fix: 'jpeg', model_id: 'fbcnn_color' },
        { fix: 'colour', model_id: 'ddcolor_modelscope' },
        { fix: 'noise', model_id: 'denoise_realplksr_1x' },
      ],
      selected_model_id: 'span_photo_x4',
    };
    for (const model of snapshot.catalog.models) model.installed = true;
    snapshot.jobs = [
      {
        id: 'job-steps',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        output_path: '',
        progress: 0,
        error: '',
        created_at: 1,
        model_id: 'span_photo_x4',
      },
    ];
    api.selectMedia.mockImplementation(async (id: string) => {
      snapshot.media.forEach((item) => (item.selected = item.id === id));
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });

    const user = await mountWith(snapshot);
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    await waitFor(() => expect(green2PlanLine()).toBe('JPEG → Colour → Noise → Upscale 4×'));

    const emitWorker = api.listenForWorker.mock.calls[0]?.[0] as (message: WorkerEnvelope) => void;
    const emit = (message: WorkerEnvelope) => {
      snapshot.runtime = applyWorkerEnvelope(snapshot, message).runtime;
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
      emitWorker(message);
    };
    const jobSteps = [
      {
        kind: 'deblock',
        fix: 'jpeg',
        model_id: 'fbcnn_color',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'restore',
        fix: 'colour',
        model_id: 'ddcolor_modelscope',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'restore',
        fix: 'noise',
        model_id: 'denoise_realplksr_1x',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'upscale',
        fix: '',
        model_id: 'span_photo_x4',
        state: 'waiting',
        note: '',
        preview_url: '',
        kept: false,
      },
    ];
    emit({ type: 'job_started', data: { job_id: 'job-steps', job_steps: jobSteps } });
    emit({
      type: 'stage_started',
      data: {
        job_id: 'job-steps',
        stage_index: 0,
        stage_count: 4,
        step: 'deblock',
        fix: 'jpeg',
        model_id: 'fbcnn_color',
      },
    });
    emit({
      type: 'stage_result',
      data: {
        job_id: 'job-steps',
        stage_index: 0,
        stage_count: 4,
        step: 'deblock',
        fix: 'jpeg',
        skipped: false,
        note: '',
        preview_url: 'data:image/jpeg;base64,jpeg-done',
      },
    });
    emit({
      type: 'stage_started',
      data: {
        job_id: 'job-steps',
        stage_index: 1,
        stage_count: 4,
        step: 'restore',
        fix: 'colour',
        model_id: 'ddcolor_modelscope',
      },
    });
    emit({
      type: 'progress',
      data: { job_id: 'job-steps', percentage: 31, completed_tiles: 0, total_tiles: 1 },
    });

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe(
        'Step 2 of 4 · Colour · 31%',
      ),
    );
    const stepLabelEl = document.querySelector('.step-label') as HTMLElement;
    expect(stepLabelEl).toBeTruthy();
    expect(stepLabelEl.getAttribute('aria-hidden')).toBe('true');
    expect(stepLabelEl.querySelector('.activity-dot')).toBeTruthy();
    expect(stepLabelEl.textContent).toBe('Step 2 of 4 · Colour');

    const planTrigger = foot.querySelector('.foot-plan') as HTMLElement;
    expect(planTrigger.getAttribute('aria-label')).toBe(
      'Advanced settings: Plan: JPEG done, Colour running, Noise, Upscale 4×',
    );
    expect(planTrigger.querySelector('.foot-advanced-value.marked')?.textContent).toBe(
      '✓ JPEG → Colour → Noise → Upscale 4×',
    );
    expect(planTrigger.querySelector('.foot-plan-step.done')?.textContent).toBe('✓ JPEG');
    expect(planTrigger.querySelector('.foot-plan-step.running')?.textContent).toBe('Colour');
    expect(
      Array.from(planTrigger.querySelectorAll('.foot-plan-step.waiting')).map(
        (el) => el.textContent,
      ),
    ).toEqual(['Noise', 'Upscale 4×']);

    // Selecting another file hides the viewer label and plan-line marks while keeping the global bar title.
    await user.click(screen.getByRole('button', { name: /^other\.png/ }));
    await waitFor(() => expect(document.title).toContain('other.png'));
    expect(document.querySelector('.step-label')).toBeNull();
    expect(foot.querySelectorAll('.foot-plan-step')).toHaveLength(0);
    expect(foot.querySelector('.foot-plan')?.getAttribute('aria-label')).toBe(
      'Advanced settings: Plan: JPEG, Colour, Noise, Upscale 4×',
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe(
      'Step 2 of 4 · Colour · 31%',
    );
  });

  it('holds a skipped step label in the viewer for 4 s and hides label and marks for a one-step job', async () => {
    const photo = image('photo', true);
    const snapshot = readySnapshot([photo]);
    snapshot.settings = {
      ...snapshot.settings,
      task: 'upscale',
      output_scale: 4,
      fixes: ['blur', 'colour', 'noise'],
      fix_stages: [
        { fix: 'blur', model_id: 'nafnet_gopro_deblur' },
        { fix: 'jpeg', model_id: 'fbcnn_color' },
        { fix: 'noise', model_id: 'denoise_realplksr_1x' },
      ],
      selected_model_id: 'span_photo_x4',
    };
    for (const model of snapshot.catalog.models) model.installed = true;
    snapshot.jobs = [
      {
        id: 'job-skip',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        output_path: '',
        progress: 0,
        error: '',
        created_at: 1,
        model_id: 'span_photo_x4',
      },
    ];

    await mountWith(snapshot);
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    await waitFor(() => expect(green2PlanLine()).toBe('Blur → JPEG → Noise → Upscale 4×'));
    const emitWorker = api.listenForWorker.mock.calls[0]?.[0] as (message: WorkerEnvelope) => void;

    vi.useFakeTimers();
    try {
      emitWorker({
        type: 'job_started',
        data: {
          job_id: 'job-skip',
          job_steps: [
            {
              kind: 'restore',
              fix: 'blur',
              model_id: 'nafnet_gopro_deblur',
              state: 'waiting',
              note: '',
              preview_url: '',
              kept: false,
            },
            {
              kind: 'deblock',
              fix: 'jpeg',
              model_id: 'fbcnn_color',
              state: 'waiting',
              note: '',
              preview_url: '',
              kept: false,
            },
            {
              kind: 'restore',
              fix: 'noise',
              model_id: 'denoise_realplksr_1x',
              state: 'waiting',
              note: '',
              preview_url: '',
              kept: false,
            },
            {
              kind: 'upscale',
              fix: '',
              model_id: 'span_photo_x4',
              state: 'waiting',
              note: '',
              preview_url: '',
              kept: false,
            },
          ],
        },
      });
      emitWorker({
        type: 'stage_started',
        data: {
          job_id: 'job-skip',
          stage_index: 0,
          stage_count: 4,
          step: 'restore',
          fix: 'blur',
          model_id: 'nafnet_gopro_deblur',
        },
      });
      await tick();
      expect(document.querySelector('.step-label')?.textContent).toBe('Step 1 of 4 · Blur');

      emitWorker({
        type: 'stage_result',
        data: {
          job_id: 'job-skip',
          stage_index: 0,
          stage_count: 4,
          step: 'restore',
          fix: 'blur',
          skipped: true,
          note: 'Blur model did not improve this image.',
        },
      });
      await tick();
      emitWorker({
        type: 'stage_started',
        data: {
          job_id: 'job-skip',
          stage_index: 1,
          stage_count: 4,
          step: 'deblock',
          fix: 'jpeg',
          model_id: 'fbcnn_color',
        },
      });
      await tick();

      // Status bar and plan line advance at once while the skipped label stays for 4 s.
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Step 2 of 4 · JPEG');
      expect(foot.querySelector('.foot-plan')?.getAttribute('aria-label')).toBe(
        'Advanced settings: Plan: Blur skipped, JPEG running, Noise, Upscale 4×',
      );
      expect(document.querySelector('.step-label')?.textContent).toBe('Step 1 of 4 · Blur skipped');

      await vi.advanceTimersByTimeAsync(3999);
      await tick();
      expect(document.querySelector('.step-label')?.textContent).toBe('Step 1 of 4 · Blur skipped');

      await vi.advanceTimersByTimeAsync(1);
      await tick();
      expect(document.querySelector('.step-label')?.textContent).toBe('Step 2 of 4 · JPEG');
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows no viewer label or plan marks for a one-step job', async () => {
    const photo = image('photo', true);
    const snapshot = readySnapshot([photo]);
    snapshot.settings = {
      ...snapshot.settings,
      task: 'upscale',
      output_scale: 4,
      fixes: [],
      fix_stages: [],
      selected_model_id: 'span_photo_x4',
    };
    for (const model of snapshot.catalog.models) model.installed = true;
    snapshot.jobs = [
      {
        id: 'job-one',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        output_path: '',
        progress: 0,
        error: '',
        created_at: 1,
        model_id: 'span_photo_x4',
      },
    ];

    await mountWith(snapshot);
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    await waitFor(() => expect(green2PlanLine()).toBe('Upscale 4×'));
    const emitWorker = api.listenForWorker.mock.calls[0]?.[0] as (message: WorkerEnvelope) => void;
    emitWorker({
      type: 'job_started',
      data: {
        job_id: 'job-one',
        job_steps: [
          {
            kind: 'upscale',
            fix: '',
            model_id: 'span_photo_x4',
            state: 'waiting',
            note: '',
            preview_url: '',
            kept: false,
          },
        ],
      },
    });
    emitWorker({
      type: 'stage_started',
      data: {
        job_id: 'job-one',
        stage_index: 0,
        stage_count: 1,
        step: 'upscale',
        fix: '',
        model_id: 'span_photo_x4',
      },
    });

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Enhancing'),
    );
    expect(document.querySelector('.step-label')).toBeNull();
    expect(foot.querySelectorAll('.foot-plan-step')).toHaveLength(0);
    expect(foot.querySelector('.foot-plan')?.getAttribute('aria-label')).toBe(
      'Advanced settings: Plan: Upscale 4×',
    );
  });
});

describe('Step chips', () => {
  function setupLastSteps(
    steps: NonNullable<AppSnapshot['runtime']['last_steps']>['steps'],
    options: { jobId?: string; media?: MediaItem; jobs?: JobRecord[]; batchIds?: string[] } = {},
  ) {
    const media = options.media ?? image('photo', true);
    const jobId = options.jobId ?? 'job-steps';
    const snapshot = readySnapshot([media]);
    snapshot.jobs = options.jobs ?? [
      {
        id: jobId,
        media_id: media.id,
        media_name: media.name,
        media_kind: media.kind,
        status: 'completed',
        progress: 100,
        output_path: `/out/${jobId}.png`,
        error: '',
        created_at: 1,
        model_id: 'span_photo_x4',
      },
    ];
    snapshot.runtime.last_output_path = `/out/${jobId}.png`;
    snapshot.runtime.active_batch_job_ids = options.batchIds ?? [];
    snapshot.runtime.last_steps =
      media.kind === 'image'
        ? {
            job_id: jobId,
            media_id: media.id,
            steps,
          }
        : null;
    let generation = 0;
    snapshot.runtime.comparison_pair = {
      media_id: '',
      generation: 0,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
      if (!pair) return;
      generation += 1;
      snapshot.runtime.comparison_pair = {
        media_id: mediaId,
        generation,
        showing:
          pair.showing === 'original'
            ? { target_id: 'original', preview_data_url: '', width: 640, height: 480 }
            : {
                target_id: pair.showing,
                preview_data_url: `data:image/jpeg;base64,${encodeURIComponent(pair.showing)}`,
                width: pair.showing.includes('#') ? 640 : 2560,
                height: pair.showing.includes('#') ? 480 : 1920,
                preview_width: pair.showing.includes('#') ? 640 : 2048,
                preview_height: pair.showing.includes('#') ? 480 : 1536,
              },
        against: { target_id: pair.against, preview_data_url: '', width: 640, height: 480 },
      };
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    return { snapshot, media, jobId };
  }

  const fourSteps = (): NonNullable<AppSnapshot['runtime']['last_steps']>['steps'] => [
    {
      kind: 'deblock',
      fix: 'jpeg',
      model_id: 'fbcnn_color',
      state: 'done',
      note: '',
      preview_url: '',
      kept: true,
    },
    {
      kind: 'restore',
      fix: 'colour',
      model_id: 'ddcolor_modelscope',
      state: 'done',
      note: '',
      preview_url: '',
      kept: true,
    },
    {
      kind: 'restore',
      fix: 'noise',
      model_id: 'denoise_realplksr_1x',
      state: 'done',
      note: '',
      preview_url: '',
      kept: true,
    },
    {
      kind: 'upscale',
      fix: '',
      model_id: 'span_photo_x4',
      state: 'done',
      note: '',
      preview_url: '',
      kept: false,
    },
  ];

  it('shows Result after each step with JPEG, Colour, Noise, 4× and 4× pressed by default', async () => {
    const { snapshot, jobId } = setupLastSteps(fourSteps());
    api.listMediaResults.mockResolvedValue(
      historyOf('photo', [row(jobId, { model_label: 'SPAN ×4', scale: 4 })]),
    );

    await mountWith(snapshot);

    const group = await screen.findByRole('group', { name: 'Result after each step' });
    const buttons = within(group).getAllByRole('button');
    expect(buttons.map((button) => button.textContent?.trim())).toEqual([
      'JPEG',
      'Colour',
      'Noise',
      '4×',
    ]);
    expect(within(group).getByRole('button', { name: '4×', pressed: true })).toBeTruthy();
    expect(within(group).getByRole('button', { name: 'Noise' }).getAttribute('title')).toBe(
      'The picture after the Noise fix',
    );
    expect(within(group).getByRole('button', { name: '4×' }).getAttribute('title')).toBe(
      'The finished result',
    );
  });

  it('switches the result side when Noise is clicked, shows Loading After Noise… and side label After Noise', async () => {
    const { snapshot, jobId } = setupLastSteps(fourSteps());
    api.listMediaResults.mockResolvedValue(
      historyOf('photo', [row(jobId, { model_label: 'SPAN ×4', scale: 4 })]),
    );

    const user = await mountWith(snapshot);
    await waitFor(() =>
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain(jobId),
    );
    expect(screen.getByRole('button', { name: 'Reveal' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Open' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Use as input' })).toBeTruthy();

    let releaseStep!: () => void;
    const gate = new Promise<void>((resolve) => (releaseStep = resolve));
    const immediate = api.requestImageComparison.getMockImplementation()!;
    api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
      if (pair?.showing === `${jobId}#2`) await gate;
      await immediate(mediaId, pair);
    });

    const group = screen.getByRole('group', { name: 'Result after each step' });
    await user.click(within(group).getByRole('button', { name: 'Noise' }));

    expect(api.requestImageComparison).toHaveBeenCalledWith('photo', {
      showing: `${jobId}#2`,
      against: 'original',
    });
    expect(await screen.findByText('Loading After Noise…')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Use as input' })).toBeNull();

    releaseStep();
    await waitFor(() => expect(screen.queryByText('Loading After Noise…')).toBeNull());

    expect(document.querySelector('.divider-labels')?.textContent).toContain('After Noise');
    expect(document.querySelector('.result-image')?.getAttribute('src')).toContain(
      encodeURIComponent(`${jobId}#2`),
    );
    expect(within(group).getByRole('button', { name: 'Noise', pressed: true })).toBeTruthy();
    expect(within(group).getByRole('button', { name: '4×', pressed: false })).toBeTruthy();

    await user.click(within(group).getByRole('button', { name: '4×' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Reveal' })).toBeTruthy());
  });

  it('disables a skipped step with its note as title, and an unkept step with its error title', async () => {
    const steps = fourSteps();
    steps[0] = {
      kind: 'restore',
      fix: 'blur',
      model_id: 'nafnet_gopro_deblur',
      state: 'skipped',
      note: 'Blur model did not improve this image.',
      preview_url: '',
      kept: false,
    };
    steps[1].kept = false;
    const { snapshot, jobId } = setupLastSteps(steps);
    api.listMediaResults.mockResolvedValue(
      historyOf('photo', [row(jobId, { model_label: 'SPAN ×4', scale: 4 })]),
    );

    await mountWith(snapshot);
    const group = await screen.findByRole('group', { name: 'Result after each step' });
    const blur = within(group).getByRole('button', { name: 'Blur' }) as HTMLButtonElement;
    expect(blur.disabled).toBe(true);
    expect(blur.getAttribute('title')).toBe('Blur model did not improve this image.');

    const colour = within(group).getByRole('button', { name: 'Colour' }) as HTMLButtonElement;
    expect(colour.disabled).toBe(true);
    expect(colour.getAttribute('title')).toBe("This step's picture could not be kept.");
  });

  it('does not show step chips for a video result or a batch', async () => {
    const videoMedia: MediaItem = {
      id: 'video-1',
      path: '/clip.mp4',
      name: 'clip.mp4',
      kind: 'video',
      width: 1920,
      height: 1080,
      frame_count: 100,
      fps: 24,
      duration_seconds: 4,
      preview_data_url: 'data:image/jpeg;base64,v',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const videoSetup = setupLastSteps(fourSteps(), { media: videoMedia, jobId: 'job-v' });
    api.listAllMediaResults.mockResolvedValue([
      historyOf('video-1', [row('job-v', { kind: 'video', output_path: '/out/job-v.mp4' })]),
    ]);
    await mountWith(videoSetup.snapshot);
    await tick();
    expect(screen.queryByRole('group', { name: 'Result after each step' })).toBeNull();

    cleanup();
    const batchSetup = setupLastSteps(fourSteps(), {
      jobId: 'job-b1',
      batchIds: ['job-b1', 'job-b2'],
    });
    batchSetup.snapshot.runtime.last_steps = null;
    api.listMediaResults.mockResolvedValue(historyOf('photo', [row('job-b1')]));
    await mountWith(batchSetup.snapshot);
    await tick();
    expect(screen.queryByRole('group', { name: 'Result after each step' })).toBeNull();
  });
});

describe('Workflows in the library', () => {
  function withoutModels(snapshot: AppSnapshot, ids: string[]): void {
    for (const model of snapshot.catalog.models) {
      if (ids.includes(model.model_id)) model.installed = false;
    }
  }

  it('opens on Recommended with four rows and a card with for, note, plan, download and example', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    withoutModels(snapshot, ['fbcnn_color', 'localsr_quick_x4_v1']);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    const dialog = screen.getByRole('dialog', { name: 'Recipes' });
    expect(
      within(dialog)
        .getAllByRole('button', { pressed: true })
        .some((button) => button.textContent?.startsWith('Recommended')),
    ).toBe(true);
    expect(dialog.querySelectorAll('button.row')).toHaveLength(4);

    await user.click(within(dialog).getByRole('button', { name: /^Web image \(JPEG\)/ }));
    const detail = within(dialog).getByLabelText('Recipe details');
    expect(detail.textContent).toContain('Recommended workflow');
    expect(detail.textContent).toContain(
      'For small, blocky pictures saved from websites or chats.',
    );
    expect(detail.textContent).toContain('Detail the compression destroyed does not come back.');
    expect(detail.textContent).toContain('JPEG');
    expect(detail.textContent).toContain('Upscale 2×');
    expect(detail.textContent).toContain('FBCNN Color');
    expect(detail.textContent).toContain('290 MB to download');
    expect(detail.querySelector('.example img')).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: 'Use workflow' })).toBeTruthy();
  });

  it('Use workflow saves the settings, records the use, closes, and starts nothing', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    const dialog = screen.getByRole('dialog', { name: 'Recipes' });
    await user.click(within(dialog).getByRole('button', { name: /^Low-light phone photo/ }));
    expect(
      within(dialog).getByText(
        'Removes grain at the original size. Very fine texture, such as hair or fabric, can get smoother.',
      ),
    ).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Use workflow' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          task: 'denoise',
          content: 'photo',
          quality: 'quick',
          output_scale: 1,
          selected_model_id: 'denoise_realplksr_1x',
          recipe_recent: ['workflow.low-light'],
        }),
      ),
    );
    expect(screen.queryByRole('dialog', { name: 'Recipes' })).toBeNull();
    expect(api.startJobs).not.toHaveBeenCalled();
  });

  it('Duplicate to My recipes saves an ordinary recipe named like the workflow and applies nothing', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    const dialog = screen.getByRole('dialog', { name: 'Recipes' });
    const before = api.saveSettings.mock.calls.length;
    await user.click(within(dialog).getByRole('button', { name: /^Old scan/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Duplicate to My recipes' }));
    await waitFor(() =>
      expect(api.saveRecipe).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Old scan',
          task: 'upscale',
          model_id: 'localsr_quick_x4_v1',
          quality: 'quick',
          output_scale: 2,
        }),
      ),
    );
    expect(api.saveSettings.mock.calls.length).toBe(before);
  });

  it('a pinned workflow is a menu row that applies it, and the native menu applies it too', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.recipes = [
      {
        id: 'mine',
        name: 'Mine',
        task: 'upscale',
        model_id: 'span_photo_x4',
        output_scale: 4,
        tile_size: 256,
        halo: 16,
        precision: 'fp16',
        safe_memory: false,
      },
    ];
    snapshot.settings.recipe_pins = ['workflow.drawing'];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    const menu = screen.getByRole('group', { name: 'Recipes' });
    const rows = within(menu).getAllByRole('button', { name: /^(Drawing or anime|Mine)/ });
    expect(rows[0].textContent).toContain('Drawing or anime');
    expect(rows[0].textContent).toContain('Upscale 4×');
    await user.click(rows[0]);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          content: 'illustration',
          selected_model_id: 'realesrgan_x4plus_anime_6b',
          recipe_recent: ['workflow.drawing'],
        }),
      ),
    );

    await chooseMenuItem('preset.recipe.workflow.old-scan');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          content: 'photo',
          quality: 'quick',
          selected_model_id: 'localsr_quick_x4_v1',
          recipe_recent: ['workflow.old-scan', 'workflow.drawing'],
        }),
      ),
    );
  });

  it('the native menu action preset.browse opens the Recipes library', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    await mountWith(snapshot);
    await chooseMenuItem('preset.browse');
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Recipes' })).toBeTruthy());
  });
});

describe('Empty screen', () => {
  it('has a link outside the well that opens the library on Recommended, and Use workflow keeps the stage', async () => {
    const snapshot = readySnapshot([]);
    const user = await mountWith(snapshot);
    const link = screen.getByRole('button', { name: 'or start from a workflow…' });
    expect(link.closest('button.well')).toBeNull();
    expect(link.parentElement?.querySelector('button.well')).toBeTruthy();
    await user.click(link);
    const dialog = screen.getByRole('dialog', { name: 'Recipes' });
    expect(dialog.querySelectorAll('button.row')).toHaveLength(4);
    await user.click(within(dialog).getByRole('button', { name: /^Old scan/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Use workflow' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          quality: 'quick',
          selected_model_id: 'localsr_quick_x4_v1',
        }),
      ),
    );
    expect(screen.getByRole('button', { name: 'or start from a workflow…' })).toBeTruthy();
  });
});

describe('Patch', () => {
  function patchSnapshot(media: MediaItem[], settings: Partial<UiSettings> = {}): AppSnapshot {
    const snapshot = readySnapshot(media);
    snapshot.engine!.features.push('patch_preview');
    snapshot.settings = {
      ...snapshot.settings,
      preview_patch_shown: false,
      task: 'upscale',
      ...settings,
    };
    return snapshot;
  }

  const sent = () => api.requestPatchPreview.mock.calls.map(([request]) => request);
  const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

  it('10. asks once, 400 ms after the last of several settings changes', async () => {
    const user = await mountWith(patchSnapshot([image('photo', true)]));
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    expect(sent()[0]).toMatchObject({
      mediaId: 'photo',
      slot: 'a',
      region: { width: 384, height: 384 },
      force: true,
    });
    api.requestPatchPreview.mockClear();

    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(screen.getByRole('checkbox', { name: 'Colour' }));
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1), {
      timeout: 2000,
    });
    await pause(600);
    expect(api.requestPatchPreview).toHaveBeenCalledTimes(1);
    const input = sent()[0].input as StartBatchInput;
    expect(input.fix_stages.map((stage) => stage.fix).sort()).toEqual(['blur', 'colour', 'noise']);
  });

  it('3. a request waiting out its delay does not go out while the plan for a newer change is worked out', async () => {
    const user = await mountWith(patchSnapshot([image('photo', true)]));
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    api.requestPatchPreview.mockClear();

    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await pause(100);
    // The second change: its plan is still being worked out when the first one's delay ends.
    const baseImpl = planFetch.defaultImpl!;
    let release: () => void = () => undefined;
    planFetch.mock.mockImplementationOnce(
      (snapshot, settings, options) =>
        new Promise((resolve) => {
          release = () => resolve(baseImpl(snapshot, settings, options));
        }),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Colour' }));
    await pause(600);
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    release();
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1), {
      timeout: 2000,
    });
    await pause(600);
    expect(api.requestPatchPreview).toHaveBeenCalledTimes(1);
    const input = sent()[0].input as StartBatchInput;
    expect(input.fix_stages.map((stage) => stage.fix).sort()).toEqual(['colour', 'noise']);
  });

  it('13. the fix popover link turns the patch on; with a missing model it opens the library', async () => {
    const user = await mountWith(
      patchSnapshot([image('photo', true)], { preview_patch_shown: false }),
    );
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    let popover = await openGreen2FixTray(user, 'Noise');
    await user.click(within(popover).getByRole('button', { name: 'See on photo' }));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', true),
    );
    cleanup();

    const missing = patchSnapshot([image('photo', true)], {
      preview_patch_shown: false,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'nafnet_sidd_width64' }],
    });
    missing.catalog.models.forEach((model) => (model.installed = false));
    const user2 = await mountWith(missing);
    popover = await openGreen2FixTray(user2, 'Noise');
    expect(within(popover).queryByRole('button', { name: 'See on photo' })).toBeNull();
    await user2.click(within(popover).getByRole('button', { name: 'See example' }));
    expect(await screen.findByRole('dialog', { name: 'Model library' })).toBeTruthy();
  });

  it('14. another file closes it and no request goes out for the next one', async () => {
    const first = patchSnapshot([image('one', true), image('two')]);
    const user = await mountWith(first);
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(sent().at(-1)).toMatchObject({ mediaId: 'one' }));
    api.requestPatchPreview.mockClear();
    api.setPreference.mockClear();
    const next = patchSnapshot([image('one'), image('two', true)]);
    api.refreshSnapshot.mockResolvedValue(structuredClone(next));
    (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false),
    );
    await waitFor(() => expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false'));
    await pause(700);
    expect(screen.queryByRole('group', { name: 'Preview on photo' })).toBeNull();
    expect(document.querySelector('.patch-frame')).toBeNull();
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
  });

  it('16. an empty plan keeps the preview and a dashed square showing the original, says so and cancels the request', async () => {
    const user = await mountWith(patchSnapshot([image('photo', true)]));
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    api.requestPatchPreview.mockClear();
    planFetch.mock.mockImplementation(async () => []);
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() => expect(api.cancelPatchPreview).toHaveBeenCalledWith('a'));
    // The square has no bar of its own for one model: the plan line in the panel foot says it.
    const foot = document.querySelector('.panel-foot') as HTMLElement;
    expect(await within(foot).findByText('Nothing to run')).toBeTruthy();
    const square = document.querySelector('.patch-frame');
    expect(square).not.toBeNull();
    // With one model the square stays dashed until it has an end result.
    expect(square?.classList.contains('dashed')).toBe(true);
    expect(square?.querySelector('img')).toBeNull();
    // Still pressed and able to close it; no requests go out.
    const button = green2PreviewButton();
    expect(button.getAttribute('aria-pressed')).toBe('true');
    expect(button.disabled).toBe(false);
    await pause(700);
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    await user.click(button);
    await waitFor(() => expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false'));
    expect(green2PreviewButton().disabled).toBe(true);
  });
});

describe('Patch lifecycle', () => {
  function lifecycleSnapshot(
    media: MediaItem[] = [image('photo', true)],
    settings: Partial<UiSettings> = {},
  ): AppSnapshot {
    const snapshot = readySnapshot(media);
    snapshot.engine!.features.push('patch_preview');
    snapshot.settings = { ...snapshot.settings, task: 'upscale', ...settings };
    return snapshot;
  }

  const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
  const previewButton = () =>
    screen.getByRole('button', { name: 'Preview on photo' }) as HTMLButtonElement;
  const stateChanged = () => (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
  const queuedJob = (status: 'queued' | 'running') => ({
    id: 'job-1',
    media_id: 'photo',
    media_name: 'photo.png',
    media_kind: 'image' as const,
    status,
    progress: 0,
    output_path: '',
    error: '',
    created_at: 1,
  });

  it('a saved "shown" is written back to false at start and no preview opens', async () => {
    await mountWith(lifecycleSnapshot([image('photo', true)], { preview_patch_shown: true }));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false),
    );
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    await pause(600);
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    expect(document.querySelector('.patch-frame')).toBeNull();
  });

  it('a stored off is written as manual, a stored live as auto', async () => {
    await mountWith(lifecycleSnapshot([image('photo', true)], { preview_patch: 'off' }));
    await waitFor(() => expect(api.setPreference).toHaveBeenCalledWith('preview_patch', 'manual'));
    // Nothing runs by itself, and the button is there again for a click.
    expect(green2PreviewButton()).toBeTruthy();
    await pause(500);
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    cleanup();
    api.setPreference.mockClear();

    await mountWith(lifecycleSnapshot([image('photo', true)], { preview_patch: 'live' }));
    await waitFor(() => expect(api.setPreference).toHaveBeenCalledWith('preview_patch', 'auto'));
    cleanup();
    api.setPreference.mockClear();

    await mountWith(lifecycleSnapshot([image('photo', true)], { preview_patch: 'auto' }));
    await pause(300);
    expect(api.setPreference).not.toHaveBeenCalledWith('preview_patch', expect.anything());
  });

  it('12. a stored live is not written over the mode the user picks while the first write is under way', async () => {
    let release: () => void = () => undefined;
    onTestFinished(() => {
      api.setPreference.mockImplementation(async () => undefined);
    });
    api.setPreference.mockImplementation(async (name: string) => {
      if (name === 'preview_patch_shown') {
        await new Promise<void>((resolve) => {
          release = resolve;
        });
      }
    });
    const user = await mountWith(
      lifecycleSnapshot([image('photo', true)], {
        preview_patch_shown: true,
        preview_patch: 'live',
      }),
    );
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false),
    );
    await chooseMenuItem('app.settings');
    const dialog = await screen.findByRole('dialog', { name: 'Settings' });
    await user.selectOptions(within(dialog).getByLabelText('Preview on photo'), 'manual');
    await waitFor(() => expect(api.setPreference).toHaveBeenCalledWith('preview_patch', 'manual'));
    release();
    await pause(300);
    expect(api.setPreference).not.toHaveBeenCalledWith('preview_patch', 'auto');
  });

  it('12. the preview is not offered until a stored off has been written as manual', async () => {
    let release: () => void = () => undefined;
    onTestFinished(() => {
      api.setPreference.mockImplementation(async () => undefined);
    });
    api.setPreference.mockImplementation(async (name: string) => {
      if (name === 'preview_patch') {
        await new Promise<void>((resolve) => {
          release = resolve;
        });
      }
    });
    await mountWith(lifecycleSnapshot([image('photo', true)], { preview_patch: 'off' }));
    await waitFor(() => expect(api.setPreference).toHaveBeenCalledWith('preview_patch', 'manual'));
    expect(queryGreen2PreviewButton()).toBeNull();
    release();
    await waitFor(() => expect(green2PreviewButton()).toBeTruthy());
  });

  it('a queued job closes the preview and it stays closed when the job is done', async () => {
    const snapshot = lifecycleSnapshot();
    const user = await mountWith(snapshot);
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    api.setPreference.mockClear();

    const queued = structuredClone(snapshot);
    queued.jobs = [queuedJob('queued')];
    api.refreshSnapshot.mockResolvedValue(queued);
    stateChanged();
    await waitFor(() => expect(green2PreviewButton().disabled).toBe(true));
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false);
    await waitFor(() => expect(api.cancelPatchPreview).toHaveBeenCalledWith('a'));

    api.requestPatchPreview.mockClear();
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    stateChanged();
    await waitFor(() => expect(green2PreviewButton().disabled).toBe(false));
    await pause(700);
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    expect(document.querySelector('.patch-frame')).toBeNull();
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
  });

  it('a running job closes it too', async () => {
    const snapshot = lifecycleSnapshot();
    const user = await mountWith(snapshot);
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    const running = structuredClone(snapshot);
    running.runtime.active_job_id = 'job-1';
    running.jobs = [queuedJob('running')];
    api.refreshSnapshot.mockResolvedValue(running);
    stateChanged();
    // While the job runs the status bar holds Cancel in place of Preview.
    await waitFor(() => expect(queryGreen2PreviewButton()).toBeNull());
    expect(document.querySelector('.patch-frame')).toBeNull();
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    stateChanged();
    await waitFor(() => expect(green2PreviewButton().disabled).toBe(false));
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false);
  });

  it('a task without a preview closes it and sends nothing more', async () => {
    const snapshot = lifecycleSnapshot();
    snapshot.engine!.features.push('image_edit');
    const user = await mountWith(snapshot);
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    api.setPreference.mockClear();
    await user.click(screen.getByRole('button', { name: /^Edit/ }));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false),
    );
    await user.click(screen.getByRole('button', { name: /^Upscale/ }));
    await pause(700);
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    expect(api.requestPatchPreview).toHaveBeenCalledTimes(1);
  });

  it('open, close, open writes true last, one write at a time', async () => {
    const user = await mountWith(lifecycleSnapshot());
    let inFlight = 0;
    let overlapped = false;
    const written: unknown[] = [];
    onTestFinished(() => {
      api.setPreference.mockImplementation(async () => undefined);
    });
    api.setPreference.mockImplementation(async (name: string, value: unknown) => {
      if (name !== 'preview_patch_shown') return;
      inFlight++;
      if (inFlight > 1) overlapped = true;
      written.push(value);
      await pause(40);
      inFlight--;
    });
    // The head draws another button while the preview is on: ask again for it each time.
    await user.click(green2PreviewButton());
    await user.click(green2PreviewButton());
    await user.click(green2PreviewButton());
    await waitFor(() => expect(written.length).toBeGreaterThan(0));
    await pause(300);
    expect(overlapped).toBe(false);
    expect(written.at(-1)).toBe(true);
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('true');
  });

  it('a rejected request shows as failed with Try again', async () => {
    const user = await mountWith(lifecycleSnapshot());
    api.requestPatchPreview.mockRejectedValueOnce('That file has moved.');
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    // The square says it with the reason, and Retry asks again.
    const failed = await screen.findByRole('alert');
    expect(failed.textContent).toContain('That file has moved.');
    api.requestPatchPreview.mockClear();
    await user.click(within(failed).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    expect(api.requestPatchPreview.mock.calls[0][0]).toMatchObject({ force: true });
    await waitFor(() => expect(screen.queryByText('That file has moved.')).toBeNull());
  });

  /** Photo with a finished result, as after a job: the viewer opens in Split. */
  function resultSnapshot(): AppSnapshot {
    const snapshot = lifecycleSnapshot();
    snapshot.jobs = [
      {
        id: 'done',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/photo_up.png',
        error: '',
        created_at: 1,
      },
    ];
    snapshot.runtime.last_output_path = '/out/photo_up.png';
    snapshot.runtime.result_preview_data_url = 'data:image/jpeg;base64,result';
    snapshot.runtime.comparison_pair = {
      media_id: '',
      generation: 0,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    api.listMediaResults.mockRejectedValue(new Error('history unavailable'));
    return snapshot;
  }

  it('after a result one click opens the preview on Original; Split from the View menu closes it and requests stop', async () => {
    const user = await mountWith(resultSnapshot());
    expect(await screen.findByRole('slider', { name: 'Before and after comparison' })).toBeTruthy();
    // Split shows, so the button is not pressed: no bar, no frame, no request.
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    expect(screen.queryByRole('group', { name: 'Preview on photo' })).toBeNull();
    expect(api.requestPatchPreview).not.toHaveBeenCalled();

    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('true');
    expect(screen.queryByRole('slider', { name: 'Before and after comparison' })).toBeNull();
    expect(document.querySelector('.patch-frame')).not.toBeNull();

    api.setPreference.mockClear();
    api.cancelPatchPreview.mockClear();
    api.requestPatchPreview.mockClear();
    await chooseMenuItem('view.compare-split');
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false),
    );
    await waitFor(() => expect(api.cancelPatchPreview).toHaveBeenCalledWith('a'));
    expect(await screen.findByRole('slider', { name: 'Before and after comparison' })).toBeTruthy();
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    expect(screen.queryByRole('group', { name: 'Preview on photo' })).toBeNull();
    // Hidden means silent: a settings change asks for nothing.
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await pause(700);
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
  });

  it('Esc and P close and open the preview with focus on nothing', async () => {
    const user = await mountWith(lifecycleSnapshot());
    await user.keyboard('p');
    await waitFor(() => expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('true'));
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    api.setPreference.mockClear();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false'));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', false),
    );
    await waitFor(() => expect(api.cancelPatchPreview).toHaveBeenCalledWith('a'));
  });

  it('on a page of its own, the preview opened from a row says Back to it, and goes there with focus on it', async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({
        matches: true,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
      })),
    );
    const snapshot = lifecycleSnapshot([image('photo', true)], {
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      fixes: ['noise'],
    });
    const user = await mountWith(snapshot);
    const popover = await openGreen2FixTray(user, 'Noise');
    await user.click(within(popover).getByRole('button', { name: 'See on photo' }));
    const back = await screen.findByRole('button', { name: 'Back to Noise' });
    await user.click(back);
    await waitFor(() =>
      expect(document.querySelector('.compact-nav button.active')?.textContent).toBe('Enhance'),
    );
    await waitFor(() =>
      expect(document.activeElement?.closest('.fix-row')?.textContent).toContain('Noise'),
    );
    // Closed, it forgets the row: opened with the button there is no Back.
    await user.click(screen.getByRole('button', { name: 'Close preview' }));
    await user.click(green2PreviewButton());
    await waitFor(() => expect(document.querySelector('.patch-frame')).not.toBeNull());
    expect(screen.queryByRole('button', { name: /^Back to/ })).toBeNull();
  });

  it('on the three-pane layout there is no Back to', async () => {
    const snapshot = lifecycleSnapshot([image('photo', true)], {
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      fixes: ['noise'],
    });
    const user = await mountWith(snapshot);
    const popover = await openGreen2FixTray(user, 'Noise');
    await user.click(within(popover).getByRole('button', { name: 'See on photo' }));
    await waitFor(() => expect(document.querySelector('.patch-frame')).not.toBeNull());
    expect(screen.queryByRole('button', { name: /^Back to/ })).toBeNull();
  });

  it('a video has no Preview button and no request, also with a source player', async () => {
    const snapshot = lifecycleSnapshot([video('clip', true)], {
      task: 'video',
      video_task: 'denoise',
      selected_video_model_id: 'frame_by_frame',
      output_scale: 1,
      preview_patch_shown: true,
    });
    await mountWith(snapshot);
    await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: 'Preview on photo' })).toBeNull();
    await pause(600);
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    expect(document.querySelector('.patch-frame')).toBeNull();
  });
});

describe('Patch, two models', () => {
  function pairSnapshot(settings: Partial<UiSettings> = {}): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features.push('patch_preview');
    snapshot.settings = {
      ...snapshot.settings,
      preview_patch_shown: false,
      task: 'upscale',
      output_scale: 4,
      ...settings,
    };
    return snapshot;
  }

  const sent = () => api.requestPatchPreview.mock.calls.map(([request]) => request);

  async function tryCandidate(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
    await openPlanSheet(user);
    await openFromUpscalerRow(user);
    const library = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('button', { name: /^HAT-S ×4/ }));
    await user.click(within(library).getByRole('button', { name: 'Try on this photo' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
    return await screen.findByRole('group', { name: 'Preview on photo' });
  }

  it('Try on this photo closes the library, asks for slot b with replace, shows both names', async () => {
    const user = await mountWith(pairSnapshot());
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(sent().some((request) => request.slot === 'a')).toBe(true));
    const tab = await tryGreen2Candidate(user);
    await waitFor(() => expect(sent().some((request) => request.slot === 'b')).toBe(true));
    const request = sent().find((entry) => entry.slot === 'b')!;
    expect(request.replace).toEqual({ slot: 'b', fix: 'upscale', model_id: 'hat_s_x4' });
    // The first request of a slot goes out at once, forced, like opening the square.
    expect(request).toMatchObject({ mediaId: 'photo', force: true });
    expect(tab.querySelector('.patch-bar-compare-label')?.textContent).toBe('Upscaler');
    const compare = within(tab).getByRole('group', { name: 'Compare models' });
    const [a, b] = within(compare).getAllByRole('button');
    expect(a.textContent).toMatch(/^\s*A .+/);
    expect(b.textContent).toMatch(/B HAT-S ×4/);
    expect(b.getAttribute('aria-pressed')).toBe('true');
    expect(compare.getAttribute('title')).toBe('Press X to flip');
  });

  it('the button is hidden without the engine feature and disabled without a photo or download', async () => {
    const without = pairSnapshot();
    without.engine!.features = without.engine!.features.filter(
      (feature) => feature !== 'patch_preview',
    );
    const off = await mountWith(without);
    await openAdvancedSettings(off);
    await openUpscalerLibrary(off);
    let library = screen.getByRole('dialog', { name: 'Model library' });
    await off.click(within(library).getByRole('button', { name: /^HAT-S ×4/ }));
    expect(within(library).queryByRole('button', { name: 'Try on this photo' })).toBeNull();
    cleanup();

    const snapshot = pairSnapshot();
    snapshot.catalog.models.find((model) => model.model_id === 'hat_s_x4')!.installed = false;
    const user = await mountWith(snapshot);
    await openAdvancedSettings(user);
    await openUpscalerLibrary(user);
    library = screen.getByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getByRole('button', { name: /^HAT-S ×4/ }));
    const button = within(library).getByRole('button', {
      name: 'Try on this photo',
    }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toBe('Download the model first.');
  });

  it('X flips the pressed side, but not while typing in a field', async () => {
    const user = await mountWith(pairSnapshot());
    const tab = await tryUpscalerOnPhoto(user, /^HAT-S ×4/);
    const compare = within(tab).getByRole('group', { name: 'Compare models' });
    const pressed = () =>
      within(compare)
        .getAllByRole('button')
        .map((button) => button.getAttribute('aria-pressed'));
    expect(pressed()).toEqual(['false', 'true']);
    await user.keyboard('x');
    expect(pressed()).toEqual(['true', 'false']);
    await user.keyboard('x');
    expect(pressed()).toEqual(['false', 'true']);
    const field = document.createElement('input');
    document.body.append(field);
    field.focus();
    await user.keyboard('x');
    field.remove();
    expect(pressed()).toEqual(['false', 'true']);
  });

  it('Use B applies the candidate like Use for this job and the second row goes', async () => {
    const snapshot = pairSnapshot();
    const user = await mountWith(snapshot);
    const tab = await tryUpscalerOnPhoto(user, /^HAT-S ×4/);
    const useB = within(tab).getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
    // W3.11: Use B waits until both sides have settled ready for the square.
    expect(useB.disabled).toBe(true);
    await waitFor(() => expect(sent().some((request) => request.slot === 'a')).toBe(true));
    await waitFor(() => expect(sent().some((request) => request.slot === 'b')).toBe(true));
    const region = sent().at(-1)!.region as import('./lib/types').PatchRegion;
    const readyFor = (modelId: string, url: string) => ({
      state: 'ready' as const,
      media_id: 'photo',
      region,
      estimate_seconds: 0,
      error: '',
      steps: [
        {
          kind: 'upscale',
          fix: '',
          model_id: modelId,
          state: 'done' as const,
          url,
          width: 1536,
          height: 1536,
          seconds: 1.5,
          note: '',
        },
      ],
    });
    const updated = structuredClone(snapshot);
    updated.runtime.patches = {
      a: readyFor('localsr_quick_x4_v1', 'asset://a.png'),
      b: readyFor('hat_s_x4', 'asset://b.png'),
    };
    api.refreshSnapshot.mockResolvedValue(updated);
    (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
    await waitFor(() => expect(useB.disabled).toBe(false), { timeout: 2000 });
    await user.click(useB);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ selected_model_id: 'hat_s_x4' }),
      ),
    );
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare models' })).toBeNull());
    expect(api.cancelPatchPreview).toHaveBeenCalledWith('b');
  });

  it('closing cancels both slots and their timers', async () => {
    const user = await mountWith(pairSnapshot());
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(sent().some((request) => request.slot === 'a')).toBe(true));
    await tryGreen2Candidate(user);
    await waitFor(() => expect(sent().some((request) => request.slot === 'b')).toBe(true));
    api.cancelPatchPreview.mockClear();
    api.requestPatchPreview.mockClear();
    // A settings change starts the 400 ms wait of both slots; closing ends it.
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await user.click(green2PreviewButton());
    await waitFor(() => expect(api.cancelPatchPreview).toHaveBeenCalledWith('a'));
    expect(api.cancelPatchPreview).toHaveBeenCalledWith('b');
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    expect(screen.queryByRole('group', { name: 'Compare models' })).toBeNull();
  });

  it('Keep A drops B and cancels its request', async () => {
    const user = await mountWith(pairSnapshot());
    const tab = await tryUpscalerOnPhoto(user, /^HAT-S ×4/);
    await user.click(within(tab).getByRole('button', { name: 'Keep A' }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare models' })).toBeNull());
    expect(api.cancelPatchPreview).toHaveBeenCalledWith('b');
    expect(sent().filter((request) => request.slot === 'b')).toHaveLength(1);
  });
});

describe('Suggestion preview (W3.9 - W3.12)', () => {
  const NAFNET = 'nafnet_sidd_width64';
  const UPSCALER = 'span_photo_x4';

  function suggestPlan(overrides: Partial<import('./lib/types').AutopilotPlan> = {}) {
    return {
      plan_id: 'ap-1',
      media_id: 'photo',
      quality: 'best',
      data_version: 'v',
      measured: true,
      check: 'checked' as const,
      findings: [
        {
          defect: 'noise',
          level: 'strong' as const,
          severity: 0.8,
          sure: true,
          evidence: { iso: 6400, crops_over: 8 },
        },
      ],
      regions: [
        { x: 16, y: 16, size: 224, noise: 0.2, jpeg: 0.1 },
        { x: 352, y: 208, size: 224, noise: 0.9, jpeg: 0.1 },
      ],
      state: 'suggest' as const,
      change: { fix: 'noise' as const, model_id: NAFNET, strength: 1 },
      reason: { code: 'found', args: { defect: 'noise', level: 'strong' } },
      notes: [],
      added_cost: 79,
      download_bytes: 0,
      ...overrides,
    };
  }

  function suggestSnapshot(
    media: MediaItem[] = [image('photo', true), image('other')],
    planOverrides: Partial<import('./lib/types').AutopilotPlan> = {},
  ): AppSnapshot {
    const snapshot = readySnapshot(media);
    snapshot.engine!.features.push(
      'patch_preview',
      'diagnosis',
      'fix_strength',
      'stage_params_and_masks',
    );
    snapshot.settings = {
      ...snapshot.settings,
      preview_patch_shown: false,
      task: 'upscale',
      quality: 'best',
      output_scale: 4,
      selected_model_id: UPSCALER,
      suggestions: true,
    };
    const nafnet = snapshot.catalog.models.find((m) => m.model_id === NAFNET);
    if (nafnet) nafnet.installed = true;
    const upscaler = snapshot.catalog.models.find((m) => m.model_id === UPSCALER);
    if (upscaler) upscaler.installed = true;
    snapshot.runtime.autopilot = suggestPlan(planOverrides);
    return snapshot;
  }

  const sent = () => api.requestPatchPreview.mock.calls.map(([request]) => request);
  const stateChanged = () => (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();

  function readyPatches(snapshot: AppSnapshot, region: import('./lib/types').PatchRegion) {
    const updated = structuredClone(snapshot);
    updated.runtime.patches = {
      a: {
        state: 'ready',
        media_id: 'photo',
        region,
        estimate_seconds: 0,
        error: '',
        steps: [
          {
            kind: 'upscale',
            fix: '',
            model_id: UPSCALER,
            state: 'done',
            url: 'asset://a-up.png',
            width: 1536,
            height: 1536,
            seconds: 1.5,
            note: '',
          },
        ],
      },
      b: {
        state: 'ready',
        media_id: 'photo',
        region,
        estimate_seconds: 0,
        error: '',
        steps: [
          {
            kind: 'restore',
            fix: 'noise',
            model_id: NAFNET,
            state: 'done',
            url: 'asset://b-noise.png',
            width: 384,
            height: 384,
            seconds: 2.0,
            note: '',
          },
          {
            kind: 'upscale',
            fix: '',
            model_id: UPSCALER,
            state: 'done',
            url: 'asset://b-up.png',
            width: 1536,
            height: 1536,
            seconds: 1.5,
            note: '',
          },
        ],
      },
    };
    return updated;
  }

  it('Preview asks slot b with planId and no replace, opens on strongest place when off, and stays when on', async () => {
    const snapshot = suggestSnapshot();
    const user = await mountWith(snapshot);
    const group = screen.getByRole('group', { name: 'Custom recipe' });
    const previewButton = within(group).getByRole('button', { name: 'Preview' });
    await user.click(previewButton);

    await waitFor(() => expect(sent().some((request) => request.slot === 'b')).toBe(true));
    const reqB = sent().find((request) => request.slot === 'b')!;
    expect(reqB.alternative).toBe('ap-1');
    expect(reqB.replace ?? null).toBeNull();
    // Strongest noise region is (352, 208) size 224 -> centre (464, 320) -> 464-192=272 -> 256 (max x for 640-384), 320-192=128 -> max y is 96 for 480-384.
    expect(reqB.region).toEqual({ x: 256, y: 96, width: 384, height: 384 });
    expect(previewButton.getAttribute('aria-pressed')).toBe('true');

    // Plan row and chips.
    const bar = screen.getByRole('group', { name: 'Preview on photo' });
    expect(bar.querySelector('.patch-bar-compare-label')?.textContent).toBe('Plan');
    const compare = within(bar).getByRole('group', { name: 'Compare plans' });
    const [a, b] = within(compare).getAllByRole('button');
    expect(a.textContent?.replace(/\s+/g, ' ').trim()).toBe('A As set');
    expect(b.textContent?.replace(/\s+/g, ' ').trim()).toBe('B Suggested');
    expect(b.getAttribute('aria-pressed')).toBe('true');
    const chips = within(bar).getByRole('group', { name: 'Step the preview shows' });
    expect(
      within(chips)
        .getAllByRole('button')
        .map((c) => c.textContent?.trim()),
    ).toEqual(['Original', 'Noise', '4×']);
    expect(bar.textContent).toContain('Plan flips between your settings and the suggested ones');
    cleanup();
    api.requestPatchPreview.mockClear();

    // When preview was already on at a different square, Preview keeps the square there.
    const already = suggestSnapshot();
    const user2 = await mountWith(already);
    await openPhotoPreview(user2);
    await waitFor(() => expect(sent().some((r) => r.slot === 'a')).toBe(true));
    const originalRegion = sent().find((r) => r.slot === 'a')!.region;
    api.requestPatchPreview.mockClear();
    await user2.click(
      within(screen.getByRole('group', { name: 'Custom recipe' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await waitFor(() => expect(sent().some((r) => r.slot === 'b')).toBe(true));
    expect(sent().find((r) => r.slot === 'b')!.region).toEqual(originalRegion);
  });

  it('another photo ends the comparison, and Try on this photo replaces it', async () => {
    const snapshot = suggestSnapshot();
    const user = await mountWith(snapshot);
    await user.click(
      within(screen.getByRole('group', { name: 'Custom recipe' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await screen.findByRole('group', { name: 'Compare plans' });

    // Selecting another photo ends the comparison.
    const nextPhoto = structuredClone(snapshot);
    nextPhoto.media = [image('photo', false), image('other', true)];
    nextPhoto.runtime.autopilot = suggestPlan({ plan_id: 'ap-2', media_id: 'other' });
    api.refreshSnapshot.mockResolvedValue(nextPhoto);
    stateChanged();
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull());
    cleanup();

    // Try on this photo replaces a suggestion comparison.
    const snap2 = suggestSnapshot();
    snap2.catalog.models.find((m) => m.model_id === 'hat_s_x4')!.installed = true;
    const user2 = await mountWith(snap2);
    await user2.click(
      within(screen.getByRole('group', { name: 'Custom recipe' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await screen.findByRole('group', { name: 'Compare plans' });
    const library = await openUpscalerLibrary(user2);
    await user2.click(within(library).getByRole('button', { name: /^HAT-S ×4/ }));
    await user2.click(within(library).getByRole('button', { name: 'Try on this photo' }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull());
    await screen.findByRole('group', { name: 'Compare models' });
    const lastB = sent()
      .filter((r) => r.slot === 'b')
      .at(-1)!;
    expect(lastB.replace).toEqual({ slot: 'b', fix: 'upscale', model_id: 'hat_s_x4' });
    expect(lastB.alternative ?? null).toBeNull();
  });

  it('Use B calls useSuggestion with planId, ends comparison, keeps preview open and focuses Show square', async () => {
    const snapshot = suggestSnapshot();
    const user = await mountWith(snapshot);
    await user.click(
      within(screen.getByRole('group', { name: 'Custom recipe' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await waitFor(() => expect(sent().some((r) => r.slot === 'b')).toBe(true));
    const region = sent().find((r) => r.slot === 'b')!.region as import('./lib/types').PatchRegion;
    const ready = readyPatches(snapshot, region);
    api.refreshSnapshot.mockResolvedValue(ready);
    stateChanged();
    const bar = screen.getByRole('group', { name: 'Preview on photo' });
    const useB = within(bar).getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
    await waitFor(() => expect(useB.disabled).toBe(false), { timeout: 2000 });

    api.saveSettings.mockClear();
    await user.click(useB);
    expect(api.useSuggestion).toHaveBeenCalledExactlyOnceWith('ap-1');
    expect(api.saveSettings).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull());
    // Normal single-square preview hides PatchBar and shows the floating square controls instead.
    expect(screen.getByRole('group', { name: 'Preview square controls' })).toBeTruthy();
    expect(
      (document.querySelector('.foot-preview-btn') as HTMLButtonElement).getAttribute(
        'aria-pressed',
      ),
    ).toBe('true');
    expect(api.cancelPatchPreview).toHaveBeenCalledWith('b');
    expect(document.activeElement).toBe(
      screen.getByRole('button', { name: 'Drag handle to move preview square' }),
    );
  });

  it('Use B refused with CHANGED ends comparison, shows Not used in panel and focuses Show square', async () => {
    const snapshot = suggestSnapshot();
    api.useSuggestion.mockRejectedValueOnce(new Error('The photo or the settings changed.'));
    const user = await mountWith(snapshot);
    await user.click(
      within(screen.getByRole('group', { name: 'Custom recipe' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await waitFor(() => expect(sent().some((r) => r.slot === 'b')).toBe(true));
    const region = sent().find((r) => r.slot === 'b')!.region as import('./lib/types').PatchRegion;
    api.refreshSnapshot.mockResolvedValue(readyPatches(snapshot, region));
    stateChanged();
    const bar = screen.getByRole('group', { name: 'Preview on photo' });
    const useB = within(bar).getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
    await waitFor(() => expect(useB.disabled).toBe(false), { timeout: 2000 });

    await user.click(useB);
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull());
    expect(
      await within(screen.getByRole('group', { name: 'Custom recipe' })).findByText(
        'Not applied: the photo or the settings changed.',
      ),
    ).toBeTruthy();
    expect(document.activeElement).toBe(
      screen.getByRole('button', { name: 'Drag handle to move preview square' }),
    );
  });

  it('Use B other failure stays in row with Try again; Keep A writes nothing and focuses Show square', async () => {
    const snapshot = suggestSnapshot();
    api.useSuggestion.mockRejectedValueOnce(new Error('The settings file is locked.'));
    const user = await mountWith(snapshot);
    await user.click(
      within(screen.getByRole('group', { name: 'Custom recipe' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await waitFor(() => expect(sent().some((r) => r.slot === 'b')).toBe(true));
    const region = sent().find((r) => r.slot === 'b')!.region as import('./lib/types').PatchRegion;
    api.refreshSnapshot.mockResolvedValue(readyPatches(snapshot, region));
    stateChanged();
    const bar = screen.getByRole('group', { name: 'Preview on photo' });
    const useB = within(bar).getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
    await waitFor(() => expect(useB.disabled).toBe(false), { timeout: 2000 });

    await user.click(useB);
    const row = bar.querySelector('.patch-bar-compare') as HTMLElement;
    const err = await within(row).findByText('Could not use the suggestion.');
    expect(err.getAttribute('title')).toBe('The settings file is locked.');
    await user.click(within(row).getByRole('button', { name: 'Try again' }));
    expect(api.useSuggestion).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull());

    // Keep A writes nothing and focuses the square's move handle.
    await user.click(
      within(screen.getByRole('group', { name: 'Custom recipe' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await screen.findByRole('group', { name: 'Compare plans' });
    const barAgain = screen.getByRole('group', { name: 'Preview on photo' });
    api.useSuggestion.mockClear();
    api.saveSettings.mockClear();
    await user.click(within(barAgain).getByRole('button', { name: 'Keep A' }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull());
    expect(api.useSuggestion).not.toHaveBeenCalled();
    expect(api.saveSettings).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(
      screen.getByRole('button', { name: 'Drag handle to move preview square' }),
    );
  });
});

describe('Backgr.', () => {
  function cutoutSnapshot(): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features.push('image_background_removal');
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    snapshot.settings.output_format = 'jpg';
    snapshot.settings.output_directory = '/Users/test/Desktop';
    return snapshot;
  }
  const group = () =>
    screen.queryByRole('group', { name: 'Background' }) ??
    screen.queryByRole('radiogroup', { name: 'Background' });
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;

  it('shows Keep checked after the model line and a tip with the sentence', async () => {
    const user = await mountWith(cutoutSnapshot());
    const box = screen.getByRole('checkbox', { name: 'Remove background' }) as HTMLInputElement;
    expect(box.checked).toBe(false);
    const cleanUp = screen.getByRole('region', { name: 'Clean up' });
    expect(cleanUp.contains(box)).toBe(true);
    const fixList = within(cleanUp).getByRole('group', { name: 'Clean up' });
    expect(fixList.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'About Remove background' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Makes everything behind the main subject transparent with BiRefNet and saves a PNG.',
    );
  });

  it('is not there without the feature, on a video or in Edit', async () => {
    const noFeature = cutoutSnapshot();
    noFeature.engine!.features = noFeature.engine!.features.filter(
      (feature) => feature !== 'image_background_removal',
    );
    await mountWith(noFeature);
    expect(screen.queryByRole('checkbox', { name: 'Remove background' })).toBeNull();
    cleanup();

    const clip = cutoutSnapshot();
    clip.media = [video('clip', true)];
    clip.settings.task = 'video';
    await mountWith(clip);
    expect(screen.queryByRole('checkbox', { name: 'Remove background' })).toBeNull();
    cleanup();

    const edit = cutoutSnapshot();
    edit.settings.task = 'edit';
    await mountWith(edit);
    expect(screen.queryByRole('checkbox', { name: 'Remove background' })).toBeNull();
  });

  it('Remove stores the step, names it first on the plan line and says PNG · transparent', async () => {
    const user = await mountWith(cutoutSnapshot());
    await user.click(screen.getByRole('checkbox', { name: 'Remove background' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'remove_background', model_id: 'birefnet_general' }],
        }),
      ),
    );
    await waitFor(() => expect(green2PlanLine()).toBe('Background → Upscale 4×'));
    expect(within(foot()).getByText('PNG · transparent · Desktop')).toBeTruthy();
  });

  it('a missing model shows its size on the cost line, Start and the segment', async () => {
    const snapshot = cutoutSnapshot();
    snapshot.catalog.models.find((model) => model.model_id === 'birefnet_general')!.installed =
      false;
    snapshot.settings.step_stages = [{ step: 'remove_background', model_id: 'birefnet_general' }];
    await mountWith(snapshot);
    const row = screen
      .getByRole('checkbox', { name: 'Remove background' })
      .closest('.fix-row') as HTMLElement;
    expect(within(row).getByText('BiRefNet · 444 MB')).toBeTruthy();
    expect(
      await screen.findByRole('button', { name: 'Download 444 MB, then upscale' }),
    ).toBeTruthy();
    expect(row.getAttribute('title')).toBe(
      'Makes everything behind the main subject transparent (BiRefNet). The first use downloads 444 MB.',
    );
  });

  it('a JPEG choice is saved as PNG, and the sheet greys JPEG and HEIC', async () => {
    const snapshot = cutoutSnapshot();
    snapshot.settings.step_stages = [{ step: 'remove_background', model_id: 'birefnet_general' }];
    const user = await mountWith(snapshot);
    const line = within(foot()).getByText('PNG · transparent · Desktop');
    expect(line.closest('button')?.getAttribute('title')).toBe(
      'PNG · transparent · Desktop · Saved as PNG to keep the transparent background.',
    );
    await user.click(line);
    const format = (await screen.findByLabelText('Format')) as HTMLSelectElement;
    expect(format.value).toBe('png');
    const jpeg = within(format).getByRole('option', { name: 'JPEG · no transparency' });
    expect((jpeg as HTMLOptionElement).disabled).toBe(true);
    expect(screen.queryByLabelText(/quality$/)).toBeNull();
  });

  it('Keep removes the step and brings the JPEG line back', async () => {
    const snapshot = cutoutSnapshot();
    snapshot.settings.step_stages = [{ step: 'remove_background', model_id: 'birefnet_general' }];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'Remove background' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [] }),
      ),
    );
    expect(await within(foot()).findByText('JPEG 98 · Desktop')).toBeTruthy();
  });

  it('runs alone at Same size', async () => {
    const snapshot = cutoutSnapshot();
    snapshot.settings.step_stages = [{ step: 'remove_background', model_id: 'birefnet_general' }];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() => expect(green2PlanLine()).toBe('Background'));
    expect(within(foot()).queryByText('Nothing to run')).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('Keep leaves another stored step alone', async () => {
    const snapshot = cutoutSnapshot();
    const grain = { step: 'grain', params: { strength: 40 } };
    snapshot.settings.step_stages = [
      { step: 'remove_background', model_id: 'birefnet_general' },
      grain,
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('checkbox', { name: 'Remove background' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [grain] }),
      ),
    );
  });

  it('is locked while a job runs', async () => {
    const snapshot = cutoutSnapshot();
    snapshot.runtime.active_job_id = 'job-1';
    await mountWith(snapshot);
    expect(screen.getByRole('checkbox', { name: 'Remove background' }).matches(':disabled')).toBe(
      true,
    );
  });
});

describe('Scan', () => {
  function tapeSnapshot(fieldOrder: MediaItem['field_order'] = 'bff'): AppSnapshot {
    const snapshot = readySnapshot([
      { ...video('clip', true), fps: 25, width: 768, height: 576, field_order: fieldOrder },
    ]);
    snapshot.engine!.features.push('video_deinterlace');
    snapshot.catalog.models.forEach((model) => (model.installed = true));
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
    });
    return snapshot;
  }
  const select = () => screen.queryByRole('combobox', { name: 'Scan' }) as HTMLSelectElement | null;
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;
  const head = () =>
    document.querySelector('[aria-label="Result"] .panel-head-value') as HTMLElement | null;

  it('sits between Content and the Fix head, set to Automatic · interlaced', async () => {
    await mountWith(tapeSnapshot());
    const row = select()!;
    expect(row.value).toBe('auto');
    expect(row.selectedOptions[0].textContent).toBe('Automatic · interlaced');
    const content = screen.getByRole('combobox', { name: 'Content' });
    const motion = screen.getByRole('group', { name: 'Motion & timing' });
    const fix = cleanUpGroup();
    expect(content.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(row.compareDocumentPosition(motion) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(row.compareDocumentPosition(fix) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('is not there for a progressive file, no field order, a missing feature, SeedVR2 or a photo', async () => {
    for (const fieldOrder of ['progressive', ''] as const) {
      await mountWith(tapeSnapshot(fieldOrder));
      expect(select()).toBeNull();
      cleanup();
    }
    const noFeature = tapeSnapshot();
    noFeature.engine!.features = noFeature.engine!.features.filter(
      (feature) => feature !== 'video_deinterlace',
    );
    await mountWith(noFeature);
    expect(select()).toBeNull();
    cleanup();
    const temporal = tapeSnapshot();
    temporal.settings.selected_video_model_id = temporal.catalog.video_models[0].model_id;
    await mountWith(temporal);
    expect(select()).toBeNull();
    cleanup();
    const photo = tapeSnapshot();
    photo.media = [image('photo', true)];
    photo.settings.task = 'upscale';
    await mountWith(photo);
    expect(select()).toBeNull();
  });

  it('shows a file that does not say as Automatic', async () => {
    await mountWith(tapeSnapshot('unknown'));
    expect(select()!.options[0].textContent).toBe('Automatic');
  });

  it('Double rate stores the step and changes the head, the plan line and Frames', async () => {
    const user = await mountWith(tapeSnapshot());
    await user.selectOptions(select()!, 'Double rate · 50 fps');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'deinterlace', params: { mode: 'field', parity: 'auto' } }],
        }),
      ),
    );
    expect(green2Upscale().querySelector('.panel-head-value')!.textContent).toMatch(/ · 50 fps$/);
    await waitFor(() => expect(green2PlanLine()).toMatch(/^Deinterlace to 50 fps/));
    const frames = screen.getByLabelText('Frames') as HTMLSelectElement;
    const labels = Array.from(frames.options).map((option) => option.textContent);
    expect(labels).toContain('2× · 100 fps');
    expect(labels).toContain('4× · 200 fps');
  });

  it('a hand-set order at the file rate leaves the rate alone', async () => {
    const user = await mountWith(tapeSnapshot());
    await user.selectOptions(select()!, 'Bottom field first · 25 fps');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'deinterlace', params: { mode: 'frame', parity: 'bff' } }],
        }),
      ),
    );
    expect(green2Upscale().querySelector('.panel-head-value')!.textContent).not.toMatch(/fps/);
    await waitFor(() => expect(green2PlanLine()).toMatch(/^Deinterlace/));
    expect(green2PlanLine()).not.toMatch(/^Deinterlace to/);
  });

  it('Automatic takes the step out again', async () => {
    const snapshot = tapeSnapshot();
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'field', parity: 'auto' } },
    ];
    const user = await mountWith(snapshot);
    await user.selectOptions(select()!, 'Automatic · interlaced');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [] }),
      ),
    );
  });

  it('a stored Double rate on a progressive file reads Double rate, explains itself and adds no rate', async () => {
    const snapshot = tapeSnapshot('progressive');
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'field', parity: 'auto' } },
    ];
    await mountWith(snapshot);
    expect(select()!.selectedOptions[0].textContent).toBe('Double rate');
    expect(select()!.title).toBe(
      'This file says it is not interlaced, so it is left as it is. To deinterlace it anyway, set the field order by hand.',
    );
    expect(green2Upscale().querySelector('.panel-head-value')!.textContent).not.toMatch(/fps/);
  });

  it('is disabled but for Automatic when the engine cannot deinterlace and a choice is stored', async () => {
    const snapshot = tapeSnapshot();
    snapshot.engine!.features = snapshot.engine!.features.filter(
      (feature) => feature !== 'video_deinterlace',
    );
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'field', parity: 'auto' } },
    ];
    await mountWith(snapshot);
    expect(select()!.title).toBe('This engine cannot deinterlace. Update LocalSR.');
    const disabled = Array.from(select()!.options).map((option) => option.disabled);
    expect(disabled).toEqual([false, true, true, true, true, true]);
  });

  it('the Plan sheet names the step with the chosen option', async () => {
    const snapshot = tapeSnapshot();
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'field', parity: 'auto' } },
    ];
    const user = await mountWith(snapshot);
    const sheet = await openAdvancedSettings(user);
    const row = within(sheet).getAllByRole('listitem')[0];
    expect(within(row).getByText(/^Deinterlace/)).toBeTruthy();
    expect(within(row).getByText('Double rate · 50 fps')).toBeTruthy();
  });

  function ntscSnapshot(): AppSnapshot {
    const snapshot = tapeSnapshot('tff');
    snapshot.media = [{ ...snapshot.media[0], fps: 29.97, width: 720, height: 480 }];
    snapshot.engine!.features.push('video_inverse_telecine');
    return snapshot;
  }

  it('Film is listed at 29.97 fps, stores mode film, and the head and plan line follow', async () => {
    const user = await mountWith(ntscSnapshot());
    const labels = Array.from(select()!.options).map((option) => option.textContent);
    expect(labels).toEqual([
      'Automatic · interlaced',
      'Double rate · 59.94 fps',
      'Film · 23.976 fps',
      'Find out when it starts',
      'Top field first · 29.97 fps',
      'Top field first · 59.94 fps',
      'Bottom field first · 29.97 fps',
      'Bottom field first · 59.94 fps',
    ]);
    await user.selectOptions(select()!, 'Film · 23.976 fps');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'deinterlace', params: { mode: 'film', parity: 'auto' } }],
        }),
      ),
    );
    expect(green2Upscale().querySelector('.panel-head-value')!.textContent).toMatch(
      / · 23\.976 fps$/,
    );
    await waitFor(() => expect(green2PlanLine()).toMatch(/^Inverse telecine/));
    // Frames counts from the rate Film gives back.
    const frames = screen.getByLabelText('Frames') as HTMLSelectElement;
    expect(Array.from(frames.options).map((option) => option.textContent)).toContain(
      '2× · 47.952 fps',
    );
  });

  it('Find out when it starts stores mode detect and leaves the rate alone', async () => {
    const user = await mountWith(ntscSnapshot());
    await user.selectOptions(select()!, 'Find out when it starts');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'deinterlace', params: { mode: 'detect', parity: 'auto' } }],
        }),
      ),
    );
    expect(green2Upscale().querySelector('.panel-head-value')!.textContent).not.toMatch(/fps/);
    await waitFor(() => expect(green2PlanLine()).toMatch(/^Deinterlace/));
  });

  it('Film is not listed at 25 fps or without the feature', async () => {
    await mountWith(tapeSnapshot());
    expect(Array.from(select()!.options).map((option) => option.textContent)).toEqual([
      'Automatic · interlaced',
      'Double rate · 50 fps',
      'Top field first · 25 fps',
      'Top field first · 50 fps',
      'Bottom field first · 25 fps',
      'Bottom field first · 50 fps',
    ]);
    cleanup();
    const noFeature = ntscSnapshot();
    noFeature.engine!.features = noFeature.engine!.features.filter(
      (feature) => feature !== 'video_inverse_telecine',
    );
    await mountWith(noFeature);
    expect(Array.from(select()!.options).some((o) => o.textContent?.startsWith('Film'))).toBe(
      false,
    );
  });

  it('a stored film choice stays listed without the feature', async () => {
    const snapshot = ntscSnapshot();
    snapshot.engine!.features = snapshot.engine!.features.filter(
      (feature) => feature !== 'video_inverse_telecine',
    );
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'film', parity: 'auto' } },
    ];
    await mountWith(snapshot);
    expect(select()!.value).toBe('film:auto');
    expect(select()!.selectedOptions[0].textContent).toBe('Film · 23.976 fps');
  });

  it('the Scan tip describes Film only where it is offered', async () => {
    const user = await mountWith(ntscSnapshot());
    await user.click(screen.getByRole('button', { name: 'About Scan' }));
    const tip = screen.getByRole('tooltip').textContent ?? '';
    expect(tip).toContain('Film restores 23.976 fps cinema frames.');
    cleanup();
    await mountWith(tapeSnapshot());
    await user.click(screen.getByRole('button', { name: 'About Scan' }));
    expect(screen.getByRole('tooltip').textContent).not.toContain('Film restores');
  });

  it('runs alone at Same size', async () => {
    const snapshot = tapeSnapshot();
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'field', parity: 'auto' } },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() => expect(green2PlanLine()).toMatch(/^Deinterlace to 50 fps/));
    expect(within(foot()).queryByText('Nothing to run')).toBeNull();
  });
});

describe('Strength', () => {
  function strengthSnapshot(listed = true): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    if (listed) snapshot.engine!.features.push('fix_strength', 'stage_params_and_masks');
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    return snapshot;
  }
  const fixGroup = () => screen.getByRole('group', { name: 'Fix' });
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;
  const noiseEntry = { fix: 'noise', model_id: 'denoise_realplksr_1x' } as const;

  async function tickNoise(user: ReturnType<typeof userEvent.setup>) {
    await user.click(within(fixGroup()).getByRole('checkbox', { name: 'Noise' }));
    return within(fixGroup()).findByRole('button', { name: 'RealPLKSR Denoise' });
  }

  it('shows the model name at Full, with the segments before the model in its popover', async () => {
    const user = await mountWith(strengthSnapshot());
    await user.click(within(cleanUpGroup()).getByRole('checkbox', { name: 'Noise' }));
    const value = await within(cleanUpGroup()).findByRole('button', { name: /^Full · RealPLKSR/ });
    expect(value.textContent?.trim()).toBe('Full · RealPLKSR');
    expect(value.getAttribute('title')).toBe('RealPLKSR Denoise');
    const tray = await openFixOptions(user, 'Noise');
    const group = within(tray).getByRole('radiogroup', { name: 'Strength' });
    expect(within(group).getByRole('radio', { name: 'Full' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    const model = within(tray).getByRole('combobox', { name: 'Model for Noise' });
    expect(group.compareDocumentPosition(model) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('keeps the model name where the engine does not list the feature', async () => {
    const user = await mountWith(strengthSnapshot(false));
    await user.click(
      within(screen.getByRole('group', { name: 'Clean up' })).getByRole('checkbox', {
        name: 'Noise',
      }),
    );
    const value = await within(screen.getByRole('group', { name: 'Clean up' })).findByRole(
      'button',
      { name: 'RealPLKSR Denoise' },
    );
    expect(value.textContent?.trim()).toBe('RealPLKSR Denoise');
    const tray = await openFixOptions(user, 'Noise');
    expect(within(tray).queryByRole('radiogroup', { name: 'Strength' })).toBeNull();
  });

  it('Light stores the strength, names it on the plan line and leaves the popover open', async () => {
    const user = await mountWith(strengthSnapshot());
    await user.click(within(cleanUpGroup()).getByRole('checkbox', { name: 'Noise' }));
    await openFixOptions(user, 'Noise');
    await user.click(await screen.findByRole('radio', { name: 'Light' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [{ ...noiseEntry, params: { strength: 0.4 } }],
        }),
      ),
    );
    expect(screen.getByRole('radio', { name: 'Light' }).getAttribute('aria-checked')).toBe('true');
    const lightBtn = within(cleanUpGroup()).getByRole('button', { name: /^Light · RealPLKSR/ });
    expect(lightBtn.textContent?.trim()).toBe('Light · RealPLKSR');
    expect(lightBtn.getAttribute('title')).toBe('RealPLKSR Denoise · Light');
    expect(
      (
        await within(foot()).findByRole('button', {
          name: /^Advanced settings: Plan: Noise \(light\), Upscale 4×/,
        })
      ).getAttribute('title'),
    ).toBe('Noise (light) → Upscale 4×');

    await user.click(screen.getByRole('radio', { name: 'Full' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ fix_stages: [noiseEntry] }),
      ),
    );
  });

  it('keeps the strength through Quick and Best, and forgets it when unticked', async () => {
    const snapshot = strengthSnapshot();
    snapshot.settings.fix_stages = [{ ...noiseEntry, params: { strength: 0.4 } }];
    snapshot.settings.fixes = ['noise'];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: /^Best$/i }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [expect.objectContaining({ fix: 'noise', params: { strength: 0.4 } })],
        }),
      ),
    );
    await user.click(screen.getByRole('button', { name: /^Quick$/i }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          fix_stages: [expect.objectContaining({ fix: 'noise', params: { strength: 0.4 } })],
        }),
      ),
    );
    await user.click(within(cleanUpGroup()).getByRole('checkbox', { name: 'Noise' }));
    await user.click(within(cleanUpGroup()).getByRole('checkbox', { name: 'Noise' }));
    const resetValue = await within(cleanUpGroup()).findByRole('button', {
      name: /^Full · RealPLKSR/,
    });
    expect(resetValue.getAttribute('title')).toBe('RealPLKSR Denoise');
  });

  it('Colour keeps its model name and has no strength', async () => {
    const user = await mountWith(strengthSnapshot());
    await user.click(
      within(screen.getByRole('group', { name: 'Clean up' })).getByRole('checkbox', {
        name: 'Colour',
      }),
    );
    const value = await within(screen.getByRole('group', { name: 'Clean up' })).findByRole(
      'button',
      { name: 'DDColor' },
    );
    expect(value.textContent?.trim()).toBe('DDColor');
    const tray = await openFixOptions(user, 'Colour');
    expect(within(tray).queryByRole('radiogroup', { name: 'Strength' })).toBeNull();
  });

  it('names the strength on the Same size plan line', async () => {
    const snapshot = strengthSnapshot();
    snapshot.settings.output_scale = 1;
    snapshot.settings.fix_stages = [{ ...noiseEntry, params: { strength: 0.7 } }];
    snapshot.settings.fixes = ['noise'];
    await mountWith(snapshot);
    await waitFor(() => expect(green2PlanLine()).toBe('Noise (medium)'));
  });

  it('saves a recipe with the strength, and Update appears when it changes', async () => {
    const snapshot = strengthSnapshot();
    snapshot.settings.fix_stages = [{ ...noiseEntry, params: { strength: 0.4 } }];
    snapshot.settings.fixes = ['noise'];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Grain');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    const saved = api.saveRecipe.mock.calls[0][0] as Recipe;
    expect(saved.stages?.[0]).toEqual(
      expect.objectContaining({ fix: 'noise', params: { strength: 0.4 } }),
    );
    expect(saved.stages?.at(-1)?.params).toBeUndefined();
  }, 20_000);

  it('a recipe saved at Light stops matching at Medium and offers Update', async () => {
    const snapshot = strengthSnapshot();
    snapshot.recipes = [
      {
        id: 'grain',
        name: 'Grain',
        task: 'upscale',
        quality: 'quick',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 8,
        precision: 'fp32',
        safe_memory: false,
        fixes: ['noise'],
        stages: [
          {
            kind: 'restore',
            model_id: 'denoise_realplksr_1x',
            fix: 'noise',
            params: { strength: 0.4 },
          },
          { kind: 'upscale', model_id: 'localsr_quick_x4_v1' },
        ],
      },
    ];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: /^Grain/ }));
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Recipes' })).toBeNull());
    await openFixOptions(user, 'Noise');
    await user.click(await screen.findByRole('radio', { name: 'Medium' }));
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(await screen.findByRole('button', { name: 'Update “Grain”' })).toBeTruthy();
  }, 20_000);

  it('says which stops an engine without the feature still allows', async () => {
    const snapshot = strengthSnapshot(false);
    snapshot.settings.fix_stages = [{ ...noiseEntry, params: { strength: 0.4 } }];
    snapshot.settings.fixes = ['noise'];
    const user = await mountWith(snapshot);
    await openFixOptions(user, 'Noise');
    const group = await screen.findByRole('radiogroup', { name: 'Strength' });
    expect(group.getAttribute('title')).toBe(
      "This engine cannot change a fix's strength. Update LocalSR.",
    );
    expect(within(group).getByRole('radio', { name: 'Light' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    expect(
      (within(group).getByRole('radio', { name: 'Medium' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect((within(group).getByRole('radio', { name: 'Full' }) as HTMLButtonElement).disabled).toBe(
      false,
    );
  });

  it('keeps the value readable and the popover shut while a job runs', async () => {
    const snapshot = strengthSnapshot();
    snapshot.settings.fix_stages = [{ ...noiseEntry, params: { strength: 0.4 } }];
    snapshot.settings.fixes = ['noise'];
    snapshot.runtime.active_job_id = 'job-1';
    snapshot.jobs = [
      {
        id: 'job-1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'running',
        progress: 5,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    const user = await mountWith(snapshot);
    const value = await within(cleanUpGroup()).findByRole('button', { name: /^Light · RealPLKSR/ });
    expect(value.textContent?.trim()).toBe('Light · RealPLKSR');
    expect(value.getAttribute('title')).toBe('RealPLKSR Denoise · Light');
    await user.click(value);
    expect(screen.queryByRole('radiogroup', { name: 'Strength' })).toBeNull();
  });
});

describe('Stabilise', () => {
  function shakySnapshot(listed = true): AppSnapshot {
    const snapshot = readySnapshot([
      { ...video('clip', true), fps: 25, width: 1920, height: 1080 },
    ]);
    if (listed) snapshot.engine!.features.push('video_stabilise', 'stage_params_and_masks');
    snapshot.catalog.models.forEach((model) => (model.installed = true));
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
    });
    return snapshot;
  }
  const fixGroup = () => screen.getByRole('group', { name: 'Fix' });
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;
  const box = () =>
    screen.queryByRole('checkbox', { name: 'Stabilise' }) as HTMLInputElement | null;
  const head = () =>
    document.querySelector('[aria-label="Result"] .panel-head-value')?.textContent ?? '';
  const guide = () => document.querySelector('.crop-guide');
  const stage = (smoothing: string) => ({ step: 'stabilise', params: { smoothing } });

  it('is the first checkbox of the group Fix, unticked, with Labs', async () => {
    await mountWith(shakySnapshot());
    const boxes = within(screen.getByRole('group', { name: 'Motion & timing' })).getAllByRole(
      'checkbox',
    );
    expect(boxes[0]).toBe(box());
    expect(box()!.checked).toBe(false);
    const row = box()!.closest('.fix-row') as HTMLElement;
    expect(within(row).getByText('Labs')).toBeTruthy();
    expect(row.getAttribute('title')).toBe(
      'Steadies shaky handheld video. The picture is enlarged a little so its moving edges stay out of view.',
    );
  });

  it('is not there for a photo, without the feature, or with SeedVR2', async () => {
    const photo = shakySnapshot();
    photo.media = [image('photo', true)];
    photo.settings.task = 'upscale';
    await mountWith(photo);
    expect(box()).toBeNull();
    cleanup();
    await mountWith(shakySnapshot(false));
    expect(box()).toBeNull();
    cleanup();
    const temporal = shakySnapshot();
    temporal.settings.selected_video_model_id = temporal.catalog.video_models[0].model_id;
    await mountWith(temporal);
    expect(box()).toBeNull();
  });

  it('ticking stores Medium, names the plan line and leaves the Result head alone', async () => {
    const user = await mountWith(shakySnapshot());
    const resultHead = screen
      .getByRole('region', { name: 'Upscale' })
      .querySelector('.panel-head-value');
    expect(resultHead).toBeTruthy();
    const before = resultHead!.textContent;
    await user.click(box()!);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [stage('medium')] }),
      ),
    );
    const value = await within(screen.getByRole('group', { name: 'Motion & timing' })).findByRole(
      'button',
      { name: /^Medium/ },
    );
    expect(value.textContent?.trim()).toBe('Medium');
    expect(
      await within(foot()).findByRole('button', { name: /^Advanced settings: Plan: Stabilise/ }),
    ).toBeTruthy();
    expect(resultHead!.textContent).toBe(before);
  });

  it('pressing Strong stores it and leaves the popover open; unticking removes the step', async () => {
    const user = await mountWith(shakySnapshot());
    await user.click(box()!);
    await openFixOptions(user, 'Stabilise');
    const group = await screen.findByRole('radiogroup', { name: 'Smoothing' });
    expect(
      within(group)
        .getAllByRole('radio')
        .map((radio) => radio.textContent),
    ).toEqual(['Light', 'Medium', 'Strong']);
    await user.click(within(group).getByRole('radio', { name: 'Strong' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [stage('strong')] }),
      ),
    );
    expect(screen.getByRole('radiogroup', { name: 'Smoothing' })).toBeTruthy();
    expect(
      within(screen.getByRole('group', { name: 'Motion & timing' }))
        .getByRole('button', { name: /^Strong/ })
        .textContent?.trim(),
    ).toBe('Strong');
    await user.click(box()!);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [] }),
      ),
    );
  });

  it('keeps a stored deinterlace step, and the plan line reads Deinterlace → Stabilise', async () => {
    const snapshot = shakySnapshot();
    snapshot.engine!.features.push('video_deinterlace');
    snapshot.settings.step_stages = [
      { step: 'deinterlace', params: { mode: 'frame', parity: 'tff' } },
    ];
    const user = await mountWith(snapshot);
    await user.click(box()!);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [
            { step: 'deinterlace', params: { mode: 'frame', parity: 'tff' } },
            stage('medium'),
          ],
        }),
      ),
    );
    await waitFor(() => expect(green2PlanLine()).toMatch(/^Deinterlace → Stabilise/));
    await user.click(box()!);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'deinterlace', params: { mode: 'frame', parity: 'tff' } }],
        }),
      ),
    );
  });

  it('HDR kept: disabled and unticked with its title; choosing it drops the stored step', async () => {
    const kept = shakySnapshot();
    kept.settings.selected_model_id = 'hat_s_x4';
    kept.settings.video_hdr_mode = 'preserve';
    kept.settings.step_stages = [stage('medium')];
    await mountWith(kept);
    expect(box()!.checked).toBe(false);
    expect(box()!.disabled).toBe(true);
    expect(box()!.closest('.fix-row')!.getAttribute('title')).toBe(
      'Not available while HDR is preserved.',
    );
    cleanup();

    const snapshot = shakySnapshot();
    snapshot.media = [{ ...video('hdr', true), hdr_format: 'HLG' }];
    snapshot.settings.selected_model_id = 'hat_s_x4';
    snapshot.settings.video_hdr_mode = 'tone_map';
    snapshot.settings.step_stages = [stage('medium')];
    const user = await mountWith(snapshot);
    const output = await openOutputSheet(user);
    await user.selectOptions(within(output).getByLabelText('Colour output'), 'preserve');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ video_hdr_mode: 'preserve', step_stages: [] }),
      ),
    );
  });

  it('at Same size with nothing else ticked, Start is on and nothing says Nothing to run', async () => {
    const snapshot = shakySnapshot();
    snapshot.settings.output_scale = 1;
    const user = await mountWith(snapshot);
    await user.click(box()!);
    await waitFor(() => expect(green2PlanLine()).toMatch(/^Stabilise/));
    expect(screen.queryByText(/Nothing to run/)).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Start selected video' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  async function bandFollowsThePopover(): Promise<void> {
    const snapshot = shakySnapshot();
    snapshot.settings.step_stages = [stage('medium')];
    const user = await mountWith(snapshot);
    const motion = screen.getByRole('group', { name: 'Motion & timing' });
    await within(motion).findByRole('button', { name: /^Medium/ });
    await waitFor(() =>
      expect(document.querySelector('.canvas-well video, .source-image')).toBeTruthy(),
    );
    expect(guide()).toBeNull();
    await user.click(within(motion).getByRole('button', { name: /^Medium/ }));
    await waitFor(() => expect(guide()?.getAttribute('data-crop')).toBe('0.05'));
    await user.click(await screen.findByRole('radio', { name: 'Strong' }));
    await waitFor(() => expect(guide()?.getAttribute('data-crop')).toBe('0.08'));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(guide()).toBeNull());
  }

  it('dims the crop over a clip that plays alone while the popover is open', async () => {
    api.prepareVideoComparison.mockResolvedValue({
      original_url: 'asset://localhost/original.mp4',
      enhanced_url: '',
    });
    try {
      await bandFollowsThePopover();
    } finally {
      api.prepareVideoComparison.mockResolvedValue({
        original_url: 'asset://localhost/original.mp4',
        enhanced_url: 'asset://localhost/enhanced.mp4',
      });
    }
  });

  it('dims the crop over the still picture while the popover is open', async () => {
    api.prepareVideoComparison.mockRejectedValue(new Error('no player'));
    try {
      await bandFollowsThePopover();
    } finally {
      api.prepareVideoComparison.mockResolvedValue({
        original_url: 'asset://localhost/original.mp4',
        enhanced_url: 'asset://localhost/enhanced.mp4',
      });
    }
  });

  it('draws no band over a finished comparison', async () => {
    const snapshot = shakySnapshot();
    snapshot.settings.step_stages = [stage('medium')];
    const user = await mountWith(snapshot);
    await user.click(
      await within(screen.getByRole('group', { name: 'Motion & timing' })).findByRole('button', {
        name: /^Medium/,
      }),
    );
    await screen.findByRole('radiogroup', { name: 'Smoothing' });
    expect(guide()).toBeNull();
  });

  it('names the step in the Plan sheet with its crop', async () => {
    const snapshot = shakySnapshot();
    snapshot.settings.step_stages = [stage('medium')];
    const user = await mountWith(snapshot);
    await user.click(document.querySelector('.foot-plan') as HTMLButtonElement);
    const sheet = screen.getByRole('group', { name: 'Advanced settings' });
    expect(within(sheet).getByText('Medium · cuts 5 % off each edge')).toBeTruthy();
    expect(within(sheet).queryByRole('button', { name: /Stabilise/ })).toBeNull();
  });

  it('a stored step stays on an engine without the feature, and cannot be opened', async () => {
    const snapshot = shakySnapshot(false);
    snapshot.settings.step_stages = [stage('medium')];
    await mountWith(snapshot);
    expect(box()!.checked).toBe(true);
    expect(box()!.closest('.fix-row')!.getAttribute('title')).toBe(
      'This engine cannot stabilise. Update LocalSR.',
    );
    expect(
      (
        within(screen.getByRole('group', { name: 'Motion & timing' })).getByRole('button', {
          name: /^Medium/,
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
  });
});

describe('Low light', () => {
  const stored = (strength = 0.5) => ({
    step: 'lowlight',
    model_id: 'cidnet_lowlight',
    params: { lowlight_strength: strength },
  });
  /** A photo at 4× on an engine that lists Low light; HVI-CIDNet is on disk or not. */
  function dimSnapshot(installed = false): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features.push('image_lowlight', 'stage_params_and_masks');
    snapshot.catalog.models.find((model) => model.model_id === 'cidnet_lowlight')!.installed =
      installed;
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
      output_format: 'jpg',
      output_directory: '/Users/test/Desktop',
    });
    return snapshot;
  }
  const fixGroup = () => screen.getByRole('group', { name: 'Fix' });
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;
  const box = () =>
    screen.queryByRole('checkbox', { name: 'Low light' }) as HTMLInputElement | null;
  const rowOf = () => box()!.closest('.fix-row') as HTMLElement;
  const value = () => within(rowOf()).queryByRole('button', { name: /^Low light options/ });
  const slider = () => screen.getByRole('slider', { name: 'Strength' }) as HTMLInputElement;
  const lastSteps = () =>
    (api.saveSettings.mock.lastCall?.[0] as UiSettings | undefined)?.step_stages;
  const TITLE =
    'Brightens photos taken in too little light. A photo that is already bright changes little.';

  it('is the second checkbox of the group Fix after Dust & scratches, unticked, with Labs and the tip', async () => {
    const snapshot = dimSnapshot();
    snapshot.engine!.features.push('image_repair');
    const user = await mountWith(snapshot);
    const boxes = within(cleanUpGroup()).getAllByRole('checkbox');
    expect(boxes[0]).toBe(screen.getByRole('checkbox', { name: 'Dust & scratches' }));
    expect(boxes[1]).toBe(box());
    expect(box()!.checked).toBe(false);
    expect(within(rowOf()).getByText('Labs')).toBeTruthy();
    expect(rowOf().getAttribute('title')).toBe(TITLE);
    await user.click(screen.getByRole('button', { name: 'About Low light' }));
    expect(screen.getByRole('tooltip').textContent).toContain(
      'Lifts dark shadows in photos taken in too little light before other fixes run, where 50% keeps a night photo looking like night. Bright photos barely change.',
    );
    await user.click(screen.getByRole('button', { name: 'About Dust & scratches' }));
    expect(screen.getByRole('tooltip').textContent).toContain(
      'Fills small dust specks, scratches, and spots that you paint over from the pixels right beside them.',
    );
  });

  it('is not there for a video, without the feature or the catalog model, or in Edit', async () => {
    const clip = dimSnapshot();
    clip.media = [video('clip', true)];
    clip.settings.task = 'video';
    await mountWith(clip);
    expect(box()).toBeNull();
    cleanup();

    const noFeature = dimSnapshot();
    noFeature.engine!.features = noFeature.engine!.features.filter(
      (feature) => feature !== 'image_lowlight',
    );
    await mountWith(noFeature);
    expect(box()).toBeNull();
    cleanup();

    const noModel = dimSnapshot();
    // The demo's catalog object is shared: replace it, do not edit it.
    noModel.catalog = {
      ...noModel.catalog,
      models: noModel.catalog.models.filter((model) => model.model_id !== 'cidnet_lowlight'),
    };
    await mountWith(noModel);
    expect(box()).toBeNull();
    cleanup();

    const edit = dimSnapshot();
    edit.settings.task = 'edit';
    await mountWith(edit);
    expect(box()).toBeNull();
  });

  it('ticking stores 50 %, shows 50% · 8 MB and names the plan line', async () => {
    const user = await mountWith(dimSnapshot());
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([stored(0.5)]));
    expect(value()!.textContent?.trim()).toBe('50% · 8 MB');
    expect(value()!.getAttribute('title')).toBe('50% · HVI-CIDNet · 8 MB');
    await waitFor(() => expect(green2PlanLine()).toBe('Low light → Upscale 4×'));
  });

  it('a missing model asks for 8 MB on the cost line, Start and the row title', async () => {
    const snapshot = dimSnapshot();
    snapshot.settings.step_stages = [stored()];
    await mountWith(snapshot);
    expect(value()!.textContent?.trim()).toBe('50% · 8 MB');
    expect(await screen.findByRole('button', { name: 'Download 8 MB, then upscale' })).toBeTruthy();
    expect(rowOf().getAttribute('title')).toBe(`${TITLE.slice(0, -1)} · 8 MB download`);
  });

  it('an installed model: value 50% and a popover with the slider, the model and the notes', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    expect(value()!.textContent?.trim()).toBe('50%');
    expect(within(foot()).queryByText(/to download/)).toBeNull();
    const popover = await openGreen2FixTray(user, 'Low light');
    const lift = within(popover).getByRole('slider', { name: 'Lift' }) as HTMLInputElement;
    expect(lift.value).toBe('50');
    expect([lift.min, lift.max, lift.step]).toEqual(['10', '100', '5']);
    expect(within(popover).getByText('HVI-CIDNet')).toBeTruthy();
    expect(within(rowOf()).getByText('Labs')).toBeTruthy();
    expect(popover.textContent?.replace(/\s+/g, ' ')).toContain(
      'At 100 % a night scene looks lit by day. Tick Noise if dark grain shows.',
    );
  });

  it('the slider writes on change, keeps the popover open and names the plan line', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    await user.click(value()!);
    await fireEvent.input(screen.getByRole('slider', { name: 'Lift' }) as HTMLInputElement, {
      target: { value: '80' },
    });
    await fireEvent.change(screen.getByRole('slider', { name: 'Lift' }) as HTMLInputElement, {
      target: { value: '80' },
    });
    await waitFor(() => expect(lastSteps()).toEqual([stored(0.8)]));
    expect(value()!.textContent?.trim()).toBe('80%');
    expect(screen.getByRole('group', { name: 'Low light options' })).toBeTruthy();
    expect(
      (
        await within(foot()).findByRole('button', {
          name: /^Advanced settings: Plan: Low light \(80%\)/,
        })
      ).getAttribute('title'),
    ).toBe('Low light (80%) → Upscale 4×');
  });

  it('an input without a change shows the draft and saves nothing', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    await user.click(value()!);
    api.saveSettings.mockClear();
    await fireEvent.input(screen.getByRole('slider', { name: 'Lift' }) as HTMLInputElement, {
      target: { value: '70' },
    });
    expect(value()!.textContent?.trim()).toBe('70%');
    expect(screen.getByRole('group', { name: 'Low light options' }).textContent).toContain('70%');
    expect(api.saveSettings).not.toHaveBeenCalled();
    // Closing the popover lets the draft go.
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group', { name: 'Low light options' })).toBeNull();
    expect(document.activeElement).toBe(value());
    expect(value()!.textContent?.trim()).toBe('50%');
  });

  it('unticking forgets the strength, ticking again starts at 50 %', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored(0.8)];
    const user = await mountWith(snapshot);
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([]));
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([stored(0.5)]));
  });

  it('leaves a stored repair and background alone and plans Dust & scratches → Low light → Background', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.engine!.features.push('image_repair', 'image_background_removal');
    snapshot.media = [{ ...image('photo', true), repair_marks: 2, repair_rev: 1 }];
    const repair = { step: 'repair' };
    const background = { step: 'remove_background', model_id: 'birefnet_general' };
    snapshot.settings.step_stages = [repair, background];
    const user = await mountWith(snapshot);
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([repair, background, stored()]));
    await waitFor(() =>
      expect(green2PlanLine()).toBe('Dust & scratches → Low light → Background → Upscale 4×'),
    );
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([repair, background]));
  });

  it('runs alone at Same size without Nothing to run', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() => expect(green2PlanLine()).toBe('Low light'));
    expect(within(foot()).queryByText('Nothing to run')).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  describe('where it cannot run', () => {
    // The run's device is the Apple GPU (`readySnapshot`).
    const REASON = 'Not available on this Mac: Low light needs 16 GB of memory.';
    const CPU_REASON = 'Not available on this device: Low light needs about 10 GB of memory.';
    const small = (snapshot: AppSnapshot): AppSnapshot => {
      snapshot.capabilities.devices[0].total_memory = 4 * 1024 ** 3;
      return snapshot;
    };
    /** The run on ``device``, with a CPU of ``ram`` GiB next to it. */
    const on = (snapshot: AppSnapshot, device: Partial<DeviceInfo>, ram = 16): AppSnapshot => {
      const cpu = snapshot.capabilities.devices.find((entry) => entry.type === 'cpu')!;
      cpu.total_memory = ram * 1024 ** 3;
      snapshot.capabilities.devices =
        device.id === 'cpu' ? [cpu] : [{ ...cpu, ...device } as DeviceInfo, cpu];
      snapshot.settings.device_id = device.id!;
      return snapshot;
    };
    const gib = (value: number) => value * 1024 ** 3;

    it('a Mac with too little memory has the row disabled with its reason and the tip says so', async () => {
      const user = await mountWith(small(dimSnapshot(true)));
      expect(box()!.disabled).toBe(true);
      expect(rowOf().classList.contains('disabled')).toBe(true);
      expect(rowOf().getAttribute('title')).toBe(REASON);
      await user.click(screen.getByRole('button', { name: 'About Low light' }));
      expect(screen.getByRole('tooltip').textContent).toContain(
        ' Not available on this Mac, because it needs 16 GB of memory.',
      );
    });

    it('the CPU of a PC with 8 GB says memory', async () => {
      const user = await mountWith(on(dimSnapshot(true), { id: 'cpu' }, 8));
      expect(box()!.disabled).toBe(true);
      expect(rowOf().getAttribute('title')).toBe(CPU_REASON);
      await user.click(screen.getByRole('button', { name: 'About Low light' }));
      expect(screen.getByRole('tooltip').textContent).toContain(
        ' Not available on this device, because it needs about 10 GB of memory.',
      );
    });

    it('a 4 GB graphics card says graphics memory', async () => {
      const card = on(dimSnapshot(true), {
        id: 'cuda:0',
        type: 'cuda',
        name: 'GeForce GTX 1650',
        total_memory: gib(4),
      });
      const user = await mountWith(card);
      expect(box()!.disabled).toBe(true);
      expect(rowOf().getAttribute('title')).toBe(
        'Not available on this device: Low light needs about 7.8 GB of graphics memory.',
      );
      await user.click(screen.getByRole('button', { name: 'About Low light' }));
      expect(screen.getByRole('tooltip').textContent).toContain(
        ' Not available on this device, because it needs about 7.8 GB of graphics memory.',
      );
    });

    it('a 6 GB DirectML card runs it on the CPU: 16 GB of RAM can, 8 GB cannot', async () => {
      const directml = { id: 'directml:1', type: 'directml', name: 'Radeon', total_memory: gib(6) };
      await mountWith(on(dimSnapshot(true), directml, 16));
      expect(box()!.disabled).toBe(false);
      expect(rowOf().getAttribute('title')).toBe(TITLE);
      cleanup();
      await mountWith(on(dimSnapshot(true), directml, 8));
      expect(box()!.disabled).toBe(true);
      expect(rowOf().getAttribute('title')).toBe(CPU_REASON);
    });

    it('the Plan sheet marks it only as too heavy, never as heavy', async () => {
      const card = (memory: number) => {
        const snapshot = on(dimSnapshot(true), {
          id: 'cuda:0',
          type: 'cuda',
          name: 'GeForce',
          total_memory: gib(memory),
        });
        snapshot.settings.step_stages = [stored()];
        return snapshot;
      };
      const row = (sheet: HTMLElement) =>
        within(sheet)
          .getAllByRole('listitem')
          .find((item) => item.textContent?.includes('HVI-CIDNet'))!;
      // 7.8 GB of 10 GiB is more than two thirds: another model would be heavy here.
      let user = await mountWith(card(10));
      let sheet = await openAdvancedSettings(user);
      expect(row(sheet).textContent).toContain('50% · Labs');
      expect(row(sheet).textContent).not.toContain('Heavy here');
      cleanup();
      user = await mountWith(card(4));
      sheet = await openAdvancedSettings(user);
      expect(row(sheet).textContent).toContain('50% · Labs · Too heavy for this device');
    });

    it('a stored step on a 4 GiB device stays ticked and enabled; the value does not open', async () => {
      const snapshot = small(dimSnapshot(true));
      snapshot.settings.step_stages = [stored()];
      await mountWith(snapshot);
      expect(box()!.checked).toBe(true);
      expect(box()!.disabled).toBe(false);
      expect(value()!.hasAttribute('disabled')).toBe(true);
      expect(value()!.textContent?.trim()).toBe('50%');
      expect(rowOf().getAttribute('title')).toBe(REASON);
    });

    it('a stored step without the feature is ticked and its title says to update', async () => {
      const snapshot = dimSnapshot(true);
      snapshot.engine!.features = snapshot.engine!.features.filter(
        (feature) => feature !== 'image_lowlight',
      );
      snapshot.settings.step_stages = [stored(0.8)];
      await mountWith(snapshot);
      expect(box()!.checked).toBe(true);
      expect(rowOf().getAttribute('title')).toBe(
        'This engine cannot brighten dark photos. Update LocalSR.',
      );
      expect(value()!.hasAttribute('disabled')).toBe(true);
      expect(value()!.textContent?.trim()).toBe('80%');
    });

    it('is locked while a job runs', async () => {
      const snapshot = dimSnapshot(true);
      snapshot.settings.step_stages = [stored()];
      snapshot.runtime.active_job_id = 'job-1';
      await mountWith(snapshot);
      expect(box()!.matches(':disabled')).toBe(true);
      expect(value()!.matches(':disabled')).toBe(true);
    });
  });

  it('a job that starts while the slider moves closes it; the value is not saved', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored()];
    let stateChanged: () => void = () => {};
    api.listenForStateChange.mockImplementation(async (handler) => {
      stateChanged = handler;
      return () => undefined;
    });
    const user = await mountWith(snapshot);
    await user.click(value()!);
    api.saveSettings.mockClear();
    await fireEvent.input(screen.getByRole('slider', { name: 'Lift' }) as HTMLInputElement, {
      target: { value: '70' },
    });
    const running = structuredClone(snapshot);
    running.runtime.active_job_id = 'job-1';
    api.refreshSnapshot.mockResolvedValue(running);
    stateChanged();
    await waitFor(() => expect(value()!.matches(':disabled')).toBe(true));
    expect(screen.queryByRole('group', { name: 'Low light options' })).toBeNull();
    expect(value()!.textContent?.trim()).toBe('50%');
    // After the job the saved strength is still there.
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    stateChanged();
    await waitFor(() => expect(value()!.matches(':disabled')).toBe(false));
    expect(value()!.textContent?.trim()).toBe('50%');
    expect(api.saveSettings).not.toHaveBeenCalled();
  });

  it('the Plan sheet names the model, the strength and Labs, with no arrows and no Change…', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    const sheet = await openAdvancedSettings(user);
    const row = within(sheet)
      .getAllByRole('listitem')
      .find((item) => item.textContent?.includes('HVI-CIDNet'))!;
    expect(within(row).getByText('Low light')).toBeTruthy();
    expect(row.textContent).toContain('50% · Labs');
    expect(within(row).queryByRole('button')).toBeNull();
  });

  it('a recipe or a workflow leaves the row as it is', async () => {
    const snapshot = dimSnapshot(true);
    snapshot.settings.step_stages = [stored(0.8)];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    const dialog = screen.getByRole('dialog', { name: 'Recipes' });
    await user.click(within(dialog).getByRole('button', { name: /^Low-light phone photo/ }));
    expect(
      within(dialog).getByText('Too dark as well? Tick Low light (Labs) afterwards.'),
    ).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Use workflow' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ recipe_recent: ['workflow.low-light'] }),
      ),
    );
    expect(lastSteps()).toEqual([stored(0.8)]);
    expect(box()!.checked).toBe(true);
  });

  describe('follows the slider', () => {
    // The photo is 640 × 480: the patch is cut at (128, 48).
    function patchSnapshot(lowlight: 'done' | 'waiting'): AppSnapshot {
      const snapshot = dimSnapshot(true);
      snapshot.engine!.features.push('patch_preview');
      snapshot.settings.step_stages = [stored()];
      const step = (kind: string, state: 'done' | 'waiting') => ({
        kind,
        fix: '',
        model_id: '',
        state,
        url: '',
        width: 384,
        height: 384,
        seconds: 0,
        note: '',
      });
      const state = {
        state: 'ready' as const,
        media_id: 'photo',
        region: { x: 128, y: 48, width: 384, height: 384 },
        estimate_seconds: 0,
        error: '',
        steps: [step('lowlight', lowlight), step('upscale', lowlight)],
      };
      snapshot.runtime.patches = { a: state, b: { ...state, steps: [], media_id: '' } };
      return snapshot;
    }
    const sent = () => api.requestPatchPreview.mock.calls.map(([request]) => request);
    const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

    it('input at 70 asks within 100 ms with the strength and stageLimit 1, and saves nothing', async () => {
      const user = await mountWith(patchSnapshot('done'));
      await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
      await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
      api.requestPatchPreview.mockClear();
      await user.click(value()!);
      api.saveSettings.mockClear();
      await fireEvent.input(screen.getByRole('slider', { name: 'Lift' }), {
        target: { value: '70' },
      });
      await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1), {
        timeout: 150,
      });
      const request = sent()[0];
      expect(request.stageLimit).toBe(1);
      expect((request.input as StartBatchInput).step_stages).toEqual([stored(0.7)]);
      expect(api.saveSettings).not.toHaveBeenCalled();
    });

    it('sends at most one request every 100 ms and the last one always', async () => {
      const user = await mountWith(patchSnapshot('done'));
      await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
      await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
      api.requestPatchPreview.mockClear();
      await user.click(value()!);
      for (const next of ['55', '60', '65', '70', '75']) {
        await fireEvent.input(screen.getByRole('slider', { name: 'Lift' }), {
          target: { value: next },
        });
      }
      await pause(300);
      const strengths = sent().map((request) => {
        const input = request?.input as StartBatchInput | undefined;
        return input?.step_stages?.[0]?.params?.lowlight_strength;
      });
      expect(strengths.length).toBeLessThanOrEqual(3);
      expect(strengths.at(-1)).toBe(0.75);
    });

    it('asks for nothing on input while the photo is not analysed yet', async () => {
      const user = await mountWith(patchSnapshot('waiting'));
      await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
      await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
      api.requestPatchPreview.mockClear();
      await user.click(value()!);
      await fireEvent.input(screen.getByRole('slider', { name: 'Lift' }), {
        target: { value: '70' },
      });
      await pause(250);
      expect(api.requestPatchPreview).not.toHaveBeenCalled();
      expect(value()!.textContent?.trim()).toBe('70%');
    });

    it('on change the setting is saved and the next request has no stageLimit', async () => {
      const user = await mountWith(patchSnapshot('done'));
      await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
      await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
      await user.click(value()!);
      await fireEvent.input(screen.getByRole('slider', { name: 'Lift' }), {
        target: { value: '70' },
      });
      await waitFor(() => expect(sent().some((request) => request.stageLimit === 1)).toBe(true));
      api.requestPatchPreview.mockClear();
      await fireEvent.change(screen.getByRole('slider', { name: 'Lift' }), {
        target: { value: '70' },
      });
      await waitFor(() => expect(lastSteps()).toEqual([stored(0.7)]));
      await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled(), { timeout: 2000 });
      expect(sent().at(-1)!.stageLimit ?? null).toBeNull();
      expect((sent().at(-1)!.input as StartBatchInput).step_stages).toEqual([stored(0.7)]);
    });

    it('See it on this photo turns the patch on with the Low light chip pressed', async () => {
      const snapshot = patchSnapshot('done');
      snapshot.settings.preview_patch_shown = false;
      const user = await mountWith(snapshot);
      await openGreen2FixTray(user, 'Low light');
      await user.click(screen.getByRole('button', { name: 'See on photo' }));
      await waitFor(() =>
        expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', true),
      );
    });
  });
});

describe('Reflections', () => {
  const GIB = 1024 ** 3;
  const stored = (model = 'windowseat_q3') => ({ step: 'dereflect', model_id: model });
  /**
   * A photo at 4× on an engine that lists Reflections, on a card of `memory` GiB. The sizes
   * named in `installed` are on the disk.
   */
  function glassSnapshot(memory = 16, installed: string[] = []): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features.push('image_dereflect', 'stage_params_and_masks');
    const cpu = snapshot.capabilities.devices.find((entry) => entry.type === 'cpu')!;
    snapshot.capabilities.devices = [
      {
        ...cpu,
        id: 'cuda:0',
        type: 'cuda',
        name: 'GeForce RTX',
        total_memory: memory * GIB,
        free_memory: (memory - 1) * GIB,
        is_integrated: false,
      },
      cpu,
    ];
    snapshot.settings.device_id = 'cuda:0';
    for (const model of snapshot.edit.step_models!) {
      model.installed = installed.includes(model.model_id);
    }
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
      output_format: 'jpg',
      output_directory: '/Users/test/Desktop',
    });
    return snapshot;
  }
  /** `glassSnapshot` on a Mac of `memory` GiB. */
  function glassMac(memory: number): AppSnapshot {
    const snapshot = glassSnapshot(16);
    const cpu = snapshot.capabilities.devices.find((entry) => entry.type === 'cpu')!;
    snapshot.capabilities.devices = [
      { ...snapshot.capabilities.devices[0], id: 'mps', type: 'mps', total_memory: memory * GIB },
      cpu,
    ];
    snapshot.capabilities.system_ram_total = memory * GIB;
    snapshot.settings.device_id = 'mps';
    return snapshot;
  }
  const fixGroup = () => screen.getByRole('group', { name: 'Fix' });
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;
  const box = () =>
    screen.queryByRole('checkbox', { name: 'Reflections' }) as HTMLInputElement | null;
  const rowOf = () => box()!.closest('.fix-row') as HTMLElement;
  const value = () => within(rowOf()).queryByRole('button', { name: /^Reflections options/ });
  const sizeGroup = () => screen.getByRole('radiogroup', { name: 'Model size' });
  const size = (name: string) =>
    within(sizeGroup()).getByRole('radio', { name }) as HTMLButtonElement;
  const lastSteps = () =>
    (api.saveSettings.mock.lastCall?.[0] as UiSettings | undefined)?.step_stages;
  const TITLE =
    'Removes reflections from a photo taken through glass: a shop window, a car window, a museum case, a picture frame.';

  it('is the second checkbox of the group Fix after Dust & scratches, unticked, with Labs and the tip', async () => {
    const snapshot = glassSnapshot();
    snapshot.engine!.features.push('image_repair');
    const user = await mountWith(snapshot);
    const boxes = within(cleanUpGroup()).getAllByRole('checkbox');
    expect(boxes[0]).toBe(screen.getByRole('checkbox', { name: 'Dust & scratches' }));
    expect(boxes[1]).toBe(box());
    expect(box()!.checked).toBe(false);
    expect(within(rowOf()).getByText('Labs')).toBeTruthy();
    expect(rowOf().getAttribute('title')).toBe(TITLE);
    await user.click(screen.getByRole('button', { name: 'About Reflections' }));
    const tip = screen.getByRole('tooltip').textContent!;
    expect(tip).toContain(
      'Removes window or glass reflections from a photo taken through a pane before other fixes run, which can shift brightness a bit. Mirror reflections stay.',
    );
    expect(tip).toContain(' On a 16 GB graphics card, each part takes about 12 seconds.');
    expect(tip).not.toMatch(/2900|softer|12 tiles|16 parts/);
  });

  it('is not there for a video, without the feature or the sizes, or in Edit', async () => {
    const clip = glassSnapshot();
    clip.media = [video('clip', true)];
    clip.settings.task = 'video';
    await mountWith(clip);
    expect(box()).toBeNull();
    cleanup();

    const noFeature = glassSnapshot();
    noFeature.engine!.features = noFeature.engine!.features.filter(
      (feature) => feature !== 'image_dereflect',
    );
    await mountWith(noFeature);
    expect(box()).toBeNull();
    cleanup();

    const noSizes = glassSnapshot();
    delete noSizes.edit.step_models;
    await mountWith(noSizes);
    expect(box()).toBeNull();
    cleanup();

    const edit = glassSnapshot();
    edit.settings.task = 'edit';
    await mountWith(edit);
    expect(box()).toBeNull();
  });

  it('ticking on a 16 GB card stores Medium, shows 10.2 GB and names the plan line', async () => {
    const user = await mountWith(glassSnapshot());
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q3')]));
    expect(value()!.textContent?.trim()).toBe('Medium · 10.2 GB');
    expect(value()!.getAttribute('title')).toBe('WindowSeat · Medium · 10.2 GB');
    expect(value()!.getAttribute('aria-label')).toBe(
      'Reflections options, WindowSeat · Medium · 10.2 GB',
    );
    await waitFor(() => expect(green2PlanLine()).toBe('Reflections → Upscale 4×'));
  });

  it('ticking with the largest installed size that fits stores that size and asks for nothing', async () => {
    const user = await mountWith(glassSnapshot(16, ['windowseat_q2']));
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q2')]));
    expect(value()!.textContent?.trim()).toBe('Small');
    expect(within(foot()).queryByText(/to download/)).toBeNull();
    cleanup();
    const both = await mountWith(glassSnapshot(16, ['windowseat_q2', 'windowseat_q4']));
    await both.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q4')]));
  });

  it('a missing size asks for its download on the cost line, Start and the row title', async () => {
    const snapshot = glassSnapshot();
    snapshot.settings.step_stages = [stored()];
    await mountWith(snapshot);
    expect(value()!.textContent?.trim()).toBe('Medium · 10.2 GB');
    expect(
      await screen.findByRole('button', { name: 'Download 10.2 GB, then upscale' }),
    ).toBeTruthy();
    expect(rowOf().getAttribute('title')).toBe(`${TITLE.slice(0, -1)} · 10.2 GB download`);
  });

  it('the popover has the model, the three sizes, the facts line and the note', async () => {
    const snapshot = glassSnapshot();
    snapshot.settings.step_stages = [stored('windowseat_q4')];
    const user = await mountWith(snapshot);
    const popover = await openGreen2FixTray(user, 'Reflections');
    expect(value()!.getAttribute('title')).toContain('WindowSeat');
    expect(
      within(sizeGroup())
        .getAllByRole('radio')
        .map((radio) => radio.textContent),
    ).toEqual(['Small', 'Medium', 'Large']);
    expect(size('Large').getAttribute('aria-checked')).toBe('true');
    expect(size('Small').getAttribute('title')).toBe(
      '7.9 GB download · needs 8 GB of GPU memory · may remove strong reflections only partly',
    );
    expect(size('Medium').getAttribute('title')).toBe(
      '10.2 GB download · needs 12 GB of GPU memory',
    );
    expect(size('Large').getAttribute('title')).toBe(
      '13.5 GB download · needs 16 GB of GPU memory',
    );
    const text = popover.textContent!.replace(/\s+/g, ' ');
    expect(text).toContain('Labs · 13.5 GB download · needs 16 GB of GPU memory');
    await user.click(within(rowOf()).getByRole('button', { name: 'About Reflections' }));
    expect(screen.getByRole('tooltip').textContent).toContain(
      'Removes window or glass reflections from a photo taken through a pane before other fixes run',
    );
    expect(text).not.toMatch(/softer/);
  });

  it('pressing Small stores it, follows on the value and the cost line, keeps the popover open and downloads nothing', async () => {
    const snapshot = glassSnapshot();
    snapshot.settings.step_stages = [stored('windowseat_q4')];
    const user = await mountWith(snapshot);
    await openGreen2FixTray(user, 'Reflections');
    await user.click(size('Small'));
    await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q2')]));
    expect(value()!.textContent?.trim()).toBe('Small · 7.9 GB');
    expect(
      await screen.findByRole('button', { name: 'Download 7.9 GB, then upscale' }),
    ).toBeTruthy();
    expect(screen.getByRole('group', { name: 'Reflections options' })).toBeTruthy();
    expect(size('Small').getAttribute('title')).toContain(
      'may remove strong reflections only partly',
    );
    expect(api.downloadModel).not.toHaveBeenCalled();
  });

  it('a 12 GiB card ticks Medium and has Large disabled with its title', async () => {
    const user = await mountWith(glassSnapshot(12));
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q3')]));
    await openGreen2FixTray(user, 'Reflections');
    expect(size('Medium').getAttribute('aria-checked')).toBe('true');
    expect(size('Large').disabled).toBe(true);
    expect(size('Large').getAttribute('title')).toBe('Needs 16 GB of GPU memory.');
    expect(size('Small').disabled).toBe(false);
  });

  it('a 6 GiB card has the row disabled with its reason, and the tip says so', async () => {
    const user = await mountWith(glassSnapshot(6));
    expect(box()!.disabled).toBe(true);
    expect(rowOf().classList.contains('disabled')).toBe(true);
    expect(rowOf().getAttribute('title')).toBe(
      'Not available on this device: Reflections needs a graphics card with 8 GB of memory.',
    );
    await user.click(screen.getByRole('button', { name: 'About Reflections' }));
    const tip = screen.getByRole('tooltip').textContent!;
    expect(tip).toContain(
      ' Not available on this device, because it needs a graphics card with 8 GB of memory.',
    );
    expect(tip).not.toContain('On a 16 GB graphics card');
  });

  it('a stored size on a 6 GiB card stays ticked and enabled; the value does not open', async () => {
    const snapshot = glassSnapshot(6);
    snapshot.settings.step_stages = [stored('windowseat_q2')];
    await mountWith(snapshot);
    expect(box()!.checked).toBe(true);
    expect(box()!.disabled).toBe(false);
    expect(value()!.hasAttribute('disabled')).toBe(true);
    expect(rowOf().getAttribute('title')).toBe(
      'Not available on this device: Reflections needs a graphics card with 8 GB of memory.',
    );
  });

  it('a stored size that is too heavy opens with it checked and asks for a smaller one', async () => {
    const snapshot = glassSnapshot(12);
    snapshot.settings.step_stages = [stored('windowseat_q4')];
    const user = await mountWith(snapshot);
    expect(rowOf().getAttribute('title')).toBe(
      'Large needs 16 GB of GPU memory. Choose a smaller size.',
    );
    await user.click(value()!);
    expect(size('Large').getAttribute('aria-checked')).toBe('true');
    expect(size('Large').disabled).toBe(false);
    expect(screen.getByRole('group', { name: 'Reflections options' }).textContent).toContain(
      'Too heavy for this computer',
    );
  });

  it('a stored size without the feature is ticked and its title says to update', async () => {
    const snapshot = glassSnapshot();
    snapshot.engine!.features = snapshot.engine!.features.filter(
      (feature) => feature !== 'image_dereflect',
    );
    snapshot.settings.step_stages = [stored()];
    await mountWith(snapshot);
    expect(box()!.checked).toBe(true);
    expect(rowOf().getAttribute('title')).toBe(
      'This engine cannot remove reflections. Update LocalSR.',
    );
    expect(value()!.hasAttribute('disabled')).toBe(true);
  });

  it('unticking forgets the size, ticking again takes the default again', async () => {
    const snapshot = glassSnapshot();
    snapshot.settings.step_stages = [stored('windowseat_q4')];
    const user = await mountWith(snapshot);
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([]));
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q3')]));
  });

  it('leaves a stored repair, Low light and background alone and plans them in order', async () => {
    const snapshot = glassSnapshot(16, ['windowseat_q3']);
    snapshot.engine!.features.push('image_repair', 'image_lowlight', 'image_background_removal');
    snapshot.catalog.models.find((model) => model.model_id === 'cidnet_lowlight')!.installed = true;
    snapshot.media = [{ ...image('photo', true), repair_marks: 2, repair_rev: 1 }];
    const repair = { step: 'repair' };
    const low = {
      step: 'lowlight',
      model_id: 'cidnet_lowlight',
      params: { lowlight_strength: 0.5 },
    };
    const background = { step: 'remove_background', model_id: 'birefnet_general' };
    snapshot.settings.step_stages = [background, low, repair];
    const user = await mountWith(snapshot);
    await user.click(box()!);
    await waitFor(() =>
      expect(lastSteps()).toEqual([background, low, repair, stored('windowseat_q3')]),
    );
    await waitFor(() =>
      expect(green2PlanLine()).toBe(
        'Dust & scratches → Reflections → Low light → Background → Upscale 4×',
      ),
    );
    await user.click(box()!);
    await waitFor(() => expect(lastSteps()).toEqual([background, low, repair]));
  });

  it('runs alone at Same size without Nothing to run', async () => {
    const snapshot = glassSnapshot(16, ['windowseat_q3']);
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() => expect(green2PlanLine()).toBe('Reflections'));
    expect(within(foot()).queryByText('Nothing to run')).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('is locked while a job runs', async () => {
    const snapshot = glassSnapshot(16, ['windowseat_q3']);
    snapshot.settings.step_stages = [stored()];
    snapshot.runtime.active_job_id = 'job-1';
    await mountWith(snapshot);
    expect(box()!.matches(':disabled')).toBe(true);
    expect(value()!.matches(':disabled')).toBe(true);
  });

  it('the Plan sheet names WindowSeat, the size and Labs, with no arrows and no Change…', async () => {
    const snapshot = glassSnapshot(16, ['windowseat_q4']);
    snapshot.settings.step_stages = [stored('windowseat_q4')];
    const user = await mountWith(snapshot);
    const sheet = await openAdvancedSettings(user);
    const row = within(sheet)
      .getAllByRole('listitem')
      .find((item) => item.textContent?.includes('WindowSeat'))!;
    expect(within(row).getByText('Reflections')).toBeTruthy();
    expect(row.textContent).toContain('Large · Labs');
    expect(within(row).queryByRole('button')).toBeNull();
  });

  it('a recipe or a workflow leaves the row as it is', async () => {
    const snapshot = glassSnapshot(16, ['windowseat_q3']);
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    const dialog = screen.getByRole('dialog', { name: 'Recipes' });
    await user.click(within(dialog).getByRole('button', { name: /^Low-light phone photo/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Use workflow' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ recipe_recent: ['workflow.low-light'] }),
      ),
    );
    expect(lastSteps()).toEqual([stored()]);
    expect(box()!.checked).toBe(true);
  });

  it('See it on this photo turns the patch on', async () => {
    const snapshot = glassSnapshot(16, ['windowseat_q3']);
    snapshot.engine!.features.push('patch_preview');
    snapshot.settings.preview_patch_shown = false;
    snapshot.settings.step_stages = [stored()];
    const user = await mountWith(snapshot);
    await openGreen2FixTray(user, 'Reflections');
    await user.click(screen.getByRole('button', { name: 'See on photo' }));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', true),
    );
  });

  describe('on a Mac', () => {
    it('a 16 GB Mac ticks Medium, with Small enabled, Large disabled and the Mac wording', async () => {
      const user = await mountWith(glassMac(16));
      expect(box()!.disabled).toBe(false);
      await user.click(box()!);
      await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q3')]));
      await openGreen2FixTray(user, 'Reflections');
      expect(size('Medium').getAttribute('aria-checked')).toBe('true');
      expect(size('Small').disabled).toBe(false);
      expect(size('Medium').disabled).toBe(false);
      expect(size('Medium').getAttribute('title')).toContain('needs 16 GB of memory');
      // Large is not offered on a Mac at all.
      expect(size('Large').disabled).toBe(true);
      expect(size('Large').getAttribute('title')).toBe('Not offered on a Mac.');
      expect(size('Small').getAttribute('title')).toContain('needs 16 GB of memory');
      expect(screen.getByRole('group', { name: 'Reflections options' }).textContent).toContain(
        'needs 16 GB of memory',
      );
    });

    it('a 24 GB Mac ticks Medium', async () => {
      const user = await mountWith(glassMac(24));
      await user.click(box()!);
      await waitFor(() => expect(lastSteps()).toEqual([stored('windowseat_q3')]));
    });

    it('an 8 GB Mac has the row disabled with the Mac wording', async () => {
      await mountWith(glassMac(8));
      expect(box()!.disabled).toBe(true);
      expect(rowOf().getAttribute('title')).toBe(
        'Not available on this Mac: Reflections needs 16 GB of memory.',
      );
    });
  });
});

describe('Dust & scratches', () => {
  /** Photos with these marks, the first one open, at 2× with nothing ticked. */
  function scratchedSnapshot(marks: number[] = [0], listed = true): AppSnapshot {
    const names = ['photo', 'second', 'third'];
    const snapshot = readySnapshot(
      marks.map((count, index) => ({
        ...image(names[index], index === 0),
        repair_marks: count,
        repair_rev: count > 0 ? 1 : 0,
      })),
    );
    if (listed) snapshot.engine!.features.push('image_repair', 'stage_params_and_masks');
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
    });
    return snapshot;
  }
  /** Same size with nothing else ticked. */
  const same = (snapshot: AppSnapshot): AppSnapshot => {
    Object.assign(snapshot.settings, { task: 'denoise', output_scale: 1, selected_model_id: '' });
    return snapshot;
  };
  const ticked = (snapshot: AppSnapshot): AppSnapshot => {
    snapshot.settings.step_stages = [{ step: 'repair' }];
    return snapshot;
  };
  const fixGroup = () => screen.getByRole('group', { name: 'Fix' });
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;
  const box = () =>
    screen.queryByRole('checkbox', { name: 'Dust & scratches' }) as HTMLInputElement | null;
  const value = () => document.querySelector<HTMLButtonElement>('.fix-value[data-paints]');
  const toolbar = () => screen.queryByRole('toolbar', { name: 'Dust & scratches' });
  const sizeText = () => document.querySelector('.paint-size-text')?.textContent ?? '';
  const saved = () => api.setStepStrokes.mock.calls.at(-1)?.[2] ?? null;
  const press = (key: string, init: KeyboardEventInit = {}) =>
    fireEvent.keyDown(document.activeElement ?? document.body, { key, ...init });

  let stage = { width: 0, height: 0 };
  /** A point on the canvas in source pixels, rounded as a stroke keeps it. */
  const source = (x: number, y: number): number[] => [
    Math.round(((x - 400) * 640 * 10) / stage.width + 3200) / 10,
    Math.round(((y - 300) * 480 * 10) / stage.height + 2400) / 10,
  ];

  /** The viewer at 800 × 600 with the 640 × 480 photo fitted into it. */
  async function viewer(): Promise<HTMLElement> {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const picture = await waitFor(() => {
      const element = document.querySelector<HTMLImageElement>('.source-image');
      expect(element).toBeTruthy();
      return element!;
    });
    Object.defineProperty(picture, 'naturalWidth', { value: 640, configurable: true });
    Object.defineProperty(picture, 'naturalHeight', { value: 480, configurable: true });
    await fireEvent.load(picture);
    await waitFor(() =>
      expect(
        parseFloat(document.querySelector<HTMLElement>('.image-stage')?.style.width ?? '0'),
      ).toBeGreaterThan(100),
    );
    const style = document.querySelector<HTMLElement>('.image-stage')!.style;
    stage = { width: parseFloat(style.width), height: parseFloat(style.height) };
    return screen.getByRole('application', { name: 'Media comparison canvas' });
  }

  async function drag(canvas: HTMLElement, points: [number, number][], init = {}): Promise<void> {
    const [first, ...rest] = points;
    await fireEvent.pointerDown(canvas, {
      pointerId: 1,
      button: 0,
      clientX: first[0],
      clientY: first[1],
      ...init,
    });
    for (const [x, y] of rest) {
      await fireEvent.pointerMove(canvas, { pointerId: 1, clientX: x, clientY: y });
    }
    const last = points.at(-1)!;
    await fireEvent.pointerUp(canvas, { pointerId: 1, clientX: last[0], clientY: last[1] });
  }

  /** Opens painting from the ticked row of a photo without paint, laid out for strokes. */
  async function painting(snapshot = ticked(scratchedSnapshot())) {
    const user = await mountWith(snapshot);
    const canvas = await viewer();
    await user.click(value()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    return { user, canvas };
  }

  it('is the first checkbox of the group Fix on a photo, unticked and without a value', async () => {
    await mountWith(scratchedSnapshot());
    const boxes = within(screen.getByRole('group', { name: 'Clean up' })).getAllByRole('checkbox');
    expect(boxes[0]).toBe(box());
    expect(box()!.checked).toBe(false);
    expect(value()).toBeNull();
    expect(box()!.closest('.fix-row')!.getAttribute('title')).toBe(
      'Repairs small marks that you paint over: dust, scratches, spots.',
    );
  });

  it('is not there for a video, in Edit, or without the feature', async () => {
    const clip = scratchedSnapshot();
    clip.media = [video('clip', true)];
    clip.settings.task = 'video';
    await mountWith(clip);
    expect(box()).toBeNull();
    cleanup();
    const edit = scratchedSnapshot();
    edit.settings.task = 'edit';
    await mountWith(edit);
    expect(box()).toBeNull();
    cleanup();
    await mountWith(scratchedSnapshot([0], false));
    expect(box()).toBeNull();
  });

  it('ticking a photo without paint stores the step and opens painting with focus on Paint', async () => {
    const user = await mountWith(scratchedSnapshot());
    expect(green2PreviewButton()).toBeTruthy();
    await user.click(box()!);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [{ step: 'repair' }] }),
      ),
    );
    await waitFor(() => expect(toolbar()).toBeTruthy());
    expect(api.getStepStrokes).toHaveBeenCalledWith('photo', 'repair');
    const paint = within(toolbar()!).getByRole('radio', { name: 'Paint' });
    await waitFor(() => expect(document.activeElement).toBe(paint));
    expect(paint.getAttribute('aria-checked')).toBe('true');
    expect(document.querySelector('.patch-frame')).toBeNull();
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    expect(screen.queryByRole('radiogroup', { name: 'Comparison view' })).toBeNull();
    expect(value()!.textContent?.trim()).toBe('Paint…');
    expect(value()!.title).toBe('Paint over the marks on this photo');
  });

  it('with 3 marks the value reads 3 marks and opens painting only when pressed', async () => {
    const user = await mountWith(ticked(scratchedSnapshot([3])));
    expect(value()!.textContent?.trim()).toBe('3 marks');
    expect(value()!.title).toBe('3 marks on this photo. Click to change them.');
    expect(toolbar()).toBeNull();
    await user.click(value()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
  });

  it('a stroke is saved 300 ms after it ends in source pixels, and the value follows the snapshot', async () => {
    const { canvas } = await painting();
    const painted = ticked(scratchedSnapshot([1]));
    api.refreshSnapshot.mockResolvedValue(structuredClone(painted));
    await drag(canvas, [
      [400, 300],
      [440, 300],
      [480, 320],
    ]);
    expect(api.setStepStrokes).not.toHaveBeenCalled();
    await waitFor(() => expect(api.setStepStrokes).toHaveBeenCalledTimes(1));
    const points = [...source(400, 300), ...source(440, 300), ...source(480, 320)];
    expect(points.slice(0, 2)).toEqual([320, 240]);
    expect(api.setStepStrokes).toHaveBeenLastCalledWith('photo', 'repair', [
      { mode: 'paint', size: 4, points },
    ]);
    await waitFor(() => expect(value()!.textContent?.trim()).toBe('1 mark'));
    expect(document.querySelector('.mask-paint path')?.getAttribute('d')).toBe(
      `M${points[0]} ${points[1]} L${points[2]} ${points[3]} ${points[4]} ${points[5]}`,
    );
  });

  it('E paints an erase stroke and B goes back to Paint', async () => {
    const { canvas } = await painting();
    await press('e');
    expect(
      within(toolbar()!).getByRole('radio', { name: 'Erase' }).getAttribute('aria-checked'),
    ).toBe('true');
    await drag(canvas, [
      [400, 300],
      [420, 300],
    ]);
    await waitFor(() =>
      expect(saved()).toEqual([
        { mode: 'erase', size: 4, points: [...source(400, 300), ...source(420, 300)] },
      ]),
    );
    await press('b');
    expect(
      within(toolbar()!).getByRole('radio', { name: 'Paint' }).getAttribute('aria-checked'),
    ).toBe('true');
  });

  it('] and [ change the size by 1.25 and stay inside the limits', async () => {
    await painting();
    expect(sizeText()).toBe('4 px');
    await press(']');
    expect(sizeText()).toBe('5 px');
    await press('[');
    expect(sizeText()).toBe('4 px');
    for (let step = 0; step < 20; step += 1) await press(']');
    expect(sizeText()).toBe('40 px');
    for (let step = 0; step < 30; step += 1) await press('[');
    expect(sizeText()).toBe('2 px');
  });

  it('Undo, ⌘Z and ⇧⌘Z take strokes off and put them back; Undo is off with nothing to take', async () => {
    const { user, canvas } = await painting();
    const undoButton = () =>
      within(toolbar()!).getByRole('button', { name: 'Undo' }) as HTMLButtonElement;
    expect(undoButton().disabled).toBe(true);
    await drag(canvas, [[400, 300]]);
    await drag(canvas, [[200, 100]]);
    expect(document.querySelectorAll('.mask-paint path')).toHaveLength(2);
    expect(undoButton().disabled).toBe(false);
    await user.click(undoButton());
    expect(document.querySelectorAll('.mask-paint path')).toHaveLength(1);
    await press('z', { metaKey: true });
    expect(document.querySelectorAll('.mask-paint path')).toHaveLength(0);
    expect(undoButton().disabled).toBe(true);
    await press('z', { metaKey: true, shiftKey: true });
    expect(document.querySelectorAll('.mask-paint path')).toHaveLength(1);
    await press('y', { ctrlKey: true });
    expect(document.querySelectorAll('.mask-paint path')).toHaveLength(2);
    await waitFor(() => expect(saved()).toHaveLength(2));
  });

  it('Clear saves an empty list and Undo brings the strokes back', async () => {
    const { user, canvas } = await painting();
    await drag(canvas, [[400, 300]]);
    await drag(canvas, [[200, 100]]);
    await waitFor(() => expect(saved()).toHaveLength(2));
    await user.click(within(toolbar()!).getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(saved()).toEqual([]));
    expect(
      (within(toolbar()!).getByRole('button', { name: 'Clear' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    await user.click(within(toolbar()!).getByRole('button', { name: 'Undo' }));
    await waitFor(() => expect(saved()).toHaveLength(2));
  });

  it('Esc ends painting with focus on the value, and the view switch comes back', async () => {
    const snapshot = ticked(scratchedSnapshot([2]));
    snapshot.jobs = [
      {
        id: 'saved',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/saved.png',
        error: '',
        created_at: 1,
      },
    ];
    snapshot.runtime.comparison_pair = {
      media_id: '',
      generation: 0,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    api.listMediaResults.mockResolvedValue(historyOf('photo', [row('saved')]));
    api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
      if (!pair) return;
      snapshot.runtime.comparison_pair = {
        media_id: mediaId,
        generation: 1,
        showing: {
          target_id: pair.showing,
          preview_data_url: 'data:image/jpeg;base64,saved',
          width: 1280,
          height: 960,
          preview_width: 1280,
          preview_height: 960,
        },
        against: { target_id: 'original', preview_data_url: '', width: 640, height: 480 },
      };
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    });
    const user = await mountWith(snapshot);
    await screen.findByRole('radiogroup', { name: 'Comparison view' });
    await user.click(value()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    expect(screen.queryByRole('radiogroup', { name: 'Comparison view' })).toBeNull();
    await press('Escape');
    await waitFor(() => expect(toolbar()).toBeNull());
    expect(document.activeElement).toBe(value());
    expect(screen.getByRole('radiogroup', { name: 'Comparison view' })).toBeTruthy();
  });

  it('another photo keeps painting with its own strokes; a video ends it', async () => {
    const snapshot = ticked(scratchedSnapshot([0, 0]));
    snapshot.media.push(video('clip'));
    await painting(snapshot);
    const other = structuredClone(snapshot);
    other.media.forEach((media) => (media.selected = media.id === 'second'));
    api.refreshSnapshot.mockResolvedValue(other);
    (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
    await waitFor(() => expect(api.getStepStrokes).toHaveBeenCalledWith('second', 'repair'));
    expect(toolbar()).toBeTruthy();
    const clip = structuredClone(snapshot);
    clip.media.forEach((media) => (media.selected = media.id === 'clip'));
    api.refreshSnapshot.mockResolvedValue(clip);
    (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
    await waitFor(() => expect(toolbar()).toBeNull());
  });

  it('removing the painted photo ends painting without sending its paint', async () => {
    const snapshot = ticked(scratchedSnapshot([0, 0]));
    const { canvas } = await painting(snapshot);
    await drag(canvas, [[400, 300]]);
    const removed = structuredClone(snapshot);
    removed.media = removed.media.filter((media) => media.id !== 'photo');
    removed.media[0].selected = true;
    api.refreshSnapshot.mockResolvedValue(removed);
    (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
    await waitFor(() => expect(toolbar()).toBeNull());
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(api.setStepStrokes).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('at Same size with nothing else, a photo without paint has nothing to run', async () => {
    await mountWith(same(ticked(scratchedSnapshot())));
    expect(
      await screen.findByText('Nothing to run. Paint over the marks first, or pick another fix.'),
    ).toBeTruthy();
    expect(within(foot()).getByText('Nothing to run')).toBeTruthy();
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('at Same size with nothing else, 3 marks run Dust & scratches, named in the Plan sheet', async () => {
    const user = await mountWith(same(ticked(scratchedSnapshot([3]))));
    await waitFor(() => expect(green2PlanLine()).toBe('Dust & scratches'));
    expect(screen.queryByText(/Nothing to run/)).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Restore selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
    const sheet = await openGreen2Advanced(user);
    expect(within(sheet).getByText('3 marks')).toBeTruthy();
    expect(within(sheet).queryByRole('button', { name: /Change/ })).toBeNull();
  });

  it('at 2× with Noise and no paint, the plan line leaves the step out', async () => {
    const snapshot = ticked(scratchedSnapshot());
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'scunet_color_real_psnr' }];
    await mountWith(snapshot);
    await waitFor(() => expect(green2PlanLine()).toBe('Noise → Upscale 2×'));
  });

  it('three photos, one painted, the tick alone: the all-button counts 1', async () => {
    await mountWith(same(ticked(scratchedSnapshot([0, 2, 0]))));
    const all = await screen.findByRole('button', { name: 'Restore all 1' });
    expect((all as HTMLButtonElement).disabled).toBe(false);
    const one = screen.getByRole('button', { name: 'Only this one' }) as HTMLButtonElement;
    expect(one.disabled).toBe(true);
    expect(one.title).toBe('Nothing to run. Paint over the marks first, or pick another fix.');
    expect(value()!.title).toBe('Paint over the marks on this photo. 1 of 3 photos has marks.');
  });

  it('disables the batch button when no photo has marks for the ticked step, even if another step was painted', async () => {
    const snapshot = same(ticked(scratchedSnapshot([0, 0])));
    snapshot.media[1] = { ...snapshot.media[1], remove_marks: 1, remove_rev: 1 };
    await mountWith(snapshot);
    const buttons = [...document.querySelectorAll<HTMLButtonElement>('.status-actions .start')];
    expect(buttons.map((button) => button.textContent?.trim())).toEqual([
      'Only this one',
      'Restore all 0',
    ]);
    for (const button of buttons) {
      expect(button.disabled).toBe(true);
      expect(button.title).toBe('Nothing to run. Paint over the marks first, or pick another fix.');
    }
  });

  it('while a job runs the value is disabled with its title', async () => {
    const snapshot = ticked(scratchedSnapshot([0, 0]));
    snapshot.runtime.active_job_id = 'job-running';
    snapshot.jobs = [
      {
        id: 'job-running',
        media_id: 'second',
        media_name: 'second.png',
        media_kind: 'image',
        status: 'running',
        progress: 10,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    await mountWith(snapshot);
    expect(value()!.disabled).toBe(true);
    expect(value()!.title).toBe('Available when the job finishes.');
  });

  it('the preview patch runs the repair, painting closes it for good and a reopened one asks for the new paint', async () => {
    const snapshot = ticked(scratchedSnapshot([1]));
    const user = await mountWith(snapshot);
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(1));
    const first = api.requestPatchPreview.mock.calls[0][0];
    expect((first.input as StartBatchInput).step_stages).toEqual([{ step: 'repair' }]);
    await user.click(value()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    await waitFor(() => expect(api.cancelPatchPreview).toHaveBeenCalledWith('a'));
    await press('Escape');
    await waitFor(() => expect(toolbar()).toBeNull());
    // Painting started and ended: the preview is closed and nothing asks again by itself.
    expect(green2PreviewButton().getAttribute('aria-pressed')).toBe('false');
    // The host saved more paint; the reopened preview asks with the new mask.
    const painted = ticked(scratchedSnapshot([2]));
    painted.media[0].repair_rev = 2;
    api.refreshSnapshot.mockResolvedValue(structuredClone(painted));
    (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(api.requestPatchPreview).toHaveBeenCalledTimes(1);
    await openGreen2PatchPreview(user, () => expect(api.refreshSnapshot).toHaveBeenCalled());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(2), {
      timeout: 2000,
    });
  });

  it('stays ticked on a photo while the video setting keeps HDR', async () => {
    const snapshot = ticked(scratchedSnapshot([3]));
    snapshot.settings.video_hdr_mode = 'preserve';
    await mountWith(snapshot);
    expect(box()!.checked).toBe(true);
    expect(box()!.disabled).toBe(false);
    expect(value()!.textContent?.trim()).toBe('3 marks');
  });

  it('a stored step stays on an engine without the feature, and its value cannot paint', async () => {
    await mountWith(ticked(scratchedSnapshot([0], false)));
    expect(box()!.checked).toBe(true);
    expect(box()!.closest('.fix-row')!.getAttribute('title')).toBe(
      'This engine cannot repair marks. Update LocalSR.',
    );
    expect(value()!.disabled).toBe(true);
  });

  describe('Dust & scratches, model', () => {
    const WIDE_TITLE = 'Repairs marks that you paint over: dust, scratches, spots, stains.';
    const OLD_TITLE = 'Repairs small marks that you paint over: dust, scratches, spots.';
    /** The photos with these marks, the row ticked, an engine that lists the model. MI-GAN is
     *  installed or not (the other models of the ready snapshot always are). */
    function modelSnapshot(marks: number[], installed = false, listed = true): AppSnapshot {
      const snapshot = ticked(scratchedSnapshot(marks));
      if (listed) snapshot.engine!.features.push('image_repair_model');
      for (const model of snapshot.catalog.models) {
        if (model.model_id === 'migan') model.installed = installed;
      }
      return snapshot;
    }
    const rowTitle = () => box()!.closest('.fix-row')!.getAttribute('title');
    const startButton = () => screen.queryByRole('button', { name: /^Download [\d.]+ MB, then / });
    const tip = () => toolbar()!.querySelector<HTMLElement>('.help-tip-text')!.textContent ?? '';

    it('ticked, 3 marks, model missing: the cost line, Start and the row title ask for 28 MB', async () => {
      await mountWith(modelSnapshot([3]));
      await waitFor(() =>
        expect(startButton()?.textContent?.trim()).toBe('Download 28 MB, then upscale'),
      );
      expect(rowTitle()).toBe(`${WIDE_TITLE.slice(0, -1)} · 28 MB download`);
      expect(value()!.textContent?.trim()).toBe('3 marks');
    });

    it('ticked, no marks anywhere: no download is asked', async () => {
      await mountWith(modelSnapshot([0, 0]));
      await waitFor(() => expect(rowTitle()).toBe(WIDE_TITLE));
      expect(within(foot()).queryByText(/to download/)).toBeNull();
      expect(startButton()).toBeNull();
      expect(value()!.textContent?.trim()).toBe('Paint…');
    });

    it('ticked without marks on the open photo: warns in the panel foot without blocking Start', async () => {
      await mountWith(modelSnapshot([0], true));
      await waitFor(() =>
        expect(document.querySelector('.panel-foot .inline-warning')?.textContent?.trim()).toBe(
          'Dust & scratches needs a painted area and is skipped without one.',
        ),
      );
      const start = screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement;
      expect(start.disabled).toBe(false);
    });

    it('two photos, the open one unpainted and the other painted: the download is asked', async () => {
      const snapshot = modelSnapshot([0, 2]);
      snapshot.settings.batch_mode = true;
      await mountWith(snapshot);
      await waitFor(() => expect(startButton()).toBeTruthy());
      // The plan line is the open photo's: it has no marks, so the step is not on it.
      expect(green2PlanLine()).not.toContain('Dust & scratches');
      expect(rowTitle()).toBe(`${WIDE_TITLE.slice(0, -1)} · 28 MB download`);
      expect(value()!.textContent?.trim()).toBe('Paint…');
    });

    it('one photo at a time, only the other painted: nothing is sent, so nothing is asked', async () => {
      const snapshot = modelSnapshot([0, 2]);
      snapshot.settings.batch_mode = false;
      await mountWith(snapshot);
      await waitFor(() => expect(rowTitle()).toBe(WIDE_TITLE));
      expect(within(foot()).queryByText(/to download/)).toBeNull();
    });

    it('model installed: nothing to download, the Plan sheet names MI-GAN beside 3 marks', async () => {
      const user = await mountWith(modelSnapshot([3], true));
      await waitFor(() => expect(green2PlanLine()).toBe('Dust & scratches → Upscale 2×'));
      expect(within(foot()).queryByText(/to download/)).toBeNull();
      expect(startButton()).toBeNull();
      expect(rowTitle()).toBe(WIDE_TITLE);
      const sheet = await openGreen2Advanced(user);
      const row = within(sheet).getByText('3 marks').closest('.plan-row') as HTMLElement;
      expect(within(row).getByText('Dust & scratches')).toBeTruthy();
      expect(within(row).getByText('MI-GAN')).toBeTruthy();
    });

    it("feature not listed: the row title and the paint bar tip are today's", async () => {
      const { user: painter } = await painting(modelSnapshot([3], false, false));
      void painter;
      expect(rowTitle()).toBe(OLD_TITLE);
      expect(tip()).toContain('suits small marks on sky, walls, and skin.');
      expect(tip()).not.toContain('MI-GAN');
      expect(within(foot()).queryByText(/to download/)).toBeNull();
    });

    it('paint bar open, model listed: About Dust & scratches holds the new tip', async () => {
      await painting(modelSnapshot([3], true));
      expect(tip()).toContain('a speck of dust, a scratch, a spot, a stain.');
      expect(tip()).toContain('wider ones are filled by a small model, MI-GAN');
      expect(tip()).toContain(
        'A mark over a face, lettering, or fine detail can still come out wrong.',
      );
      expect(tip()).not.toContain('smeared');
      expect(tip()).not.toContain('28 MB');
    });

    it("paint bar open, model missing: the tip adds the first start's download", async () => {
      await painting(modelSnapshot([3], false));
      expect(tip().endsWith(' The first start downloads 28 MB.')).toBe(true);
    });

    it("paint bar open, model missing: the tip's size is the catalog's, not a fixed 28 MB", async () => {
      const snapshot = modelSnapshot([3], false);
      snapshot.catalog.models.find((model) => model.model_id === 'migan')!.size_bytes = 41_000_000;
      await painting(snapshot);
      expect(tip().endsWith(' The first start downloads 41 MB.')).toBe(true);
    });
  });
});

describe('Kandinsky ImageSR', () => {
  const Q8 = 'kandinsky_imagesr_2_q8';
  const BF16 = 'kandinsky_imagesr_2_bf16';

  /** A photo open in Upscale on a 16 GB Mac, the engine listing the feature. */
  function kandinskySnapshot(
    options: { installed?: boolean; features?: boolean; gpuGb?: number } = {},
  ): AppSnapshot {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
    if (options.features !== false) snapshot.engine!.features.push('image_kandinsky_sr');
    for (const model of snapshot.catalog.photo_models ?? []) {
      model.installed = options.installed ?? false;
    }
    if (options.gpuGb !== undefined) {
      snapshot.capabilities.devices.push({
        id: 'cuda:0',
        type: 'cuda',
        name: 'GPU',
        total_memory: options.gpuGb * 1024 ** 3,
        free_memory: options.gpuGb * 1024 ** 3,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [64, 128],
      });
      snapshot.settings.device_id = 'cuda:0';
    }
    return snapshot;
  }

  async function openUpscalerLibrary(
    user: ReturnType<typeof userEvent.setup>,
  ): Promise<HTMLElement> {
    await openFromUpscalerRow(user);
    return screen.getByRole('dialog', { name: 'Model library' });
  }

  async function takeQ8(user: ReturnType<typeof userEvent.setup>, id = Q8): Promise<void> {
    if (screen.queryByRole('button', { name: 'Change the upscaler' })) {
      await openUpscalerLibrary(user);
    } else {
      await openRestoreModel(user);
    }
    const library = screen.getByRole('dialog', { name: 'Model library' });
    const name = id === Q8 ? /^Kandinsky ImageSR 2\.0 Q8 — Labs/ : /^Kandinsky ImageSR 2\.0 BF16/;
    await user.click(within(library).getByRole('button', { name }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
  }

  const savedSettings = () => api.saveSettings.mock.calls.at(-1)![0] as UiSettings;
  const planLineText = () => document.querySelector('.foot-plan-text')?.textContent?.trim();
  const creativityGroup = () => screen.getByRole('radiogroup', { name: 'Creativity' });
  const creativityStop = (name: string) =>
    within(creativityGroup()).getByRole('radio', { name }) as HTMLButtonElement;

  it('lists both variants under the Generative head of For this job, Q8 first', async () => {
    const user = await mountWith(kandinskySnapshot());
    const library = await openGreen2UpscalerLibrary(user);
    expect(within(library).getByText('Generative · Labs')).toBeTruthy();
    const familyRow = within(library).getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ });
    expect(familyRow.textContent).toContain('MIT · Apache-2.0');
    expect(
      Array.from(familyRow.querySelectorAll('.quant-chip')).map((chip) => chip.textContent?.trim()),
    ).toEqual(['Q8', 'BF16']);
    await user.click(familyRow);
    const quants = within(library).getByRole('list', { name: 'Quantisations' });
    const buttons = within(quants).getAllByRole('button');
    expect(buttons).toHaveLength(2);
    expect(buttons[0].getAttribute('aria-label')).toMatch(/^Compact, Q8, 4\.4 GB/);
    expect(buttons[1].getAttribute('aria-label')).toMatch(/^Full detail, BF16/);
  });

  it('lists no such rows without the engine feature, for a video or for a fix', async () => {
    const user = await mountWith(kandinskySnapshot({ features: false }));
    let library = await openGreen2UpscalerLibrary(user);
    expect(within(library).queryByText('Generative · Labs')).toBeNull();
    expect(within(library).queryByRole('button', { name: /^Kandinsky/ })).toBeNull();
    cleanup();

    const withFeature = kandinskySnapshot();
    withFeature.media = [video('clip', true)];
    withFeature.settings.task = 'video';
    const videoUser = await mountWith(withFeature);
    library = await openGreen2UpscalerLibrary(videoUser);
    expect(within(library).queryByText('Generative · Labs')).toBeNull();
    cleanup();

    const fixing = kandinskySnapshot();
    fixing.settings.fixes = ['noise'];
    fixing.settings.fix_stages = [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }];
    const fixUser = await mountWith(fixing);
    library = await openGreen2FixLibrary(fixUser, 'Noise');
    expect(within(library).queryByText('Generative · Labs')).toBeNull();
  });

  it('takes Q8 for the job: the model line, Creativity, no Quality pressed, the download', async () => {
    const snapshot = kandinskySnapshot();
    snapshot.settings.fixes = ['noise'];
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }];
    const user = await mountWith(snapshot);
    await pickKandinskyQ8(user);
    // On a 16 GB Mac, Q8 is Quick's photo bundle (`usePhotoModelForJob`), so Quick stays pressed.
    expect(savedSettings()).toMatchObject({
      selected_model_id: Q8,
      task: 'upscale',
      quality: 'quick',
      output_scale: 4,
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    expect(await screen.findByText('Kandinsky ImageSR 2.0 Q8')).toBeTruthy();
    expect(screen.getByText(/Invents fine texture · Labs · 4\.4 GB download/)).toBeTruthy();
    expect(await screen.findByText('Creativity')).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Quick/ }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    expect(screen.getByRole('button', { name: /^Best/ }).getAttribute('aria-pressed')).toBe(
      'false',
    );
    expect(
      await screen.findByRole('button', { name: 'Download 4.4 GB, then upscale' }),
    ).toBeTruthy();
    expect(footPlanTitle()).toBe('Noise → Upscale 4×');
  });

  it('shows the Creativity line only for a model that has it', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.selected_model_id = 'span_photo_x4';
    const user = await mountWith(snapshot);
    expect(screen.queryByText('Creativity')).toBeNull();
    await pickKandinskyQ8(user);
    expect(await screen.findByText('Creativity')).toBeTruthy();
    expect(creativityStop('Balanced').getAttribute('aria-checked')).toBe('true');
    expect(creativityStop('Balanced').title).toBe('The release default (4 of 8)');
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    expect(screen.getByText('Creativity')).toBeTruthy();
    cleanup();

    const editing = kandinskySnapshot({ installed: true });
    editing.settings.selected_model_id = Q8;
    editing.settings.quality = 'custom';
    editing.settings.task = 'edit';
    await mountWith(editing);
    expect(screen.queryByText('Creativity')).toBeNull();
  });

  it('runs Same size as Upscale at 1×: Enhance, Restore selected, Content still on', async () => {
    const snapshot = kandinskySnapshot();
    snapshot.settings.fixes = ['noise'];
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }];
    const user = await mountWith(snapshot);
    await pickKandinskyQ8(user);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    expect(savedSettings()).toMatchObject({ output_scale: 1, task: 'upscale' });
    await waitFor(() => expect(footPlanTitle()).toBe('Noise → Enhance'));
    expect(
      await screen.findByRole('button', { name: 'Download 4.4 GB, then restore' }),
    ).toBeTruthy();
    expect(screen.queryByText(/Nothing to run/)).toBeNull();
    // Generative photo models use Method (Faithful / Redraw · AI) in place of Content, and keep it enabled at 1×.
    const method = screen.getByRole('radiogroup', { name: 'Method' });
    const redrawRadio = within(method).getByRole('radio', {
      name: 'Redraw · AI',
    }) as HTMLButtonElement;
    expect(redrawRadio.getAttribute('aria-checked')).toBe('true');
    expect(redrawRadio.disabled).toBe(false);
    expect(
      (within(method).getByRole('radio', { name: 'Faithful' }) as HTMLButtonElement).disabled,
    ).toBe(false);
    await user.click(screen.getByRole('radio', { name: '2×' }));
    expect(savedSettings().output_scale).toBe(2);
    await waitFor(() => expect(footPlanTitle()).toBe('Noise → Upscale 2×'));
  });

  it('starts Same size with Restore selected once the model is installed', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    snapshot.settings.output_scale = 1;
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Restore selected' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({ task: 'upscale', output_scale: 1, model_id: Q8 }),
    );
  });

  it('sends Quick at Same size to Same size`s own task and leaves the fixes ticked', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.fixes = ['noise'];
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }];
    const user = await mountWith(snapshot);
    await pickKandinskyQ8(user);
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    // Quick stays in Redraw · AI now; switching Method back to Faithful leaves Q8 for Same size's own task.
    await user.click(screen.getByRole('button', { name: /^Quick/ }));
    expect(savedSettings()).toMatchObject({ task: 'upscale', selected_model_id: Q8 });
    await user.click(
      within(screen.getByRole('radiogroup', { name: 'Method' })).getByRole('radio', {
        name: 'Faithful',
      }),
    );
    expect(savedSettings().task).toBe('denoise');
    expect(savedSettings().selected_model_id).not.toBe(Q8);
    expect((screen.getByRole('checkbox', { name: 'Noise' }) as HTMLInputElement).checked).toBe(
      true,
    );
    expect(screen.queryByText('Creativity')).toBeNull();
  });

  it('takes Q8 from Same size at the same size, keeping the fix', async () => {
    const snapshot = kandinskySnapshot();
    snapshot.settings.task = 'denoise';
    snapshot.settings.output_scale = 1;
    snapshot.settings.fixes = ['noise'];
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }];
    snapshot.settings.selected_model_id = 'denoise_realplksr_1x';
    const user = await mountWith(snapshot);
    await pickKandinskyQ8(user);
    expect(savedSettings()).toMatchObject({
      task: 'upscale',
      output_scale: 1,
      selected_model_id: Q8,
      fixes: ['noise'],
    });
  });

  it('does not move saved settings of Q8 at 1× to Restore, as it does for an image model', async () => {
    const saved = kandinskySnapshot({ installed: true });
    saved.settings.quality = 'custom';
    saved.settings.selected_model_id = Q8;
    saved.settings.output_scale = 1;
    const user = await mountWith(saved);
    expect(savedSettings === undefined).toBe(false);
    expect(screen.getByRole('radio', { name: 'Same size' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    await waitFor(() => expect(green2PlanLine()).toBe('Enhance'));
    expect(api.saveSettings.mock.calls.every(([settings]) => settings.task !== 'denoise')).toBe(
      true,
    );
    void user;
    cleanup();

    const image1x = kandinskySnapshot({ installed: true });
    image1x.settings.selected_model_id = 'span_photo_x4';
    image1x.settings.output_scale = 1;
    await mountWith(image1x);
    await waitFor(() => expect(api.saveSettings.mock.calls.at(-1)![0].task).toBe('denoise'));
  });

  it('returns from Edit to Upscale with Q8 at Same size', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    snapshot.settings.output_scale = 1;
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Edit' }));
    await user.click(screen.getByRole('button', { name: 'Upscale & restore' }));
    expect(savedSettings()).toMatchObject({ task: 'upscale', output_scale: 1 });
    expect(screen.getByRole('radio', { name: 'Same size' }).getAttribute('aria-checked')).toBe(
      'true',
    );
  });

  it('says why BF16 cannot run on a 16 GB Mac and keeps Start off until Q8 is taken', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = BF16;
    const user = await mountWith(snapshot);
    expect(document.querySelector('.inline-warning')?.textContent?.trim()).toBe(
      'Kandinsky ImageSR 2.0 BF16 needs 24 GB of memory. This Mac has 16 GB.',
    );
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(creativityStop('Balanced').disabled).toBe(true);
    expect(creativityStop('Balanced').getAttribute('aria-checked')).toBe('true');
    const library = await openGreen2UpscalerLibrary(user);
    const quants = within(library).getByRole('list', { name: 'Quantisations' });
    const bf16Btn = within(quants).getByRole('button', {
      name: /^Full detail, BF16, .*, needs 24 GB, too heavy/,
    });
    expect(bf16Btn).toBeTruthy();
    expect(
      (within(library).getByRole('button', { name: 'Use for this job' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    await user.click(within(quants).getByRole('button', { name: /^Compact, Q8/ }));
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() => expect(document.querySelector('.inline-warning')).toBeNull());
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it('says it when the engine lacks the feature but keeps the model line', async () => {
    const snapshot = kandinskySnapshot({ installed: true, features: false });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    await mountWith(snapshot);
    expect(green2UpscalerName()?.textContent?.trim()).toBe('Kandinsky ImageSR 2.0 Q8');
    expect(within(green2Upscale()).getByText(/Invents fine texture · Labs/)).toBeTruthy();
    expect(document.querySelector('.inline-warning')?.textContent?.trim()).toBe(
      'This installation cannot run Kandinsky ImageSR 2.0 Q8. Update LocalSR or choose another model.',
    );
    expect(
      (screen.getByRole('button', { name: 'Upscale selected' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('says on a GPU what it needs and lists the tags by the card`s memory', async () => {
    const user = await mountWith(kandinskySnapshot({ gpuGb: 12 }));
    const library = await openGreen2UpscalerLibrary(user);
    await user.click(within(library).getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ }));
    const quants = within(library).getByRole('list', { name: 'Quantisations' });
    const q8Btn = within(quants).getByRole('button', { name: /^Compact, Q8, .*, needs 10 GB/ });
    expect(q8Btn.getAttribute('aria-label')).not.toContain('too heavy');
    expect(
      within(quants).getByRole('button', {
        name: /^Full detail, BF16, .*, needs 16 GB, too heavy/,
      }),
    ).toBeTruthy();
  });

  it('sends the chosen creativity with the start, in Upscale only', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    const user = await mountWith(snapshot);
    await user.click(creativityStop('Creative'));
    await user.click(screen.getByRole('button', { name: 'Upscale selected' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({ model_id: Q8, primary_params: { creativity: 8 } }),
    );
  });

  it('keeps the saved creativity when an image model is taken and shows no bracket for it', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    snapshot.settings.primary_params = { creativity: 8 };
    const user = await mountWith(snapshot);
    await waitFor(() => expect(green2PlanLine()).toBe('Upscale 4× (Creative)'));
    await useGreen2Upscaler(user, /^SPAN ×4/);
    expect(savedSettings().primary_params).toEqual({ creativity: 8 });
    expect(screen.queryByText('Creativity')).toBeNull();
    await waitFor(() => expect(green2PlanLine()).not.toContain('('));
  });

  it('shows the status of a running job: the step, the model, and no way to change the value', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    snapshot.settings.fixes = ['noise'];
    snapshot.settings.fix_stages = [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }];
    snapshot.jobs = [
      {
        id: 'job-k',
        media_id: 'photo',
        media_kind: 'image',
        status: 'running',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 1,
        model_id: Q8,
      } as unknown as JobRecord,
    ];
    snapshot.runtime.active_job_id = 'job-k';
    await mountWith(snapshot);
    const emitWorker = api.listenForWorker.mock.calls.at(-1)![0] as (
      message: WorkerEnvelope,
    ) => void;
    const emit = (message: WorkerEnvelope) => {
      snapshot.runtime = applyWorkerEnvelope(snapshot, message).runtime;
      api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
      emitWorker(message);
    };
    emit({
      type: 'job_started',
      data: {
        job_id: 'job-k',
        job_steps: [
          {
            kind: 'restore',
            fix: 'noise',
            model_id: 'denoise_realplksr_1x',
            state: 'waiting',
            note: '',
            preview_url: '',
            kept: false,
          },
          {
            kind: 'upscale',
            fix: '',
            model_id: Q8,
            state: 'waiting',
            note: '',
            preview_url: '',
            kept: false,
          },
        ],
      },
    });
    emit({
      type: 'stage_started',
      data: { job_id: 'job-k', stage_index: 1, stage_count: 2, step: 'upscale', model_id: Q8 },
    });
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toContain(
        'Step 2 of 2 · Upscale 4×',
      ),
    );
    expect(document.body.textContent).toContain('Preparing Kandinsky ImageSR 2.0 Q8.');
    expect(creativityStop('Balanced').disabled).toBe(true);
  });

  it('renders the inline segmented Creativity stops and explains faces and lettering in its help tip', async () => {
    const snapshot = kandinskySnapshot({ gpuGb: 16 });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    const user = await mountWith(snapshot);
    const stops = within(creativityGroup()).getAllByRole('radio');
    expect(stops.map((stop) => stop.textContent)).toEqual(['Faithful', 'Balanced', 'Creative']);
    expect(stops.map((stop) => stop.getAttribute('aria-checked'))).toEqual([
      'false',
      'true',
      'false',
    ]);
    await user.click(screen.getByRole('button', { name: 'About Creativity' }));
    const said = screen.getByRole('tooltip').textContent!.replace(/\s+/g, ' ');
    expect(said).toContain('faces are redrawn at every level');
    expect(said).toContain('damaged lettering can change at Creative');
  });

  it('saves a stop directly and updates the plan line', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    const user = await mountWith(snapshot);
    await user.click(creativityStop('Creative'));
    expect(savedSettings().primary_params).toEqual({ creativity: 8 });
    expect(creativityStop('Creative').getAttribute('aria-checked')).toBe('true');
    await waitFor(() => expect(green2PlanLine()).toBe('Upscale 4× (Creative)'));
    await user.click(creativityStop('Faithful'));
    expect(savedSettings().primary_params).toEqual({ creativity: 0 });
    await waitFor(() => expect(green2PlanLine()).toBe('Upscale 4× (Faithful)'));
    await user.click(creativityStop('Balanced'));
    await waitFor(() => expect(green2PlanLine()).toBe('Upscale 4×'));
  });

  it('names the model, its creativity and Labs in the Plan sheet, without Tile, Halo and Precision', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    const user = await mountWith(snapshot);
    const sheet = await openAdvancedSettings(user);
    const row = within(sheet)
      .getByText('Kandinsky ImageSR 2.0 Q8')
      .closest('.plan-row') as HTMLElement;
    expect(within(row).getByText('Upscale 4×')).toBeTruthy();
    expect(row.textContent).toContain('Creativity Balanced · Labs');
    expect(within(sheet).queryByLabelText('Tile')).toBeNull();
    expect(within(sheet).queryByLabelText('Halo')).toBeNull();
    expect(within(sheet).queryByLabelText('Precision')).toBeNull();
    expect(within(sheet).queryByRole('checkbox', { name: /Safe memory/ })).toBeNull();
  });

  it('saves a recipe with its creativity and brings it back', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    snapshot.settings.primary_params = { creativity: 8 };
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Lively');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    const recipe = api.saveRecipe.mock.calls[0][0];
    expect(recipe.model_id).toBe(Q8);
    expect(recipe.stages?.at(-1)).toMatchObject({ kind: 'upscale', params: { creativity: 8 } });
  });

  it('opens the patch with the model`s chip from See it on this photo', async () => {
    const snapshot = kandinskySnapshot({ installed: true });
    snapshot.settings.quality = 'custom';
    snapshot.settings.selected_model_id = Q8;
    snapshot.engine!.features.push('patch_preview');
    snapshot.settings.preview_patch_shown = false;
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('button', { name: 'See it on this photo' }));
    await waitFor(() =>
      expect(api.setPreference).toHaveBeenCalledWith('preview_patch_shown', true),
    );
  });
});

describe('Finish list', () => {
  const FINISH_FEATURES = ['image_dehalo', 'image_sharpen'];
  const finish = () => screen.queryByRole('group', { name: 'Finish' });
  const finishHead = () => document.getElementById('finish-label');

  it('sits in the Result block under Size and carries the rows of the engine', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features.push(...FINISH_FEATURES);
    const user = await mountWith(snapshot);
    const detailSection = screen.getByRole('region', { name: 'Detail and look' });
    expect(within(detailSection).getByText('Detail & look')).toBeTruthy();
    const size = within(green2Upscale()).getByRole('radiogroup', { name: 'Size' });
    expect(
      size.compareDocumentPosition(finishHead()!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const detailGroup = screen.getByRole('group', { name: 'Detail & look' });
    await user.click(within(detailGroup).getByRole('checkbox', { name: 'Natural sharpen' }));
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [{ step: 'sharpen', params: { strength: 0.5 } }] }),
      ),
    );
    expect(
      (
        await within(detailGroup).findByRole('button', { name: /^Natural sharpen options/ })
      ).textContent?.trim(),
    ).toBe('Medium');
  });

  it('is absent without the features, in Edit and with a temporal video model', async () => {
    const detailGroup = () => screen.queryByRole('group', { name: 'Detail & look' });
    const none = readySnapshot([image('photo', true)]);
    await mountWith(none);
    expect(finishHead()).toBeNull();
    expect(detailGroup()).toBeNull();
    cleanup();

    const edit = editSnapshot(36);
    edit.engine!.features.push(...FINISH_FEATURES);
    edit.settings.task = 'edit';
    await mountWith(edit);
    expect(finishHead()).toBeNull();
    expect(detailGroup()).toBeNull();
    cleanup();

    const temporal = readySnapshot([video('clip', true)]);
    temporal.engine!.features.push(...FINISH_FEATURES);
    await mountWith(temporal);
    expect(detailGroup()).toBeTruthy();
    cleanup();
    const seedvr = readySnapshot([video('clip', true)]);
    seedvr.engine!.features.push(...FINISH_FEATURES);
    seedvr.settings.selected_video_model_id = 'seedvr2_3b';
    seedvr.settings.quality = 'custom';
    await mountWith(seedvr);
    expect(finishHead()).toBeNull();
    expect(detailGroup()).toBeNull();
  });

  it('is off for Dehalo and Natural sharpen while HDR is preserved, with the reason', async () => {
    const snapshot = readySnapshot([{ ...video('hdr', true), hdr_format: 'HLG' as const }]);
    snapshot.engine!.features.push(...FINISH_FEATURES);
    Object.assign(snapshot.settings, {
      task: 'video',
      selected_model_id: 'hat_s_x4',
      selected_video_model_id: 'frame_by_frame',
      video_hdr_mode: 'preserve',
      step_stages: [{ step: 'dehalo', params: { strength: 1 } }],
    });
    await mountWith(snapshot);
    const box = within(screen.getByRole('group', { name: 'Detail & look' })).getByRole('checkbox', {
      name: 'Dehalo',
    }) as HTMLInputElement;
    expect(box.disabled).toBe(true);
    expect(box.checked).toBe(false);
    expect(box.closest('.fix-row')?.getAttribute('title')).toBe(
      'Not available while HDR is preserved.',
    );
  });

  it('the arrow keys move between the stops of a ticked row', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.engine!.features.push(...FINISH_FEATURES);
    snapshot.settings.step_stages = [{ step: 'sharpen', params: { strength: 0.5 } }];
    const user = await mountWith(snapshot);
    await user.click(await screen.findByRole('button', { name: /^Natural sharpen options/ }));
    const medium = screen.getByRole('radio', { name: 'Medium' });
    medium.focus();
    await user.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'Full' }));
    await user.keyboard('{ArrowLeft}{ArrowLeft}');
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'Light' }));
  });
});

describe('Finish list: Text', () => {
  const textBox = () => screen.getByRole('checkbox', { name: 'Text' }) as HTMLInputElement;
  const reason = 'Needs an enlargement: at Same size the text is not redrawn.';

  async function open(settings: Partial<UiSettings> = {}) {
    const snapshot = readySnapshot([{ ...image('photo', true), width: 2000, height: 1000 }]);
    snapshot.engine!.features.push('image_text', 'image_dehalo');
    Object.assign(snapshot.settings, { task: 'upscale', output_scale: 4 }, settings);
    const user = await mountWith(snapshot);
    return user;
  }

  it('is enabled with an enlargement and disabled at Same size', async () => {
    const user = await open();
    expect(textBox().disabled).toBe(false);
    await user.click(textBox());
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({ step_stages: [{ step: 'text' }] }),
      ),
    );
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    // Ticked and disabled: it stays ticked and can be unticked.
    await waitFor(() => expect(textBox().closest('.fix-row')?.getAttribute('title')).toBe(reason));
    expect(textBox().checked).toBe(true);
    expect(textBox().disabled).toBe(false);
  });

  it('is disabled with no enlargement chosen', async () => {
    await open({ output_scale: 1 });
    expect(textBox().disabled).toBe(true);
    expect(textBox().closest('.fix-row')?.getAttribute('title')).toBe(reason);
  });

  it('is disabled for a size that only resizes the photo, and enabled for one that enlarges', async () => {
    await open({ target_size: { kind: 'long_edge', pixels: 2050 } });
    expect(textBox().disabled).toBe(true);
    cleanup();
    await open({ target_size: { kind: 'long_edge', pixels: 6000 } });
    expect(textBox().disabled).toBe(false);
  });

  it('counts missing step detectors in the footer total and downloads them on start', async () => {
    const user = await open();
    await user.click(textBox());
    const start = await screen.findByRole('button', { name: 'Download 5 MB, then upscale' });
    expect(start).toBeTruthy();
    await user.click(start);
    await waitFor(() =>
      expect(api.downloadModel).toHaveBeenCalledWith('ppocrv4_text_detector', false),
    );
  });
});

describe('Custom size', () => {
  const custom = () => screen.queryByRole('radio', { name: 'Custom' });
  const head = () =>
    document.querySelector('[aria-label="Upscale"] .panel-head-value')?.textContent?.trim();
  const photoSnapshot = () =>
    readySnapshot([{ ...image('photo', true), width: 1600, height: 1067 }]);
  const lastTarget = () =>
    (api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings | undefined)?.target_size;

  it('is offered for a photo in Upscale and not for a video, Restore or Edit', async () => {
    await mountWith(photoSnapshot());
    expect(custom()).toBeTruthy();
    expect(custom()!.getAttribute('title')).toBe('An exact size in pixels, or a print size');
    expect(custom()!.getAttribute('aria-checked')).toBe('false');
    cleanup();

    const restore = photoSnapshot();
    restore.settings.task = 'denoise';
    restore.settings.output_scale = 1;
    await mountWith(restore);
    expect(custom()).toBeNull();
    cleanup();

    await mountWith(readySnapshot([video('clip', true)]));
    expect(custom()).toBeNull();
    cleanup();

    const edit = editSnapshot(36);
    edit.settings.task = 'edit';
    await mountWith(edit);
    expect(custom()).toBeNull();
  });

  it('the first press stores the long edge the head shows and opens the popover on the number', async () => {
    const user = await mountWith(photoSnapshot());
    expect(head()).toBe('1600×1067 → 6400 × 4268');
    await user.click(custom()!);
    await waitFor(() => expect(lastTarget()).toEqual({ kind: 'long_edge', pixels: 6400 }));
    const popover = await screen.findByRole('group', { name: 'Size' });
    const number = within(popover).getByRole('textbox', { name: 'Long edge' }) as HTMLInputElement;
    expect(number.value).toBe('6400');
    await waitFor(() => expect(document.activeElement).toBe(number));
    expect(custom()!.getAttribute('aria-checked')).toBe('true');
    // The head now reads the photo's own result.
    expect(head()).toBe('1600×1067 → 6400 × 4268');
    // No segment of the factors is pressed any more.
    for (const name of ['2×', '3×', '4×']) {
      expect(screen.getByRole('radio', { name }).getAttribute('aria-checked')).toBe('false');
    }
    // Pressing it again opens and closes the popover; the size stays.
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group', { name: 'Size' })).toBeNull();
    await user.click(custom()!);
    expect(await screen.findByRole('group', { name: 'Size' })).toBeTruthy();
    expect(lastTarget()).toEqual({ kind: 'long_edge', pixels: 6400 });
  });

  it('2× afterwards clears the target and keeps the scale of the choice', async () => {
    const user = await mountWith(photoSnapshot());
    await user.click(custom()!);
    await screen.findByRole('group', { name: 'Size' });
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('radio', { name: '2×' }));
    await waitFor(() => expect(lastTarget()).toBeNull());
    expect((api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings).output_scale).toBe(2);
    expect(screen.getByRole('radio', { name: '2×' }).getAttribute('aria-checked')).toBe('true');
    expect(custom()!.getAttribute('aria-checked')).toBe('false');
    expect(head()).toBe('1600×1067 → 3200 × 2134');
  });

  it('Same size after Custom clears the target and Custom goes with Restore', async () => {
    const user = await mountWith(photoSnapshot());
    await user.click(custom()!);
    await screen.findByRole('group', { name: 'Size' });
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('radio', { name: 'Same size' }));
    await waitFor(() => expect(lastTarget()).toBeNull());
    expect(custom()).toBeNull();
  });

  it('the head reads 3000 × 2000 for one photo and 3000 px for none', async () => {
    const one = readySnapshot([{ ...image('photo', true), width: 6000, height: 4000 }]);
    one.settings.target_size = { kind: 'long_edge', pixels: 3000 };
    await mountWith(one);
    expect(head()).toBe('6000×4000 → 3000 × 2000');
    cleanup();
    const none = readySnapshot([]);
    none.settings.task = 'upscale';
    none.settings.target_size = { kind: 'long_edge', pixels: 3000 };
    await mountWith(none);
    expect(head()).toBe('3000 px');
  });

  it('the head reads the setting for several photos', async () => {
    const several = readySnapshot([
      { ...image('a', true), width: 6000, height: 4000 },
      { ...image('b'), width: 1000, height: 1000 },
    ]);
    several.settings.batch_mode = true;
    several.settings.target_size = { kind: 'print', width: 20, height: 30, unit: 'cm', ppi: 300 };
    await mountWith(several);
    expect(head()).toBe('6000×4000 → 20 × 30 cm at 300 PPI');
  });

  it('the Size tip describes Custom for a photo and not for a video', async () => {
    const user = await mountWith(photoSnapshot());
    await user.click(screen.getByRole('button', { name: 'About Size' }));
    expect(
      screen
        .getAllByRole('tooltip')
        .map((tip) => tip.textContent)
        .join(' '),
    ).toContain(
      'Custom sets an exact pixel edge or a print sheet size with PPI, fitting the photo without cropping.',
    );
    cleanup();
    const videoUser = await mountWith(readySnapshot([video('clip', true)]));
    await videoUser.click(screen.getByRole('button', { name: 'About Size' }));
    expect(
      screen
        .getAllByRole('tooltip')
        .map((tip) => tip.textContent)
        .join(' '),
    ).not.toContain('Custom sets an exact pixel edge');
  });

  it('saves a recipe with its target size and matches right away', async () => {
    const snapshot = photoSnapshot();
    const print = { kind: 'print' as const, width: 20, height: 30, unit: 'cm' as const, ppi: 300 };
    snapshot.settings.task = 'upscale';
    snapshot.settings.target_size = print;
    const user = await mountWith(snapshot);
    api.saveRecipe.mockImplementationOnce(async (recipe: Recipe) => {
      api.refreshSnapshot.mockResolvedValue({
        ...structuredClone(snapshot),
        recipes: [recipe],
      });
    });
    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    await user.type(screen.getByRole('textbox', { name: 'Recipe name' }), 'Print 20x30');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.saveRecipe).toHaveBeenCalledTimes(1));
    const saved = api.saveRecipe.mock.calls[0][0] as Recipe;
    expect(saved.target_size).toEqual(print);
    if (!screen.queryByRole('group', { name: 'Recipes' })) {
      await user.click(screen.getByRole('button', { name: 'Recipes' }));
    }
    const row = await screen.findByRole('button', { name: /^Print 20x30/ });
    expect(row.getAttribute('aria-pressed')).toBe('true');
  });
});

describe('Format limits', () => {
  const warning = () =>
    Array.from(document.querySelectorAll('.panel-foot .inline-warning')).map((el) =>
      el.textContent?.trim(),
    );
  const limit =
    '4× makes this photo 24000 px wide. A WebP image holds at most 16383 pixels on a side.';

  function bigPhoto(format: UiSettings['output_format']) {
    const snapshot = readySnapshot([{ ...image('photo', true), width: 6000, height: 4000 }]);
    Object.assign(snapshot.settings, { task: 'upscale', output_scale: 4, output_format: format });
    return snapshot;
  }

  it('4× of a 6000 px photo with WebP shows the foot line', async () => {
    await mountWith(bigPhoto('webp'));
    expect(warning()).toContain(limit);
  });

  it('shows none with PNG, or at 2×', async () => {
    await mountWith(bigPhoto('png'));
    expect(warning()).not.toContain(limit);
    cleanup();
    const user = await mountWith(bigPhoto('webp'));
    expect(warning()).toContain(limit);
    await user.click(screen.getByRole('radio', { name: '2×' }));
    await waitFor(() => expect(warning().join(' ')).not.toContain('WebP image holds'));
  });

  it('disables Start when the photo exceeds WebP at 4×, while a fitting photo in a batch keeps Only this one enabled', async () => {
    await mountWith(bigPhoto('webp'));
    expect(warning()).toContain(limit);
    const start = document.querySelector(
      '.status-actions button.primary.start',
    ) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    expect(start.title).toContain('16383');
    cleanup();
    const batch = readySnapshot([
      { ...image('small', true), width: 1000, height: 1000 },
      { ...image('big', false), width: 6000, height: 4000 },
    ]);
    Object.assign(batch.settings, { task: 'upscale', output_scale: 4, output_format: 'webp' });
    await mountWith(batch);
    const one = (await screen.findByRole('button', { name: 'Only this one' })) as HTMLButtonElement;
    const all = (await screen.findByRole('button', { name: 'Upscale all 2' })) as HTMLButtonElement;
    await waitFor(() => expect(one.disabled).toBe(false));
    expect(all.disabled).toBe(true);
    expect(all.title).toContain('16383');
  });

  it('WebP is disabled in the Format list of the Output sheet and reads up to 16383 px', async () => {
    const user = await mountWith(bigPhoto('png'));
    const sheet = await openOutputSheet(user);
    const webp = Array.from(
      (within(sheet).getByLabelText('Format') as HTMLSelectElement).options,
    ).find((option) => option.value === 'webp')!;
    expect(webp.disabled).toBe(true);
    expect(webp.textContent).toBe('WebP · up to 16383 px');
  });
});

describe('Bit depth', () => {
  const lock = 'Not available with 10-bit output.';

  function clip(extra: Partial<UiSettings> = {}) {
    const snapshot = readySnapshot([{ ...video('clip', true), width: 1920, height: 1080 }]);
    snapshot.engine!.features.push('video_high_depth_sdr');
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'hat_s_x4',
      output_scale: 2,
      video_interpolation: 'off',
      ...extra,
    });
    return snapshot;
  }
  const last = () => api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings;

  it('10-bit writes video_bit_depth 10, locks the three rows and joins the Output line', async () => {
    const user = await mountWith(clip());
    const sheet = await openOutputSheet(user);
    await user.click(within(sheet).getByRole('radio', { name: '10-bit' }));
    await waitFor(() => expect(last().video_bit_depth).toBe(10));
    // De-flicker and Colour are off with it.
    for (const name of ['De-flicker', 'Colour']) {
      const box = screen.getByRole('checkbox', { name }) as HTMLInputElement;
      await waitFor(() => expect(box.disabled, name).toBe(true));
      expect(box.closest('.fix-row')?.getAttribute('title'), name).toBe(lock);
    }
    // So are the Frames choices that add frames.
    const frames = screen.getByRole('combobox', { name: 'Frames' }) as HTMLSelectElement;
    expect(frames.getAttribute('title')).toBe(lock);
    const add = Array.from(frames.options).filter((option) => option.value !== 'off');
    expect(add.length).toBeGreaterThan(0);
    expect(add.every((option) => option.disabled)).toBe(true);
    expect(frames.options[0].disabled).toBe(false);
    expect(document.querySelector('.foot-output')?.textContent).toContain('10-bit');
  });

  it('choosing H.264 afterwards writes 8 in the same update', async () => {
    const user = await mountWith(clip({ video_bit_depth: 10, video_codec: 'hevc' }));
    const sheet = await openOutputSheet(user);
    await user.selectOptions(within(sheet).getByLabelText('Video format'), 'h264');
    await waitFor(() => expect(last().video_codec).toBe('h264'));
    expect(last().video_bit_depth).toBe(8);
    expect(
      (within(sheet).getByRole('radio', { name: '10-bit' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('De-flicker on disables 10-bit with the reason', async () => {
    const user = await mountWith(clip({ deflicker: true }));
    const sheet = await openOutputSheet(user);
    const ten = within(sheet).getByRole('radio', { name: '10-bit' }) as HTMLButtonElement;
    expect(ten.disabled).toBe(true);
    expect(ten.getAttribute('title')).toBe(
      'Turn off De-flicker first: it works on 8-bit pictures.',
    );
  });

  it('is not there without the engine feature', async () => {
    const snapshot = clip();
    snapshot.engine!.features = snapshot.engine!.features.filter(
      (feature) => feature !== 'video_high_depth_sdr',
    );
    const user = await mountWith(snapshot);
    const sheet = await openOutputSheet(user);
    expect(within(sheet).queryByRole('radiogroup', { name: 'Bit depth' })).toBeNull();
  });
});

describe('SDR to HDR', () => {
  function sdrClip(extra: Partial<UiSettings> = {}) {
    const snapshot = readySnapshot([{ ...video('clip', true), width: 1920, height: 1080 }]);
    snapshot.engine!.features.push('video_sdr_to_hdr', 'video_high_depth_sdr');
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'hat_s_x4',
      output_scale: 2,
      video_interpolation: 'off',
      video_codec: 'h264',
      ...extra,
    });
    return snapshot;
  }
  const last = () => api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings;

  it('HDR10 moves H.264 to Automatic, shows 10-bit fixed, the strength row and the plan line', async () => {
    const user = await mountWith(sdrClip());
    const sheet = await openOutputSheet(user);
    await user.selectOptions(within(sheet).getByLabelText('Colour output'), 'pq');
    await waitFor(() => expect(last().video_codec).toBe('auto'));
    expect(last().video_container).toBe('mp4');
    expect(last().step_stages).toEqual([
      { step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } },
    ]);
    expect(
      (within(sheet).getByRole('radio', { name: '8-bit' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(within(sheet).getByRole('radio', { name: '10-bit' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    expect(within(sheet).getByLabelText('HDR strength')).toBeTruthy();
    expect(document.querySelector('.foot-output')?.textContent).toContain('HDR10');
    await waitFor(() => expect(green2PlanLine()).toMatch(/SDR to HDR$/));
    // SDR takes it all off again.
    await user.selectOptions(within(sheet).getByLabelText('Colour output'), 'sdr');
    await waitFor(() => expect(last().step_stages).toEqual([]));
    expect(within(sheet).queryByLabelText('HDR strength')).toBeNull();
  });

  it('an HDR source keeps Convert to SDR and Preserve, and no SDR to HDR', async () => {
    const snapshot = sdrClip();
    snapshot.media = [
      { ...snapshot.media[0], hdr_format: 'HLG' as const, width: 1920, height: 1080 },
    ];
    const user = await mountWith(snapshot);
    const sheet = await openOutputSheet(user);
    const options = Array.from(
      (within(sheet).getByLabelText('Colour output') as HTMLSelectElement).options,
    ).map((option) => option.textContent);
    expect(options[1]).toBe('Convert to SDR · 8-bit H.264');
    expect(options).toHaveLength(2);
  });
});

describe('Image sequence as a video', () => {
  const SEQUENCE_FEATURE = 'video_sequence_input';
  function sequenceSnapshot(extra: Partial<MediaItem> = {}, features = true): AppSnapshot {
    const snapshot = readySnapshot([
      { ...video('seq', true), name: 'frames', fps: 24, image_sequence: true, ...extra },
    ]);
    if (features) snapshot.engine!.features.push(SEQUENCE_FEATURE);
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'hat_s_x4',
      output_scale: 2,
    });
    return snapshot;
  }
  const rate = () =>
    screen.queryByRole('combobox', { name: 'Source rate' }) as HTMLSelectElement | null;

  it('the row is shown only for an image sequence, in Your video', async () => {
    await mountWith(sequenceSnapshot());
    const row = rate()!;
    expect(row).toBeTruthy();
    expect(row.closest('section')?.getAttribute('aria-label')).toBe('Upscale');
    expect(row.selectedOptions[0].textContent).toBe('From the sequence · 24 fps');
    expect(document.getElementById('help-source-rate')?.textContent).toBe(
      'Playback rate of the numbered frames, read from sequence.json or 24 fps without one, where you can pick another rate if you know how the sequence was made.',
    );
    cleanup();
    await mountWith(readySnapshot([video('clip', true)]));
    expect(rate()).toBeNull();
  });

  it('From the sequence sends null, and 25 sends 25', async () => {
    const user = await mountWith(sequenceSnapshot({ sequence_fps: 30 }));
    expect(rate()!.selectedOptions[0].textContent).toBe('30 fps');
    await user.selectOptions(rate()!, 'From the sequence');
    await waitFor(() => expect(api.setImageSequenceFps).toHaveBeenLastCalledWith('seq', null));
    await user.selectOptions(rate()!, '25 fps');
    await waitFor(() => expect(api.setImageSequenceFps).toHaveBeenLastCalledWith('seq', 25));
  });

  it('a stored 18 fps is listed', async () => {
    await mountWith(sequenceSnapshot({ sequence_fps: 18, fps: 18 }));
    expect(rate()!.selectedOptions[0].textContent).toBe('18 fps');
  });

  it('is locked while a job runs', async () => {
    const snapshot = sequenceSnapshot();
    snapshot.runtime.active_job_id = 'running';
    await mountWith(snapshot);
    expect(rate()!.closest('fieldset')?.disabled).toBe(true);
  });

  it('the menu entries call the command with false and true', async () => {
    await mountWith(sequenceSnapshot());
    await chooseMenuItem('file.open-sequence-folder');
    await waitFor(() => expect(api.importImageSequence).toHaveBeenLastCalledWith(false));
    await chooseMenuItem('file.open-sequence-frame');
    await waitFor(() => expect(api.importImageSequence).toHaveBeenLastCalledWith(true));
    expect(api.importImageSequence).toHaveBeenCalledTimes(2);
  });

  it('an engine that cannot open a sequence says so and calls nothing', async () => {
    await mountWith(sequenceSnapshot({}, false));
    await chooseMenuItem('file.open-sequence-folder');
    const dialog = await screen.findByRole('dialog');
    expect(
      within(dialog).getByText(/This engine cannot open image sequences\. Update LocalSR\./),
    ).toBeTruthy();
    expect(api.importImageSequence).not.toHaveBeenCalled();
  });

  it('a refusal of the host is shown as it comes', async () => {
    api.importImageSequence.mockRejectedValueOnce(
      'Wait for the current queue to finish or cancel it before changing media.',
    );
    await mountWith(sequenceSnapshot());
    await chooseMenuItem('file.open-sequence-frame');
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Could not open the image sequence')).toBeTruthy();
    expect(within(dialog).getByText(/Wait for the current queue to finish/)).toBeTruthy();
  });
});

describe('Remove objects', () => {
  const FEATURES = ['image_remove_objects', 'image_repair', 'stage_params_and_masks'];
  function objectsSnapshot(extra: Partial<MediaItem> = {}, features = FEATURES): AppSnapshot {
    const snapshot = readySnapshot([{ ...image('photo', true), ...extra }]);
    snapshot.engine!.features.push(...features);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
    });
    return snapshot;
  }
  const tickedRemove = (snapshot: AppSnapshot): AppSnapshot => {
    snapshot.settings.step_stages = [{ step: 'remove', params: { remove_method: 'auto' } }];
    return snapshot;
  };
  const fixGroup = () => screen.getByRole('group', { name: 'Fix' });
  const box = () =>
    screen.queryByRole('checkbox', { name: 'Remove objects' }) as HTMLInputElement | null;
  const value = () => document.querySelector<HTMLButtonElement>('.fix-value[data-paints="remove"]');
  const toolbar = () => screen.queryByRole('toolbar', { name: 'Remove objects' });
  const foot = () => document.querySelector('.panel-foot') as HTMLElement;

  it('the row is offered for a photo with the feature, behind More fixes until ticked', async () => {
    await mountWith(objectsSnapshot());
    const cleanUp = screen.getByRole('group', { name: 'Clean up' });
    expect(box()).toBeTruthy();
    const names = Array.from(cleanUp.querySelectorAll('.fix-name')).map((el) => el.textContent);
    expect(names.indexOf('Remove objects')).toBeLessThan(names.indexOf('Dust & scratches'));
    expect(box()!.closest('.fix-row')!.getAttribute('title')).toBe(
      'Takes out what you paint over, such as a person, a sign or a cable, and fills the place from its surroundings.',
    );
    expect(box()!.closest('.fix-row')!.querySelector('.fix-tag')).toBeNull();
  });

  it('is not there without the feature, for a video or in Edit', async () => {
    await mountWith(objectsSnapshot({}, ['image_repair', 'stage_params_and_masks']));
    expect(box()).toBeNull();
    cleanup();
    const clip = objectsSnapshot();
    clip.media = [video('clip', true)];
    clip.settings.task = 'video';
    await mountWith(clip);
    expect(box()).toBeNull();
  });

  it('ticking stores remove_method auto and opens painting on a photo without paint', async () => {
    const user = await mountWith(objectsSnapshot());
    await user.click(box()!);
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'remove', params: { remove_method: 'auto' } }],
        }),
      ),
    );
    await waitFor(() => expect(toolbar()).toBeTruthy());
    expect(api.getStepStrokes).toHaveBeenCalledWith('photo', 'remove');
    expect(api.getStepStrokes).not.toHaveBeenCalledWith('photo', 'repair');
    expect(value()!.textContent?.trim()).toBe('Paint…');
    expect(value()!.title).toBe('Paint over what should go');
    expect(
      within(toolbar()!).getByRole('combobox', { name: 'How the place is filled' }),
    ).toBeTruthy();
    expect(document.getElementById('help-remove-objects')?.textContent).toContain(
      'Paint slightly past the edge of what should go',
    );
  });

  it('the value reads Paint…, 1 area and 3 areas from remove_marks', async () => {
    await mountWith(tickedRemove(objectsSnapshot()));
    expect(value()!.textContent?.trim()).toBe('Paint…');
    cleanup();
    await mountWith(tickedRemove(objectsSnapshot({ remove_marks: 1, remove_rev: 1 })));
    expect(value()!.textContent?.trim()).toBe('1 area');
    cleanup();
    const user = await mountWith(tickedRemove(objectsSnapshot({ remove_marks: 3, remove_rev: 1 })));
    expect(value()!.textContent?.trim()).toBe('3 areas');
    expect(value()!.title).toBe('3 areas on this photo. Click to change them.');
    expect(toolbar()).toBeNull();
    await user.click(value()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
  });

  it('the Fill list writes the method', async () => {
    const snapshot = tickedRemove(
      objectsSnapshot({ remove_marks: 1, remove_rev: 1 }, [
        ...FEATURES,
        'image_remove_objects_model',
      ]),
    );
    const user = await mountWith(snapshot);
    await user.click(value()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    const list = within(toolbar()!).getByRole('combobox', {
      name: 'How the place is filled',
    }) as HTMLSelectElement;
    expect(list.value).toBe('auto');
    await user.selectOptions(list, 'Classic');
    await waitFor(() =>
      expect(api.saveSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step_stages: [{ step: 'remove', params: { remove_method: 'classic' } }],
        }),
      ),
    );
  });

  it('Generative is disabled without a fill model and MI-GAN without the engine feature, with their reasons', async () => {
    const snapshot = tickedRemove(
      objectsSnapshot({ remove_marks: 1, remove_rev: 1 }, [
        ...FEATURES,
        'image_remove_objects_generative',
      ]),
    );
    const user = await mountWith(snapshot);
    await user.click(value()!);
    const list = (await within(
      await screen.findByRole('toolbar', { name: 'Remove objects' }),
    ).findByRole('combobox', { name: 'How the place is filled' })) as HTMLSelectElement;
    const option = (label: string) =>
      Array.from(list.options).find((entry) => entry.textContent === label)!;
    expect(option('Generative').disabled).toBe(true);
    expect(option('Generative').title).toBe('Needs a fill model from the library.');
    expect(option('MI-GAN').disabled).toBe(true);
    expect(option('MI-GAN').title).toBe('Not available in this engine.');
    expect(option('Classic').disabled).toBe(false);
  });

  it('the plan has the step only for a photo with paint', async () => {
    await mountWith(tickedRemove(objectsSnapshot()));
    await waitFor(() => expect(green2PlanLine()).toContain('Upscale'));
    expect(green2PlanLine()).not.toContain('Remove objects');
    cleanup();
    await mountWith(tickedRemove(objectsSnapshot({ remove_marks: 1, remove_rev: 1 })));
    await waitFor(() => expect(green2PlanLine()).toContain('Remove objects'));
  });

  it('painting another target keeps the first one’s paint apart and loads its own strokes', async () => {
    const snapshot = objectsSnapshot({ repair_marks: 1, remove_marks: 2 });
    snapshot.settings.step_stages = [
      { step: 'repair' },
      { step: 'remove', params: { remove_method: 'auto' } },
    ];
    const user = await mountWith(snapshot);
    await user.click(
      document.querySelector<HTMLButtonElement>('.fix-value[data-paints="repair"]')!,
    );
    await waitFor(() =>
      expect(screen.getByRole('toolbar', { name: 'Dust & scratches' })).toBeTruthy(),
    );
    expect(api.getStepStrokes).toHaveBeenCalledWith('photo', 'repair');
    await user.click(value()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    expect(screen.queryByRole('toolbar', { name: 'Dust & scratches' })).toBeNull();
    expect(api.getStepStrokes).toHaveBeenCalledWith('photo', 'remove');
    // One target at a time: nothing of Remove objects went to Dust & scratches.
    expect(api.setStepStrokes).not.toHaveBeenCalled();
  });

  it('the button is absent without patch_remove and for other targets', async () => {
    const snapshot = tickedRemove(
      objectsSnapshot({ remove_marks: 1 }, [...FEATURES, 'patch_preview']),
    );
    const user = await mountWith(snapshot);
    await user.click(value()!);
    const bar = await screen.findByRole('toolbar', { name: 'Remove objects' });
    expect(within(bar).queryByRole('button', { name: 'Preview' })).toBeNull();
    cleanup();

    const withRemove = tickedRemove(
      objectsSnapshot({ repair_marks: 1, remove_marks: 1 }, [
        ...FEATURES,
        'patch_preview',
        'patch_remove',
      ]),
    );
    withRemove.settings.step_stages!.push({ step: 'repair' });
    const user2 = await mountWith(withRemove);
    await user2.click(
      document.querySelector<HTMLButtonElement>('.fix-value[data-paints="repair"]')!,
    );
    const repairBar = await screen.findByRole('toolbar', { name: 'Dust & scratches' });
    expect(within(repairBar).queryByRole('button', { name: 'Preview' })).toBeNull();
  });

  it('pressing Preview saves the strokes before painting ends and opens the preview on the paint', async () => {
    const events: string[] = [];
    const strokes: RepairStroke[] = [{ mode: 'paint', size: 40, points: [400, 300, 600, 500] }];
    api.getStepStrokes.mockImplementation(async (_id: string, step: string) =>
      step === 'remove' ? strokes : [],
    );
    api.setStepStrokes.mockImplementation(async () => {
      events.push('save');
    });
    api.requestPatchPreview.mockImplementation(async () => {
      events.push('patch');
    });
    const snapshot = tickedRemove(
      objectsSnapshot({ remove_marks: 1, remove_rev: 1, width: 1600, height: 1200 }, [
        ...FEATURES,
        'patch_preview',
        'patch_remove',
      ]),
    );
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const user = await mountWith(snapshot);
    const picture = await waitFor(() => {
      const element = document.querySelector<HTMLImageElement>('.source-image');
      expect(element).toBeTruthy();
      return element!;
    });
    Object.defineProperty(picture, 'naturalWidth', { value: 1600, configurable: true });
    Object.defineProperty(picture, 'naturalHeight', { value: 1200, configurable: true });
    await fireEvent.load(picture);
    await user.click(value()!);
    const bar = await screen.findByRole('toolbar', { name: 'Remove objects' });
    const preview = within(bar).getByRole('button', { name: 'Preview' }) as HTMLButtonElement;
    expect(preview.disabled).toBe(false);
    await user.click(preview);
    await waitFor(() => expect(toolbar()).toBeNull());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
    expect(events[0]).toBe('save');
    expect(events).toContain('patch');
    expect(events.indexOf('save')).toBeLessThan(events.indexOf('patch'));
    const handle = await screen.findByRole('button', {
      name: 'Drag handle to move preview square',
    });
    await waitFor(() => expect(document.activeElement).toBe(handle));
    const req = api.requestPatchPreview.mock.calls.at(-1)![0] as {
      region: { x: number; y: number; width: number; height: number };
    };
    // Centred on (500, 400): x = round((500 - 192)/16)*16 = 304, y = round((400 - 192)/16)*16 = 208.
    expect(req.region).toEqual({ x: 304, y: 208, width: 384, height: 384 });
  });
});

describe('The area of a step', () => {
  const FEATURES = ['stage_params_and_masks', 'image_dehalo'];
  function areaSnapshot(extra: Partial<MediaItem> = {}, features = [...FEATURES, 'step_areas']) {
    const snapshot = readySnapshot([{ ...image('photo', true), ...extra }]);
    snapshot.engine!.features.push(...features);
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    });
    return snapshot;
  }
  const noiseValue = () =>
    document.querySelector<HTMLButtonElement>('.fix-row[data-step="noise"] .fix-value')!;
  const toolbar = () => screen.queryByRole('toolbar', { name: 'Noise: area' });

  it('the line is absent without the host feature', async () => {
    const user = await mountWith(areaSnapshot({}, FEATURES));
    await user.click(noiseValue());
    expect(screen.queryByText('Area')).toBeNull();
  });

  it('Paint… opens painting named after the row, with the step’s own strokes', async () => {
    const user = await mountWith(areaSnapshot());
    const tray = await openGreen2FixTray(user, 'Noise');
    expect(within(tray).getByText('Whole photo')).toBeTruthy();
    await user.click(within(tray).getByRole('button', { name: 'Paint mask…' }));
    await waitFor(() => expect(toolbar()).toBeTruthy());
    expect(api.getStepStrokes).toHaveBeenCalledWith('photo', 'noise');
    expect(api.getStepStrokes).not.toHaveBeenCalledWith('photo', 'repair');
    expect(document.getElementById('help-noise-area')?.textContent).toContain(
      'Paint where Noise applies',
    );
    expect(within(toolbar()!).getByRole('button', { name: 'Invert' })).toBeTruthy();
  });

  it('a photo with paint reads Painted, shows the ring, and Whole photo writes an empty list', async () => {
    const user = await mountWith(areaSnapshot({ step_areas: { noise: 2 } }));
    expect(noiseValue().querySelector('.area-mark')).not.toBeNull();
    expect(noiseValue().querySelector('.visually-hidden')!.textContent).toBe(', on a painted area');
    const tray = await openGreen2FixTray(user, 'Noise');
    expect(within(tray).getByText('Painted area')).toBeTruthy();
    await user.click(within(tray).getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(api.setStepStrokes).toHaveBeenCalledWith('photo', 'noise', []));
  });

  it('unticking the row ends its painting, and Done puts focus back on the row’s value', async () => {
    const user = await mountWith(areaSnapshot());
    let tray = await openGreen2FixTray(user, 'Noise');
    await user.click(within(tray).getByRole('button', { name: 'Paint mask…' }));
    await waitFor(() => expect(toolbar()).toBeTruthy());
    await user.click(within(toolbar()!).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(toolbar()).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(noiseValue()));
    tray = await openGreen2FixTray(user, 'Noise');
    await user.click(within(tray).getByRole('button', { name: 'Paint mask…' }));
    await waitFor(() => expect(toolbar()).toBeTruthy());
    await user.click(screen.getByRole('checkbox', { name: 'Noise' }));
    await waitFor(() => expect(toolbar()).toBeNull());
  });
});

describe('The section preview of a video', () => {
  function clipSnapshot(): AppSnapshot {
    const snapshot = readySnapshot([
      { ...video('clip', true), frame_count: 240, duration_seconds: 10 },
    ]);
    Object.assign(snapshot.settings, {
      task: 'video',
      deflicker: true,
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
    });
    return snapshot;
  }
  const stateChanged = () => (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();
  const head = () => document.querySelector<HTMLButtonElement>('.foot-preview-btn')!;
  const bar = () => screen.queryByRole('group', { name: 'Preview section' });
  const sectionJob = (status: 'queued' | 'running' | 'completed' | 'failed', error = '') => ({
    id: 'section-1',
    media_id: 'clip',
    media_name: 'clip.mp4',
    media_kind: 'video' as const,
    status,
    progress: 40,
    output_path: status === 'completed' ? '/cache/sections/clip_section.mp4' : '',
    error,
    created_at: 2,
  });
  const clipRow = () =>
    row('section-1', {
      kind: 'video',
      section: true,
      output_path: '/cache/sections/clip_section.mp4',
      output_name: 'clip_section.mp4',
    });

  async function opened() {
    const snapshot = clipSnapshot();
    const user = await mountWith(snapshot);
    await waitFor(() => expect((head() as HTMLButtonElement).disabled).toBe(false));
    await user.click(head());
    await waitFor(() => expect(bar()).not.toBeNull());
    return { snapshot, user };
  }

  /** The snapshot the host sends once the section job runs, or ends. */
  function hostSays(
    snapshot: AppSnapshot,
    job: ReturnType<typeof sectionJob> | null,
    runtime: Partial<AppSnapshot['runtime']> = {},
  ) {
    const next = structuredClone(snapshot);
    const saved = api.saveSettings.mock.calls.at(-1)?.[0];
    if (saved) next.settings = structuredClone(saved);
    next.jobs = job ? [job] : [];
    Object.assign(
      next.runtime,
      { active_job_id: job?.status === 'running' ? job.id : '' },
      runtime,
    );
    api.refreshSnapshot.mockResolvedValue(next);
    return next;
  }

  it('opens on five seconds from the playhead and offers Preview with the estimate', async () => {
    api.estimateStart.mockResolvedValue(60);
    await opened();
    expect(screen.getByText('Section 0:00.0 – 0:05.0 · 5.0 s')).toBeTruthy();
    await waitFor(() =>
      expect(within(bar()!).getByRole('button', { name: /^Preview · about / })).toBeTruthy(),
    );
  });

  it('Preview sends the frame range of the bar for this video, and Start sends none', async () => {
    const { user } = await opened();
    await user.click(within(bar()!).getByRole('button', { name: /^Preview/ }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    const section = api.startJobs.mock.calls[0][0];
    // Five seconds at 24 fps, the end after the last frame.
    expect(section.video_range).toEqual({ start_frame: 0, end_frame: 120 });
    expect(section.media_ids).toEqual(['clip']);
    expect(section.batch_mode).toBe(false);
    expect(section.task).toBe('video');
  });

  it('Start closes the preview and sends no range', async () => {
    const { user } = await opened();
    await user.click(screen.getByRole('button', { name: 'Start selected video' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs.mock.calls[0][0].video_range).toBeUndefined();
    await waitFor(() => expect(bar()).toBeNull());
  });

  it('runs with its frame and the time left, and Stop cancels this video’s job', async () => {
    const { snapshot, user } = await opened();
    api.startJobs.mockImplementationOnce(async () => {
      hostSays(snapshot, sectionJob('running'), {
        frames_processed: 34,
        total_frames: 125,
        estimated_remaining_seconds: 20,
      });
    });
    await user.click(within(bar()!).getByRole('button', { name: /^Preview/ }));
    await waitFor(() =>
      expect(within(bar()!).getByText('Frame 34 of 125 · 20 s left')).toBeTruthy(),
    );
    // Another job does not end it: this one is the preview's own.
    expect(bar()).not.toBeNull();
    await user.click(within(bar()!).getByRole('button', { name: 'Stop' }));
    expect(api.cancelJobsForMedia).toHaveBeenCalledWith('clip');
    hostSays(snapshot, { ...sectionJob('running'), status: 'running' }, {});
    await waitFor(() => expect(within(bar()!).queryByRole('button', { name: 'Stop' })).toBeNull());
    expect(within(bar()!).queryByText('Preview failed.')).toBeNull();
  });

  it('a clip plays on Split against the original; a plan change reads Out of date and keeps it', async () => {
    const { snapshot, user } = await opened();
    api.listAllMediaResults.mockResolvedValue([historyOf('clip', [clipRow()])]);
    api.startJobs.mockImplementationOnce(async () => {
      hostSays(snapshot, sectionJob('completed'));
    });
    await user.click(within(bar()!).getByRole('button', { name: /^Preview/ }));
    stateChanged();
    const showing = await within(bar()!).findByRole('group', { name: 'Showing' });
    expect(
      within(showing).getByRole('button', { name: 'Split' }).getAttribute('aria-pressed'),
    ).toBe('true');
    // The clip, not a result of the video: asked for by its job id.
    await waitFor(() =>
      expect(api.prepareVideoComparison).toHaveBeenCalledWith(
        'clip',
        expect.any(String),
        false,
        'section-1',
      ),
    );
    expect(within(bar()!).queryByText('Out of date')).toBeNull();
    await user.click(screen.getByRole('checkbox', { name: 'De-flicker' }));
    await waitFor(() => expect(within(bar()!).getByText('Out of date')).toBeTruthy());
    expect(within(bar()!).getByRole('button', { name: /^Preview again/ })).toBeTruthy();
    expect(within(bar()!).getByRole('group', { name: 'Showing' })).toBeTruthy();
  });

  it('the clip is in no list of the video’s results', async () => {
    const snapshot = clipSnapshot();
    api.listAllMediaResults.mockResolvedValue([historyOf('clip', [clipRow()])]);
    const user = await mountWith(snapshot);
    await user.click(screen.getByRole('tab', { name: /^Outputs/ }));
    expect(screen.queryByRole('button', { name: /^Show section-1/ })).toBeNull();
    expect(screen.getByText('Results appear here as they finish.')).toBeTruthy();
  });

  it('a failed run says so with the host’s sentence as its title, and Try again asks once more', async () => {
    const { snapshot, user } = await opened();
    api.startJobs.mockRejectedValueOnce(
      new Error('The section ends after the last frame of clip.mp4.'),
    );
    await user.click(within(bar()!).getByRole('button', { name: /^Preview/ }));
    const failed = await within(bar()!).findByText('Preview failed.');
    expect(failed.getAttribute('title')).toBe('The section ends after the last frame of clip.mp4.');
    api.startJobs.mockImplementationOnce(async () => {
      hostSays(snapshot, sectionJob('running'), { frames_processed: 1, total_frames: 120 });
    });
    await user.click(within(bar()!).getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(within(bar()!).getByText(/^Frame 1 of 120/)).toBeTruthy());
  });

  it('another job ends the preview, and it is not offered while one runs', async () => {
    const { snapshot } = await opened();
    hostSays(snapshot, { ...sectionJob('running'), id: 'other', media_id: 'elsewhere' });
    stateChanged();
    await waitFor(() => expect(bar()).toBeNull());
    expect(head()).toBeNull();
    hostSays(snapshot, {
      ...sectionJob('running'),
      id: 'other',
      media_id: 'elsewhere',
      status: 'queued',
    });
    api.refreshSnapshot.mockImplementationOnce(async () => {
      const next = structuredClone(snapshot);
      const saved = api.saveSettings.mock.calls.at(-1)?.[0];
      if (saved) next.settings = structuredClone(saved);
      next.jobs = [
        { ...sectionJob('running'), id: 'other', media_id: 'elsewhere', status: 'queued' },
      ];
      next.runtime.active_job_id = '';
      return next;
    });
    stateChanged();
    await waitFor(() => expect(head()).not.toBeNull());
    expect(head().disabled).toBe(true);
    expect(head().getAttribute('title')).toBe('Available when the job finishes.');
  });

  it('offers only section (no menu) for Video AI even when patch_preview is supported', async () => {
    const snapshot = clipSnapshot();
    snapshot.engine!.features.push('patch_preview');
    const videoModel = snapshot.catalog.video_models[0];
    snapshot.engine!.video_engines = [videoModel.engine_kind];
    snapshot.settings.selected_video_model_id = videoModel.model_id;
    const user = await mountWith(snapshot);
    await waitFor(() => expect(head().disabled).toBe(false));
    expect(head().hasAttribute('aria-haspopup')).toBe(false);
    await user.click(head());
    await waitFor(() => expect(bar()).not.toBeNull());
  });

  it('disables the Compare tab in Preview with its hint while fewer than two outputs are ticked', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    await mountWith(snapshot);
    const header = document.querySelector('.preview-header')!;
    const tabs = within(header as HTMLElement).getByRole('tablist', { name: 'Main pane' });
    const compareTab = within(tabs).getByRole('tab', { name: 'Compare' }) as HTMLButtonElement;
    expect(compareTab.disabled).toBe(true);
    expect(compareTab.getAttribute('title')).toBe('Tick two outputs to compare');
  });

  it('offers the two-item menu when both square and section are available on a video and opens section on Shift+P', async () => {
    const snapshot = clipSnapshot();
    snapshot.engine!.features.push('patch_preview');
    const user = await mountWith(snapshot);
    await waitFor(() => expect(head().disabled).toBe(false));
    expect(head().getAttribute('aria-haspopup')).toBe('menu');
    expect(head().getAttribute('title')).toBe('Preview a square or a few seconds (P, ⇧P)');
    await user.click(head());
    const menu = screen.getByRole('menu', { name: 'Preview options' });
    const items = within(menu).getAllByRole('menuitem');
    expect(items.map((item) => item.textContent?.replace(/\s+/g, ' ').trim())).toEqual([
      'Square on this frame P',
      'A few seconds of video ⇧P',
    ]);
    await user.click(items[1]);
    await waitFor(() => expect(bar()).not.toBeNull());
    expect(head().textContent?.trim()).toBe('Preview on');
    await user.click(head());
    await waitFor(() => expect(bar()).toBeNull());
    await fireEvent.keyDown(window, { key: 'P', shiftKey: true });
    await waitFor(() => expect(bar()).not.toBeNull());
  });
});

describe('Find marks', () => {
  const answer = (count: number, many = false) => ({
    count,
    marks: [],
    seconds: 1,
    rev: 2,
    marks_per_megapixel: many ? 40 : 0.3,
    many,
  });
  function dustSnapshot(found = 0, listed = true, painted = 0): AppSnapshot {
    const snapshot = readySnapshot([
      {
        ...image('photo', true),
        repair_marks: found + painted,
        repair_found: found,
        repair_rev: 1,
      },
    ]);
    snapshot.engine!.features.push('image_repair', 'stage_params_and_masks');
    if (listed) snapshot.engine!.features.push('dust_find');
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
      step_stages: [{ step: 'repair' }],
    });
    return snapshot;
  }
  const trigger = () =>
    screen.queryByRole('button', {
      name: /^(Find…|\d+ found|Looking…)/,
    }) as HTMLButtonElement | null;
  const toolbar = () => screen.queryByRole('toolbar', { name: 'Dust & scratches' });
  const popover = () => screen.getByRole('group', { name: 'Find marks' });

  async function painting(snapshot: AppSnapshot) {
    const user = await mountWith(snapshot);
    await user.click(
      document.querySelector<HTMLButtonElement>('.fix-value[data-paints="repair"]')!,
    );
    await waitFor(() => expect(toolbar()).toBeTruthy());
    return user;
  }

  it('Find… is absent without dust_find', async () => {
    await painting(dustSnapshot(0, false));
    expect(trigger()).toBeNull();
    expect(within(toolbar()!).getByRole('button', { name: 'Undo' })).toBeTruthy();
  });

  it('Find marks calls the command with 0.35 and the trigger reads 312 found', async () => {
    const user = await painting(dustSnapshot());
    expect(trigger()!.textContent?.trim()).toBe('Find…');
    api.findMarks.mockImplementationOnce(async () => {
      api.refreshSnapshot.mockResolvedValue(structuredClone(dustSnapshot(312)));
      return answer(312);
    });
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('button', { name: 'Find marks' }));
    await waitFor(() => expect(api.findMarks).toHaveBeenLastCalledWith('photo', 0.35));
    await waitFor(() => expect(trigger()!.textContent?.trim()).toBe('312 found'));
    expect(within(popover()).getByRole('button', { name: 'Find again' })).toBeTruthy();
    expect(within(popover()).getByText('312 found')).toBeTruthy();
  });

  it('Thorough then Find again sends 0.6', async () => {
    const user = await painting(dustSnapshot(312));
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('radio', { name: 'Thorough' }));
    expect(api.findMarks).not.toHaveBeenCalled();
    await user.click(within(popover()).getByRole('button', { name: /^Find/ }));
    await waitFor(() => expect(api.findMarks).toHaveBeenLastCalledWith('photo', 0.6));
  });

  it('the busy line replaces the button and Stop cancels, returning to the state before', async () => {
    let fail: (error: string) => void = () => undefined;
    api.findMarks.mockImplementationOnce(
      () => new Promise((_resolve, reject) => (fail = reject as (error: string) => void)),
    );
    const user = await painting(dustSnapshot(5));
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('button', { name: 'Find again' }));
    expect(await within(popover()).findByText('Looking for marks…')).toBeTruthy();
    expect(within(popover()).queryByRole('button', { name: /^Find/ })).toBeNull();
    expect(trigger()!.textContent?.trim()).toBe('Looking…');
    await user.click(within(popover()).getByRole('button', { name: 'Stop' }));
    expect(api.cancelFindMarks).toHaveBeenCalledTimes(1);
    fail('Stopped.');
    await waitFor(() => expect(trigger()!.textContent?.trim()).toBe('5 found'));
    expect(within(popover()).queryByRole('alert')).toBeNull();
    expect(within(popover()).getByRole('button', { name: 'Find again' })).toBeTruthy();
  });

  it('Esc closes the popover and the search goes on with Looking… on the trigger', async () => {
    api.findMarks.mockImplementationOnce(() => new Promise(() => undefined));
    const user = await painting(dustSnapshot());
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('button', { name: 'Find marks' }));
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group', { name: 'Find marks' })).toBeNull();
    expect(toolbar()).toBeTruthy();
    expect(trigger()!.textContent?.trim()).toBe('Looking…');
  });

  it('many shows the warning line and the hidden text', async () => {
    api.findMarks.mockImplementationOnce(async () => {
      api.refreshSnapshot.mockResolvedValue(structuredClone(dustSnapshot(312)));
      return answer(312, true);
    });
    const user = await painting(dustSnapshot());
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('button', { name: 'Find marks' }));
    expect(await within(popover()).findByText('Many marks. Check them first.')).toBeTruthy();
    expect(trigger()!.querySelector('.visually-hidden')?.textContent).toBe(', many');
  });

  it('Remove found marks calls clear and keeps the paint', async () => {
    const user = await painting(dustSnapshot(312, true, 2));
    await user.click(trigger()!);
    expect(within(popover()).getByText('312 found')).toBeTruthy();
    await user.click(within(popover()).getByRole('button', { name: 'Remove found marks' }));
    await waitFor(() => expect(api.clearFoundMarks).toHaveBeenCalledWith('photo'));
    expect(api.setStepStrokes).not.toHaveBeenCalled();
    expect(within(toolbar()!).getByRole('button', { name: 'Clear' }).getAttribute('title')).toBe(
      'Take your paint off this photo',
    );
  });

  it('a new repair_rev fetches the found picture again and an unchanged one does not', async () => {
    api.getFoundMask.mockResolvedValue('data:image/png;base64,AAAA');
    const snapshot = dustSnapshot(12);
    const user = await painting(snapshot);
    await waitFor(() => expect(api.getFoundMask).toHaveBeenCalledWith('photo'));
    await waitFor(() => expect(document.querySelector('.found-tint')).not.toBeNull());
    expect(api.getFoundMask).toHaveBeenCalledTimes(1);
    // The boxes of the marks come with the picture, for N.
    expect(api.getFoundMarks).toHaveBeenCalledWith('photo');
    // Another snapshot of the same revision asks for nothing.
    api.refreshSnapshot.mockResolvedValue(structuredClone(snapshot));
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await new Promise((done) => setTimeout(done, 50));
    expect(api.getFoundMask).toHaveBeenCalledTimes(1);
    // A search that changes the revision does.
    const searched = dustSnapshot(40);
    searched.media[0].repair_rev = 2;
    api.findMarks.mockImplementationOnce(async () => {
      api.refreshSnapshot.mockResolvedValue(structuredClone(searched));
      return answer(40);
    });
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('button', { name: 'Find again' }));
    await waitFor(() => expect(api.getFoundMask).toHaveBeenCalledTimes(2));
  });

  it('a photo without found marks draws no found layer and asks for no picture', async () => {
    await painting(dustSnapshot(0));
    expect(api.getFoundMask).not.toHaveBeenCalled();
    expect(document.querySelector('.found-tint')).toBeNull();
  });

  it('strokes made during a search are saved after the answer', async () => {
    let resolve: (value: ReturnType<typeof answer>) => void = () => undefined;
    api.findMarks.mockImplementationOnce(() => new Promise((done) => (resolve = done)));
    const user = await mountWith(dustSnapshot());
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const picture = await waitFor(() => {
      const element = document.querySelector<HTMLImageElement>('.source-image');
      expect(element).toBeTruthy();
      return element!;
    });
    Object.defineProperty(picture, 'naturalWidth', { value: 640, configurable: true });
    Object.defineProperty(picture, 'naturalHeight', { value: 480, configurable: true });
    await fireEvent.load(picture);
    await user.click(
      document.querySelector<HTMLButtonElement>('.fix-value[data-paints="repair"]')!,
    );
    await waitFor(() => expect(toolbar()).toBeTruthy());
    const canvas = screen.getByRole('application', { name: 'Media comparison canvas' });
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('button', { name: 'Find marks' }));
    await waitFor(() => expect(api.findMarks).toHaveBeenCalled());
    await fireEvent.pointerDown(canvas, { pointerId: 1, button: 0, clientX: 400, clientY: 300 });
    await fireEvent.pointerMove(canvas, { pointerId: 1, clientX: 440, clientY: 300 });
    await fireEvent.pointerUp(canvas, { pointerId: 1, clientX: 440, clientY: 300 });
    // Longer than the save delay: nothing reaches the host while it looks.
    await new Promise((done) => setTimeout(done, 450));
    expect(api.setStepStrokes).not.toHaveBeenCalled();
    resolve(answer(4));
    await waitFor(() => expect(api.setStepStrokes).toHaveBeenCalledTimes(1));
    expect(api.setStepStrokes.mock.calls[0][1]).toBe('repair');
    expect(api.setStepStrokes.mock.calls[0][2]).toHaveLength(1);
  });

  it('a refusal shows the host’s text', async () => {
    api.findMarks.mockRejectedValueOnce('Marks can be changed when the queue is done.');
    const user = await painting(dustSnapshot());
    await user.click(trigger()!);
    await user.click(within(popover()).getByRole('button', { name: 'Find marks' }));
    const alert = await within(popover()).findByRole('alert');
    expect(alert.textContent).toBe('Marks can be changed when the queue is done.');
    expect(within(popover()).getByRole('button', { name: 'Find marks' })).toBeTruthy();
  });
});

describe('Text lines and sensitivity', () => {
  const twoLines = (width = 640, height = 480) => ({
    lines: [
      [40, 60, 240, 60, 240, 100, 40, 100],
      [40, 140, 200, 140, 200, 180, 40, 180],
    ],
    width,
    height,
  });

  function textSnapshot(extraMedia: MediaItem[] = []): AppSnapshot {
    const media = extraMedia.length > 0 ? extraMedia : [image('photo', true)];
    const snapshot = readySnapshot(media);
    snapshot.engine!.features.push('image_text', 'text_mask', 'text_detect');
    Object.assign(snapshot.settings, {
      task: 'upscale',
      quality: 'quick',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
      step_stages: [{ step: 'text' }],
    });
    return snapshot;
  }

  const toolbar = () => screen.queryByRole('toolbar', { name: 'Text' });
  const textValue = () => document.querySelector<HTMLButtonElement>('[data-paints="text"]');

  async function mountForPaint(snapshot: AppSnapshot) {
    const user = await mountWith(snapshot);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const picture = await waitFor(() => {
      const element = document.querySelector<HTMLImageElement>('.source-image');
      expect(element).toBeTruthy();
      return element!;
    });
    Object.defineProperty(picture, 'naturalWidth', { value: 640, configurable: true });
    Object.defineProperty(picture, 'naturalHeight', { value: 480, configurable: true });
    await fireEvent.load(picture);
    return user;
  }

  it('checks the open photo once, draws outlines, and reuses the kept answer on re-entry', async () => {
    api.textDetect.mockResolvedValue(twoLines());
    const user = await mountForPaint(textSnapshot());
    expect(textValue()?.textContent?.trim()).toBe('Check…');
    await user.click(textValue()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    await waitFor(() => expect(api.textDetect).toHaveBeenCalledWith('photo', 0.5));
    await waitFor(() => expect(screen.getByRole('button', { name: /2 lines/ })).toBeTruthy());
    expect(document.querySelectorAll('.text-line-outline')).toHaveLength(2);

    await user.click(within(toolbar()!).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(toolbar()).toBeNull());
    await user.click(textValue()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    expect(api.textDetect).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll('.text-line-outline')).toHaveLength(2);
  });

  it('ignores a late answer from another photo', async () => {
    let resolveFirst: (value: ReturnType<typeof twoLines>) => void = () => undefined;
    let resolveSecond: (value: ReturnType<typeof twoLines>) => void = () => undefined;
    api.textDetect
      .mockImplementationOnce(() => new Promise((done) => (resolveFirst = done)))
      .mockImplementationOnce(() => new Promise((done) => (resolveSecond = done)));

    const first = image('first', true);
    const second = image('second', false);
    const current = textSnapshot([first, second]);
    const user = await mountForPaint(current);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    await user.click(textValue()!);
    await waitFor(() => expect(api.textDetect).toHaveBeenCalledWith('first', 0.5));

    await user.click(within(toolbar()!).getByRole('button', { name: 'Done' }));
    await user.click(screen.getByText(second.name).closest('button')!);
    await waitFor(() => expect(api.selectMedia).toHaveBeenCalledWith('second'));
    await waitFor(() => expect(textValue()).toBeTruthy());
    await user.click(textValue()!);
    await waitFor(() => expect(api.textDetect).toHaveBeenCalledWith('second', 0.5));

    // Late answer from the first photo must not draw on the second.
    resolveFirst(twoLines());
    await new Promise((done) => setTimeout(done, 20));
    expect(document.querySelectorAll('.text-line-outline')).toHaveLength(0);

    resolveSecond({ lines: [twoLines().lines[0]], width: 640, height: 480 });
    await waitFor(() => expect(document.querySelectorAll('.text-line-outline')).toHaveLength(1));
  });

  it('lets you paint and undo while Finding text… runs, then pick sensitivity without losing strokes', async () => {
    let resolveSearch: (value: ReturnType<typeof twoLines>) => void = () => undefined;
    api.textDetect.mockImplementationOnce(() => new Promise((done) => (resolveSearch = done)));
    const user = await mountForPaint(textSnapshot());
    await user.click(textValue()!);
    await waitFor(() => expect(toolbar()).toBeTruthy());
    expect(screen.getByRole('status').textContent).toContain('Finding text…');

    await user.click(within(toolbar()!).getByRole('radio', { name: 'Not text' }));
    const canvas = screen.getByRole('application', { name: 'Media comparison canvas' });
    // Two strokes, then Undo leaves one stroke while the search is still pending.
    await fireEvent.pointerDown(canvas, { pointerId: 1, button: 0, clientX: 400, clientY: 300 });
    await fireEvent.pointerMove(canvas, { pointerId: 1, clientX: 440, clientY: 300 });
    await fireEvent.pointerUp(canvas, { pointerId: 1, clientX: 440, clientY: 300 });
    await fireEvent.pointerDown(canvas, { pointerId: 2, button: 0, clientX: 400, clientY: 340 });
    await fireEvent.pointerMove(canvas, { pointerId: 2, clientX: 440, clientY: 340 });
    await fireEvent.pointerUp(canvas, { pointerId: 2, clientX: 440, clientY: 340 });
    await user.click(within(toolbar()!).getByRole('button', { name: 'Undo' }));
    expect(api.getStepStrokes).toHaveBeenCalled();

    resolveSearch(twoLines());
    await waitFor(() => expect(screen.getByRole('button', { name: /2 lines/ })).toBeTruthy());

    // Changing sensitivity writes text_sensitivity into step_stages and searches again, keeping strokes.
    api.textDetect.mockResolvedValueOnce({
      lines: [...twoLines().lines, [40, 200, 180, 200, 180, 240, 40, 240]],
      width: 640,
      height: 480,
    });
    const savedStages = () => (api.saveSettings.mock.calls.at(-1)?.[0] as UiSettings).step_stages;
    await user.click(screen.getByRole('button', { name: /2 lines/ }));
    await user.click(screen.getByRole('radio', { name: 'Thorough' }));
    await waitFor(() => expect(api.textDetect).toHaveBeenLastCalledWith('photo', 0.75));
    expect(savedStages()).toEqual([{ step: 'text', params: { text_sensitivity: 0.75 } }]);
    await waitFor(() => expect(screen.getByRole('button', { name: /3 lines/ })).toBeTruthy());
    expect(document.querySelectorAll('.exclude-tint')).toHaveLength(1);

    // Back to Normal omits text_sensitivity from step_stages.
    await user.click(screen.getByRole('radio', { name: 'Normal' }));
    expect(savedStages()).toEqual([{ step: 'text' }]);
    await waitFor(() => expect(document.querySelectorAll('.text-line-outline')).toHaveLength(2));
  });

  it('shows the active model row under Upscale and opens the Model library on Choose others…', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.output_scale = 4;
    const user = await mountWith(snapshot);
    const upscale = screen.getByRole('region', { name: 'Upscale' });
    const fourX = within(upscale).getByRole('radio', { name: '4×' });
    expect(fourX.querySelector('.size-native-sub')?.textContent).toBe('native');
    const row = upscale.querySelector('.upscale-model-row') as HTMLElement;
    expect(row).not.toBeNull();
    expect(row.querySelector('.upscale-model-name-text')?.textContent).toBe('LocalSR Photo S');
    expect(row.querySelector('.plan-note')?.textContent).toContain('Installed');
    await user.click(within(row).getByRole('button', { name: 'Choose others…' }));
    expect(screen.getByRole('dialog', { name: 'Model library' })).toBeTruthy();

    cleanup();
    const same = readySnapshot([image('photo', true)]);
    same.settings.task = 'upscale';
    same.settings.output_scale = 1;
    await mountWith(same);
    expect(
      screen.getByRole('region', { name: 'Upscale' }).querySelector('.upscale-model-row'),
    ).toBeNull();

    cleanup();
    const clip = readySnapshot([video('clip', true)]);
    clip.settings.task = 'video';
    clip.settings.selected_video_model_id = clip.catalog.video_models[0].model_id;
    const videoUser = await mountWith(clip);
    const videoUpscale = screen.getByRole('region', { name: 'Upscale' });
    const videoRow = videoUpscale.querySelector('.upscale-model-row') as HTMLElement;
    expect(videoRow).not.toBeNull();
    expect(videoRow.querySelector('.plan-note')?.textContent).toContain(
      'Several frames at once · Labs',
    );
    await videoUser.click(within(videoRow).getByRole('button', { name: 'Choose others…' }));
    expect(screen.getByRole('dialog', { name: 'Model library' })).toBeTruthy();
  });

  it('does not show Split view or Complete over a photo without jobs right after a video run finished', async () => {
    const clip = video('clip', true);
    const photo = image('photo', false);
    const emptyPair = {
      media_id: '',
      generation: 0,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    const initial = readySnapshot([clip, photo]);
    initial.runtime.comparison_pair = structuredClone(emptyPair);
    initial.settings.task = 'video';

    const running = readySnapshot([clip, photo]);
    running.runtime.comparison_pair = structuredClone(emptyPair);
    running.settings.task = 'video';
    running.runtime.active_job_id = 'job-v1';
    running.runtime.status_title = 'Enhancing video';
    running.jobs = [
      {
        id: 'job-v1',
        media_id: 'clip',
        media_name: 'clip.mp4',
        media_kind: 'video',
        status: 'running',
        progress: 90,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];

    const finished = readySnapshot([clip, photo]);
    finished.runtime.comparison_pair = structuredClone(emptyPair);
    finished.settings.task = 'video';
    finished.runtime.status_title = 'Complete';
    finished.runtime.last_output_path = '/out/clip_up.mp4';
    finished.jobs = [
      {
        id: 'job-v1',
        media_id: 'clip',
        media_name: 'clip.mp4',
        media_kind: 'video',
        status: 'completed',
        progress: 100,
        output_path: '/out/clip_up.mp4',
        error: '',
        created_at: 1,
      },
    ];

    const onPhoto = readySnapshot([
      { ...clip, selected: false },
      { ...photo, selected: true },
    ]);
    onPhoto.runtime.comparison_pair = structuredClone(emptyPair);
    onPhoto.settings.task = 'upscale';
    onPhoto.runtime.status_title = 'Complete';
    onPhoto.runtime.last_output_path = '/out/clip_up.mp4';
    onPhoto.jobs = finished.jobs;

    api.listAllMediaResults.mockResolvedValue([historyOf('clip', [row('job-v1')])]);
    api.listMediaResults.mockImplementation(async (mediaId: string) =>
      mediaId === 'clip' ? historyOf('clip', [row('job-v1')]) : historyOf(mediaId, []),
    );
    api.refreshSnapshot.mockResolvedValue(running);

    const user = await mountWith(initial);
    const listener = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    listener({
      type: 'job_started',
      data: { job_id: 'job-v1', media_id: 'clip', media_kind: 'video' },
    });
    listener({
      type: 'video_frame_completed',
      data: {
        job_id: 'job-v1',
        frames_processed: 10,
        total_frames: 10,
        preview_data_url: 'data:image/jpeg;base64,frame',
      },
    });
    api.refreshSnapshot.mockResolvedValue(finished);
    listener({
      type: 'video_job_completed',
      data: { job_id: 'job-v1', output_path: '/out/clip_up.mp4' },
    });

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Complete'),
    );
    await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalled());

    api.refreshSnapshot.mockResolvedValue(onPhoto);
    await user.click(screen.getAllByRole('button', { name: /photo\.png/i })[0]);

    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('photo.png'),
    );
    await waitFor(() => expect(api.listMediaResults).toHaveBeenCalledWith('photo'));

    expect(screen.queryByRole('radiogroup', { name: 'Comparison view' })).toBeNull();
    expect(screen.queryByRole('slider', { name: 'Before and after comparison' })).toBeNull();
    expect(document.querySelector('.divider-labels')).toBeNull();
    expect(document.querySelector('.status-copy strong')?.textContent).not.toBe('Complete');
  });

  it('leaves the preset left copy empty when untouched, shows 1 custom + Reset on a pick, and matches the status line', async () => {
    const snapshot = readySnapshot([image('photo', true)]);
    snapshot.capabilities.devices = [
      {
        id: 'mps',
        type: 'mps',
        name: 'Apple GPU (Metal)',
        total_memory: 8 * 1024 ** 3,
        free_memory: 5 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: true,
        neural_engine: true,
        recommended_tile_sizes: [256, 512],
      },
      snapshot.capabilities.devices[0],
    ];
    snapshot.settings.device_id = 'mps';
    snapshot.settings.neural_engine = true;
    snapshot.settings.task = 'upscale';
    snapshot.settings.quality = 'best';
    snapshot.settings.content = 'photo';
    snapshot.settings.selected_model_id = 'localsr_best_x4_v1';
    // Best is pinned to Photo M (Core ML): this test is about the hardware tag, not the pick.
    snapshot.settings.preset_pins = { 'upscale/photo/best': 'localsr_best_x4_v1' };
    snapshot.catalog.models.find((m) => m.model_id === 'localsr_best_x4_v1')!.installed = true;

    const user = await mountWith(snapshot);
    await waitFor(() => {
      const hw = document.querySelector('.preset-meta-hw')?.textContent ?? '';
      expect(hw).toBe('Neural Engine');
    });
    expect(document.querySelector('.preset-meta-copy')?.textContent ?? '').toBe('');
    const panelTag = document.querySelector('.preset-meta-hw')?.textContent ?? '';
    const statusDetail = document.querySelector('.status-detail')?.textContent ?? '';
    expect(statusDetail.endsWith(` · ${panelTag}`)).toBe(true);

    // Tick Blur (NAFNet, runs on GPU) -> mixed tag Neural Engine + GPU in both panel and status bar.
    await user.click(screen.getByRole('checkbox', { name: 'Blur' }));
    await waitFor(() =>
      expect(document.querySelector('.preset-meta-hw')?.textContent).toBe('Neural Engine + GPU'),
    );

    // Change a pick -> left copy shows "1 custom" and Reset button.
    await user.click(screen.getByRole('button', { name: 'Choose others…' }));
    const library = await screen.findByRole('dialog', { name: 'Model library' });
    await user.click(within(library).getAllByRole('button', { name: /LocalSR Photo S/ })[0]);
    await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
    await waitFor(() => {
      expect(document.querySelector('.preset-meta-copy')?.textContent).toContain('1 custom');
      expect(screen.getByRole('button', { name: 'Reset custom models to preset' })).toBeTruthy();
    });
  });

  it('ties the finished or failed status line to the selected file and stays neutral on another or unreadable file', async () => {
    const first = image('first', true);
    const second = image('second');
    const fresh = image('fresh');
    const broken: MediaItem = {
      ...image('broken'),
      probe_status: 'failed',
      error: 'Truncated PNG.',
      width: 0,
      height: 0,
    };
    const state = readySnapshot([first, second, fresh, broken]);
    state.settings.task = 'upscale';
    state.settings.batch_mode = false;

    const selectMedia = (selectedId: string) => {
      state.media = state.media.map((item) => ({ ...item, selected: item.id === selectedId }));
    };
    const user = await mountWith(state);
    api.selectMedia.mockImplementation(async (id: string) => {
      selectMedia(id);
    });
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    api.listMediaResults.mockImplementation(async (mediaId: string) => ({
      media_id: mediaId,
      results:
        mediaId === 'first' && state.jobs.some((j) => j.id === 'job-1' && j.status === 'completed')
          ? [
              {
                job_id: 'job-1',
                completed_at: 10,
                status: 'completed',
                kind: 'upscale',
                output_path: '/out/first.png',
                output_name: 'first.png',
                size_bytes: 1024,
                available: true,
                model_id: 'localsr_best_x4_v1',
                model_label: 'LocalSR Photo M',
                output_duration_seconds: 0,
                output_fps: 0,
                scale: 4,
                prompt: '',
                max_dimension: 0,
                stages: [],
                notes: '',
                elapsed_seconds: 1,
                device: 'mps',
                neural_engine: false,
                ui: null,
              },
            ]
          : [],
      total_count: mediaId === 'first' ? 1 : 0,
      completed_count: mediaId === 'first' ? 1 : 0,
      available_count: mediaId === 'first' ? 1 : 0,
      default_result_id:
        mediaId === 'first' && state.jobs.some((j) => j.id === 'job-1' && j.status === 'completed')
          ? 'job-1'
          : null,
      next_before: null,
    }));
    const listener = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;

    listener({
      type: 'job_started',
      data: { job_id: 'job-1', media_id: 'first', media_kind: 'image' },
    });
    state.jobs = [
      {
        id: 'job-1',
        media_id: 'first',
        media_name: 'first.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/first.png',
        error: '',
        created_at: 10,
      },
    ];
    state.runtime.status_title = 'Complete';
    state.runtime.status_detail = 'The output was written successfully.';
    state.runtime.last_output_path = '/out/first.png';
    listener({
      type: 'job_completed',
      data: { job_id: 'job-1', media_id: 'first', output_path: '/out/first.png' },
    });

    await waitFor(() => {
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Complete');
      expect(document.querySelector('.status-detail')?.textContent).toBe(
        'The output was written successfully.',
      );
    });

    await user.click(screen.getAllByRole('button', { name: /broken\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('broken.png'),
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready');
    expect(document.querySelector('.status-detail')?.textContent).toBe('Truncated PNG.');

    await user.click(screen.getAllByRole('button', { name: /second\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('second.png'),
    );
    listener({
      type: 'job_started',
      data: { job_id: 'job-2', media_id: 'second', media_kind: 'image' },
    });
    state.jobs = [
      {
        id: 'job-2',
        media_id: 'second',
        media_name: 'second.png',
        media_kind: 'image',
        status: 'failed',
        progress: 0,
        output_path: '',
        error: 'Out of GPU memory.',
        created_at: 20,
      },
      ...state.jobs,
    ];
    state.runtime.status_title = 'Could not finish';
    state.runtime.status_detail = 'Out of GPU memory.';
    listener({
      type: 'job_failed',
      data: { job_id: 'job-2', error_message: 'Out of GPU memory.' },
    });

    await waitFor(() => {
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Could not finish');
      expect(document.querySelector('.status-detail')?.textContent).toBe('Out of GPU memory.');
    });

    await user.click(screen.getAllByRole('button', { name: /broken\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('broken.png'),
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready');
    expect(document.querySelector('.status-detail')?.textContent).toBe('Truncated PNG.');

    await user.click(screen.getAllByRole('button', { name: /fresh\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('fresh.png'),
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready');
    expect(document.querySelector('.status-detail')?.textContent).toContain('640 × 480 →');

    await user.click(screen.getAllByRole('button', { name: /second\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('second.png'),
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe('Could not finish');
    expect(document.querySelector('.status-detail')?.textContent).toBe('Out of GPU memory.');
  });

  it('shows Interrupted in the row and status bar and announces resumed queued jobs once after restart', async () => {
    const state = readySnapshot([image('p1', true), image('p2'), image('p3'), image('p4')]);
    state.settings.task = 'upscale';
    state.runtime.active_job_id = 'job-2';
    state.runtime.status_title = 'Processing';
    state.runtime.status_detail = 'Upscaling tiles…';
    state.runtime.progress = 25;
    state.jobs = [
      {
        id: 'job-3',
        media_id: 'p3',
        media_name: 'p3.png',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 30,
      },
      {
        id: 'job-2',
        media_id: 'p2',
        media_name: 'p2.png',
        media_kind: 'image',
        status: 'running',
        progress: 25,
        output_path: '',
        error: '',
        created_at: 20,
      },
      {
        id: 'job-1',
        media_id: 'p1',
        media_name: 'p1.png',
        media_kind: 'image',
        status: 'interrupted',
        progress: 40,
        output_path: '',
        error: 'The desktop host stopped before the job finished.',
        created_at: 10,
      },
    ];

    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.selectMedia.mockImplementation(async (id: string) => {
      state.media = state.media.map((item) => ({ ...item, selected: item.id === id }));
    });
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);
    const user = userEvent.setup();

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toContain('Processing'),
    );
    const firstRow = document.querySelectorAll('.media-pane .media-row')[0];
    expect(firstRow?.querySelector('.queue-state')?.textContent).toBe('Interrupted');
    expect(screen.getByText('Continuing 2 queued from before LocalSR closed.')).toBeTruthy();

    // Once the resumed queue finishes, the continuing notice disappears and p1 shows Interrupted.
    state.runtime.active_job_id = '';
    state.runtime.status_title = 'Complete';
    state.runtime.status_detail = 'The output was written successfully.';
    state.runtime.last_output_path = '/out/p3.png';
    state.jobs = state.jobs.map((job) =>
      job.id === 'job-1'
        ? job
        : { ...job, status: 'completed', progress: 100, output_path: `/out/${job.media_id}.png` },
    );
    (api.listenForStateChange.mock.calls[0][0] as () => void)();

    await waitFor(() =>
      expect(screen.queryByText('Continuing 2 queued from before LocalSR closed.')).toBeNull(),
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe('Interrupted');
    expect(document.querySelector('.status-detail')?.textContent).toBe(
      'LocalSR closed before this job finished.',
    );

    await user.click(screen.getAllByRole('button', { name: /p4\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('p4.png'),
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready');

    await user.click(screen.getAllByRole('button', { name: /p1\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('p1.png'),
    );
    expect(document.querySelector('.status-copy strong')?.textContent).toBe('Interrupted');
    expect(document.querySelector('.status-detail')?.textContent).toBe(
      'LocalSR closed before this job finished.',
    );
  });

  it('does not show a previous Upscale run outcome on the Edit task after switching tasks', async () => {
    const state = readySnapshot([image('photo', true)]);
    state.settings.task = 'upscale';
    state.jobs = [
      {
        id: 'job-up',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/photo_upscaled.png',
        error: '',
        created_at: 10,
        model_id: 'localsr_quick_x4_v1',
        model_label: 'LocalSR Photo S',
      },
    ];
    state.runtime.status_title = 'Complete';
    state.runtime.status_detail = 'No faces were found.';
    state.runtime.last_output_path = '/out/photo_upscaled.png';

    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    api.saveSettings.mockImplementation(async (next: UiSettings) => {
      state.settings = structuredClone(next);
    });
    api.listMediaResults.mockResolvedValue({
      media_id: 'photo',
      results: [
        {
          job_id: 'job-up',
          completed_at: 10,
          status: 'completed',
          kind: 'upscale',
          output_path: '/out/photo_upscaled.png',
          output_name: 'photo_upscaled.png',
          available: true,
          model_id: 'localsr_quick_x4_v1',
          model_label: 'LocalSR Photo S',
          scale: 4,
          prompt: '',
          max_dimension: 0,
          stages: [
            { kind: 'upscale', model_id: 'localsr_quick_x4_v1', model_label: 'LocalSR Photo S' },
          ],
          notes: 'No faces were found.',
          elapsed_seconds: 12,
          ui: null,
        },
      ],
      total_count: 1,
      completed_count: 1,
      available_count: 1,
      default_result_id: 'job-up',
      next_before: null,
    });

    render(App);
    const user = userEvent.setup();

    await waitFor(() => {
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Complete');
      expect(document.querySelector('.status-detail')?.textContent).toBe('No faces were found.');
    });

    // Switch to Edit: must not carry over the Upscale run's "Complete / No faces were found.".
    await chooseTask(user, /^Edit$/);
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready'),
    );
    expect(document.querySelector('.status-detail')?.textContent).not.toContain(
      'No faces were found.',
    );

    // Switching back to Upscale & restore restores the Upscale result status.
    await chooseTask(user, /^Upscale & restore$/);
    await waitFor(() => {
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Complete');
      expect(document.querySelector('.status-detail')?.textContent).toBe('No faces were found.');
    });
  });
});

describe('Square request answers', () => {
  function squareSnapshot(media: MediaItem[]): AppSnapshot {
    const snapshot = readySnapshot(media);
    snapshot.engine!.features.push('patch_preview');
    snapshot.settings = { ...snapshot.settings, task: 'upscale' };
    return snapshot;
  }
  const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
  const stateChanged = () => (api.listenForStateChange.mock.calls.at(-1)![0] as () => void)();

  it('asks again for an answer that was dropped while the plan was worked out again', async () => {
    const snapshot = squareSnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    // The first request stays unanswered until the plan has gone to loading.
    let answer: () => void = () => undefined;
    api.requestPatchPreview.mockClear();
    api.requestPatchPreview.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          answer = resolve;
        }),
    );
    await user.click(document.querySelector('.foot-preview-btn') as HTMLButtonElement);
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
    expect(api.requestPatchPreview.mock.calls[0][0]).toMatchObject({ slot: 'a', force: true });

    // The plan is worked out again (a setting the square does not use changed) ...
    const baseImpl = planFetch.defaultImpl!;
    let release: () => void = () => undefined;
    planFetch.mock.mockImplementationOnce(
      (snap, nextSettings, options) =>
        new Promise((resolve) => {
          release = () => resolve(baseImpl(snap, nextSettings, options));
        }),
    );
    const changed = structuredClone(snapshot);
    changed.settings.preview_patch_shown = !changed.settings.preview_patch_shown;
    api.refreshSnapshot.mockResolvedValue(changed);
    stateChanged();
    await pause(50);
    // ... the host answers the first request meanwhile, and the plan is ready again.
    answer();
    await pause(50);
    release();
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalledTimes(2), {
      timeout: 2000,
    });
    expect(api.requestPatchPreview.mock.calls[1][0]).toMatchObject({ slot: 'a', force: true });
  });
  it('adding a photo from the dialog keeps the square open on the photo it shows', async () => {
    const snapshot = squareSnapshot([image('photo', true)]);
    const user = await mountWith(snapshot);
    const toggle = () => document.querySelector('.foot-preview-btn') as HTMLButtonElement;
    await user.click(toggle());
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
    await waitFor(() => expect(toggle().getAttribute('aria-pressed')).toBe('true'));
    api.chooseMediaFiles.mockResolvedValueOnce(['/private/second.png']);
    const added = structuredClone(snapshot);
    added.media = [image('photo', true), image('second', false)];
    api.addMedia.mockImplementationOnce(async () => {
      api.refreshSnapshot.mockResolvedValue(structuredClone(added));
      return ['second'];
    });
    await user.click(screen.getByRole('button', { name: 'Add Media…' }));
    await waitFor(() => expect(api.addMedia).toHaveBeenCalled());
    await pause(700);
    expect(screen.getAllByText('second.png').length).toBeGreaterThan(0);
    expect(toggle().getAttribute('aria-pressed')).toBe('true');
    expect(api.setPreference).not.toHaveBeenCalledWith('preview_patch_shown', false);
  });
  it('a photo opened from outside while the square is open does not take the selection from it', async () => {
    const snapshot = squareSnapshot([image('photo', true)]);
    const current = structuredClone(snapshot);
    const user = await mountWith(snapshot);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementationOnce(async () => {
      current.media.push(image('second', false));
      return ['second'];
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    const toggle = () => document.querySelector('.foot-preview-btn') as HTMLButtonElement;
    await user.click(toggle());
    await waitFor(() => expect(toggle().getAttribute('aria-pressed')).toBe('true'));
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/second.png'], preset: null, recipe: null, auto_start: false },
      ])
      .mockResolvedValue([]);
    (api.listenForLaunchIntent.mock.calls.at(-1)![0] as () => void)();
    await waitFor(() => expect(api.addMedia).toHaveBeenCalledWith(['/private/second.png'], false));
    await pause(700);
    expect(api.selectMedia).not.toHaveBeenCalled();
    expect(toggle().getAttribute('aria-pressed')).toBe('true');
    expect(api.setPreference).not.toHaveBeenCalledWith('preview_patch_shown', false);
  });

  it('a photo opened from outside is selected as before when no square is open', async () => {
    const snapshot = squareSnapshot([image('photo', true)]);
    const current = structuredClone(snapshot);
    await mountWith(snapshot);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.addMedia.mockImplementationOnce(async () => {
      current.media.push(image('second', false));
      return ['second'];
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      current.media.forEach((item) => (item.selected = item.id === id));
    });
    api.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/private/second.png'], preset: null, recipe: null, auto_start: false },
      ])
      .mockResolvedValue([]);
    (api.listenForLaunchIntent.mock.calls.at(-1)![0] as () => void)();
    await waitFor(() => expect(api.selectMedia).toHaveBeenCalledWith('second'));
  });
  it('the preview of a few seconds does not stop itself when the host reports the running job before its row', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, { task: 'video', video_task: 'upscale', quality: 'best' });
    const current = structuredClone(snapshot);
    const user = await mountWith(snapshot);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    api.startJobs.mockImplementationOnce(async () => {
      // The host starts the job: its state change reports the running job, and only later does the
      // list of jobs carry its row.
      current.runtime.active_job_id = 'job-1';
      stateChanged();
      await pause(300);
      current.jobs = [
        {
          id: 'job-1',
          media_id: 'clip',
          media_name: 'clip.mp4',
          media_kind: 'video',
          status: 'running',
          progress: 0,
          output_path: '',
          error: '',
          created_at: 1,
        },
      ];
    });
    await user.click(document.querySelector('.foot-preview-btn') as HTMLButtonElement);
    await user.click(screen.getByRole('menuitem', { name: /A few seconds of video/ }));
    await user.click(
      within(screen.getByRole('group', { name: 'Preview section' })).getByRole('button', {
        name: 'Preview',
      }),
    );
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    await pause(700);
    expect(api.cancelJobsForMedia).not.toHaveBeenCalled();
    expect(screen.queryByRole('group', { name: 'Preview section' })).not.toBeNull();
  });
  it('an image sequence offers no square and no section: both rows are off and say why', async () => {
    const snapshot = readySnapshot([{ ...video('clip', true), image_sequence: true }]);
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, { task: 'video', video_task: 'upscale', quality: 'best' });
    const user = await mountWith(snapshot);
    await user.click(document.querySelector('.foot-preview-btn') as HTMLButtonElement);
    const row = screen.getByRole('menuitem', { name: /Square on this frame/ }) as HTMLButtonElement;
    expect(row.disabled).toBe(true);
    expect(row.getAttribute('title')).toBe('Not available for an image sequence.');
    // A section is chosen in the player, and a folder of frames does not play.
    const section = screen.getByRole('menuitem', {
      name: /A few seconds of video/,
    }) as HTMLButtonElement;
    expect(section.disabled).toBe(true);
    expect(section.getAttribute('title')).toBe('Not available for an image sequence.');
  });

  it('P on an image sequence does not open a square', async () => {
    const snapshot = readySnapshot([{ ...video('clip', true), image_sequence: true }]);
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, { task: 'video', video_task: 'upscale', quality: 'best' });
    const user = await mountWith(snapshot);
    await user.keyboard('p');
    await pause(300);
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    expect(document.querySelector('.patch-bar:not(.section-bar)')).toBeNull();
  });
  it('the preview of a few seconds downloads a missing model first, then runs, like Start', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, { task: 'video', video_task: 'upscale', quality: 'best' });
    snapshot.settings.video_interpolation = 'x2';
    snapshot.catalog.interpolation_models.forEach((model) => (model.installed = false));
    const user = await mountWith(snapshot);
    await user.click(document.querySelector('.foot-preview-btn') as HTMLButtonElement);
    await user.click(screen.getByRole('menuitem', { name: /A few seconds of video/ }));
    const bar = screen.getByRole('group', { name: 'Preview section' });
    await user.click(within(bar).getByRole('button', { name: 'Download 25 MB, then preview' }));
    await waitFor(() => expect(api.downloadModel).toHaveBeenCalledWith('rife_4_26', false));
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
  });

  it('a section preview the host refuses says why in the bar, not only in a tooltip', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, { task: 'video', video_task: 'upscale', quality: 'best' });
    const user = await mountWith(snapshot);
    api.startJobs.mockRejectedValueOnce(new Error('download and verify the selected model first'));
    await user.click(document.querySelector('.foot-preview-btn') as HTMLButtonElement);
    await user.click(screen.getByRole('menuitem', { name: /A few seconds of video/ }));
    const bar = screen.getByRole('group', { name: 'Preview section' });
    await user.click(within(bar).getByRole('button', { name: 'Preview' }));
    await within(bar).findByText('download and verify the selected model first');
  });
  it('the preview of a few seconds keeps its job when the row only reaches the list after the start answered', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, { task: 'video', video_task: 'upscale', quality: 'best' });
    const current = structuredClone(snapshot);
    const user = await mountWith(snapshot);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(current));
    const row = (status: string, error = '') => ({
      id: 'job-1',
      media_id: 'clip',
      media_name: 'clip.mp4',
      media_kind: 'video' as const,
      status: status as 'running',
      progress: 0,
      output_path: '',
      error,
      created_at: 1,
    });
    api.startJobs.mockImplementationOnce(async () => {
      // The worker reports the job as running; the answers to the refreshes lack its row.
      current.runtime.active_job_id = 'job-1';
      stateChanged();
    });
    await user.click(document.querySelector('.foot-preview-btn') as HTMLButtonElement);
    await user.click(screen.getByRole('menuitem', { name: /A few seconds of video/ }));
    const bar = () => screen.getByRole('group', { name: 'Preview section' });
    await user.click(within(bar()).getByRole('button', { name: 'Preview' }));
    await pause(400);
    expect(api.cancelJobsForMedia).not.toHaveBeenCalled();
    // The row arrives, and later the job fails: the bar, still there, says so.
    current.jobs = [row('running')];
    stateChanged();
    await pause(300);
    current.runtime.active_job_id = '';
    current.jobs = [row('failed', 'Out of memory')];
    stateChanged();
    await within(bar()).findByText('Preview failed.');
    expect(api.cancelJobsForMedia).not.toHaveBeenCalled();
  });
  it('a square on a video frame asks for that frame, and asks again for an answer dropped while the plan was worked out again', async () => {
    const snapshot = readySnapshot([video('clip', true)]);
    snapshot.engine!.features.push('patch_preview');
    Object.assign(snapshot.settings, {
      task: 'video',
      video_task: 'upscale',
      quality: 'best',
      selected_video_model_id: 'frame_by_frame',
    });
    const user = await mountWith(snapshot);
    let answer: () => void = () => undefined;
    api.requestPatchPreview.mockClear();
    api.requestPatchPreview.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          answer = resolve;
        }),
    );
    await user.click(document.querySelector('.foot-preview-btn') as HTMLButtonElement);
    await user.click(screen.getByRole('menuitem', { name: /Square on this frame/ }));
    await waitFor(() => expect(api.requestPatchPreview).toHaveBeenCalled());
    expect(api.requestPatchPreview.mock.calls[0][0]).toMatchObject({
      mediaId: 'clip',
      slot: 'a',
      frameIndex: 0,
      force: true,
    });
    const baseImpl = planFetch.defaultImpl!;
    let release: () => void = () => undefined;
    planFetch.mock.mockImplementationOnce(
      (snap, nextSettings, options) =>
        new Promise((resolve) => {
          release = () => resolve(baseImpl(snap, nextSettings, options));
        }),
    );
    const changed = structuredClone(snapshot);
    changed.settings.preview_patch_shown = !changed.settings.preview_patch_shown;
    api.refreshSnapshot.mockResolvedValue(changed);
    stateChanged();
    await pause(50);
    answer();
    await pause(50);
    release();
    await waitFor(() => expect(api.requestPatchPreview.mock.calls.length).toBeGreaterThan(1), {
      timeout: 2000,
    });
    expect(api.requestPatchPreview.mock.calls.at(-1)![0]).toMatchObject({
      mediaId: 'clip',
      frameIndex: 0,
      force: true,
    });
  });
});

describe('ui3 fixes', () => {
  it('disables Start while Custom size is invalid and never runs a stale size', async () => {
    const snapshot = readySnapshot([
      { ...image('cmyk', true), name: 'cmyk.jpg', width: 480, height: 360 },
      { ...image('other'), name: 'other.jpg', width: 480, height: 360 },
    ]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.target_size = { kind: 'long_edge', pixels: 17 };
    keepSavedSettings(snapshot);
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('radio', { name: 'Custom' }));
    const edgeField = await screen.findByRole('textbox', { name: 'Long edge' });
    const onlyOne = () =>
      screen.getByRole('button', { name: 'Only this one' }) as HTMLButtonElement;
    const upscaleAll = () =>
      screen.getByRole('button', { name: 'Upscale all 2' }) as HTMLButtonElement;
    const reason = 'The size must be from 1 to 65535 pixels.';

    for (const bad of ['-5', '99999999', 'abc']) {
      await user.clear(edgeField);
      await user.type(edgeField, bad);
      expect(onlyOne().disabled).toBe(true);
      expect(upscaleAll().disabled).toBe(true);
      expect(onlyOne().title).toBe(reason);
      expect(upscaleAll().title).toBe(reason);
      await user.click(onlyOne());
      expect(api.startJobs).not.toHaveBeenCalled();
      edgeField.focus();
      await user.keyboard('{Enter}');
      expect(onlyOne().disabled).toBe(true);
      expect(upscaleAll().disabled).toBe(true);
      expect(onlyOne().title).toBe(reason);
      expect(upscaleAll().title).toBe(reason);
    }

    await user.clear(edgeField);
    await user.type(edgeField, '2500');
    expect(onlyOne().disabled).toBe(false);
    await fireEvent.click(onlyOne());
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
    expect(api.startJobs.mock.calls[0][0].target_size).toEqual({
      kind: 'long_edge',
      pixels: 2500,
    });
  });

  it('shows Invalid size in the Upscale head, plan line and status bar while Custom size is invalid', async () => {
    const snapshot = readySnapshot([
      { ...image('square', true), name: 'square.png', width: 512, height: 512 },
    ]);
    snapshot.settings.task = 'upscale';
    snapshot.settings.target_size = { kind: 'long_edge', pixels: 2500 };
    keepSavedSettings(snapshot);
    const user = await mountWith(snapshot);

    await user.click(screen.getByRole('radio', { name: 'Custom' }));
    const edgeField = await screen.findByRole('textbox', { name: 'Long edge' });
    await user.clear(edgeField);
    await user.type(edgeField, 'abc');

    const head = () =>
      document
        .querySelector('section[aria-label="Upscale"] .panel-head-value')
        ?.textContent?.trim();
    const detail = () => document.querySelector('.status-detail')?.textContent?.trim();
    const planTitle = () => document.querySelector('.foot-plan')?.getAttribute('title');

    await waitFor(() => expect(head()).toBe('512×512 → Invalid size'));
    expect(detail()).toContain('Invalid size');
    expect(detail()).toContain('The size must be from 1 to 65535 pixels.');
    expect(detail()).not.toContain('2500');
    expect(detail()).not.toContain('2048');
    expect(planTitle()).toContain('Invalid size');
    expect(planTitle()).not.toContain('2500');

    await user.clear(edgeField);
    await user.type(edgeField, '2000{Enter}');
    await waitFor(() => expect(head()).toBe('512×512 → 2000 × 2000'));
    expect(detail()).toContain('512 × 512 → 2000 × 2000');
  });

  it('does not trigger global shortcuts when Format select or other form controls have focus', async () => {
    const snapshot = readySnapshot([image('first', true), image('second')]);
    snapshot.engine!.features.push('patch_preview');
    keepSavedSettings(snapshot);
    const user = await mountWith(snapshot);

    const outputTrigger = document.querySelector('.enhance-pane .foot-output') as HTMLButtonElement;
    if (outputTrigger) await user.click(outputTrigger);
    const formatSelect = screen.getByRole('combobox', { name: 'Format' }) as HTMLSelectElement;
    const metaCheck = screen.getByRole('checkbox', {
      name: /Preserve safe metadata/,
    }) as HTMLInputElement;

    formatSelect.focus();
    for (const key of ['Enter', 'p', ' ', 'Delete', 'Backspace', 'm', 'ArrowDown']) {
      await fireEvent.keyDown(formatSelect, { key });
    }
    metaCheck.focus();
    for (const key of ['Enter', 'p', 'Delete', 'Backspace', 'm']) {
      await fireEvent.keyDown(metaCheck, { key });
    }
    expect(api.startJobs).not.toHaveBeenCalled();
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    expect(api.removeMedia).not.toHaveBeenCalled();
    expect(document.querySelector('.patch-bar')).toBeNull();
  });

  it('hides the Audio noise row for photos while keeping it for videos', async () => {
    const photoSnap = readySnapshot([image('photo', true)]);
    photoSnap.settings.task = 'upscale';
    photoSnap.settings.video_clean_audio = true;
    await mountWith(photoSnap);
    expect(screen.queryByRole('checkbox', { name: 'Audio noise' })).toBeNull();
    expect(document.querySelector('[data-step="audio_denoise"]')).toBeNull();

    cleanup();
    const videoSnap = readySnapshot([video('clip', true)]);
    videoSnap.settings.task = 'video';
    videoSnap.settings.video_clean_audio = true;
    await mountWith(videoSnap);
    expect(screen.getByRole('checkbox', { name: 'Audio noise' })).toBeTruthy();
  });

  it('disables Preview with the file’s reason on a damaged input, matching Start, and ignores key p', async () => {
    const broken: MediaItem = {
      ...image('truncated', true),
      name: 'truncated.jpg',
      width: 0,
      height: 0,
      preview_data_url: '',
      probe_status: 'failed',
      error: 'truncated.jpg is damaged or is not a picture format LocalSR can read.',
    };
    const snapshot = readySnapshot([broken, image('good')]);
    snapshot.engine!.features.push('patch_preview');
    const user = await mountWith(snapshot);

    const expectedReason =
      '“truncated.jpg” cannot be processed: truncated.jpg is damaged or is not a picture format LocalSR can read.';
    const onlyOne = screen.getByRole('button', { name: 'Only this one' }) as HTMLButtonElement;
    const previewBtn = document.querySelector('.foot-preview-btn') as HTMLButtonElement;
    expect(onlyOne.disabled).toBe(true);
    expect(onlyOne.title).toBe(expectedReason);
    expect(previewBtn).toBeTruthy();
    expect(previewBtn.disabled).toBe(true);
    expect(previewBtn.title).toBe(expectedReason);

    await user.keyboard('p');
    expect(api.requestPatchPreview).not.toHaveBeenCalled();
    expect(document.querySelector('.patch-bar')).toBeNull();

    cleanup();
    const brokenVideo: MediaItem = {
      ...video('broken_clip', true),
      name: 'broken_clip.mp4',
      width: 0,
      height: 0,
      frame_count: 0,
      fps: 0,
      duration_seconds: 0,
      preview_data_url: '',
      probe_status: 'failed',
      error: 'broken_clip.mp4 could not be decoded.',
    };
    const videoSnap = readySnapshot([brokenVideo]);
    videoSnap.engine!.features.push('patch_preview');
    videoSnap.settings.task = 'video';
    await mountWith(videoSnap);
    const videoPreviewBtn = document.querySelector('.foot-preview-btn') as HTMLButtonElement;
    expect(videoPreviewBtn).toBeTruthy();
    expect(videoPreviewBtn.disabled).toBe(true);
    expect(videoPreviewBtn.title).toBe(
      '“broken_clip.mp4” cannot be processed: broken_clip.mp4 could not be decoded.',
    );
  });

  it('explains why a running item cannot be removed when Remove is clicked', async () => {
    const snapshot = readySnapshot([
      { ...image('two_faces', true), name: 'two_faces.jpg' },
      image('other'),
    ]);
    snapshot.jobs = [
      {
        id: 'job-running',
        media_id: 'two_faces',
        media_name: 'two_faces.jpg',
        media_kind: 'image',
        status: 'running',
        progress: 42,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    snapshot.runtime.active_job_id = 'job-running';
    snapshot.runtime.progress = 42;
    const user = await mountWith(snapshot);

    const removeBtn = screen.getByRole('button', { name: 'Remove two_faces.jpg' });
    expect(removeBtn.getAttribute('aria-disabled')).toBe('true');
    await user.click(removeBtn);
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('Could not remove the item');
    expect(dialog.textContent).toContain(
      'Cannot remove while it is running. Cancel the run instead.',
    );
    expect(api.removeMedia).not.toHaveBeenCalled();
  });
});

describe('video3 regressions', () => {
  it('F1: keeps video progress percent and ETA when video_frame_started follows video_tile_progress in the same pulse window', async () => {
    const snap = readySnapshot([video('clip', true)]);
    snap.settings.task = 'video';
    snap.runtime.active_job_id = 'video-job-1';
    snap.jobs = [
      {
        id: 'video-job-1',
        media_id: 'clip',
        media_name: 'clip.mp4',
        media_kind: 'video',
        status: 'running',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    await mountWith(snap);
    const deliver = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    // Tile 1/1 finishes for frame 28 (with a real ETA), then frame 29 starts 2 ms later
    // inside the 100 ms pulse window. Neither progress nor ETA may be dropped.
    deliver({
      type: 'video_tile_progress',
      data: {
        job_id: 'video-job-1',
        frame_index: 28,
        total_frames: 300,
        completed_tiles: 1,
        total_tiles: 1,
        elapsed_seconds: 12,
        estimated_remaining_seconds: 110,
        active_tile_size: 256,
      },
    });
    deliver({
      type: 'video_frame_started',
      data: {
        job_id: 'video-job-1',
        frame_index: 29,
        total_frames: 300,
      },
    });
    await waitFor(() => {
      const strong = document.querySelector('.status-copy strong')?.textContent ?? '';
      const detail = document.querySelector('.status-detail')?.textContent ?? '';
      expect(strong).toContain('10%');
      expect(detail).toContain('Frame 30 of 300');
      expect(detail).toContain('ETA');
      expect(detail).not.toContain('measuring first tile');
    });
  });

  it('F4: names a queued selection as such while a different file is running', async () => {
    const snap = readySnapshot([
      { ...video('running-clip', false), name: 'running.mp4' },
      { ...video('queued-clip', true), name: 'queued.mp4' },
    ]);
    snap.settings.task = 'video';
    snap.runtime.active_job_id = 'job-running';
    snap.jobs = [
      {
        id: 'job-running',
        media_id: 'running-clip',
        media_name: 'running.mp4',
        media_kind: 'video',
        status: 'running',
        progress: 25,
        output_path: '',
        error: '',
        created_at: 1,
      },
      {
        id: 'job-queued',
        media_id: 'queued-clip',
        media_name: 'queued.mp4',
        media_kind: 'video',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 2,
      },
    ];
    await mountWith(snap);
    expect(screen.queryByRole('button', { name: 'Cancel runs for this file' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Take selected out of queue' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy();
  });

  it('F3: shows Stopped, kept in the status bar when returning to a kept partial video after another job ran', async () => {
    const snap = readySnapshot([
      { ...video('kept-clip', true), name: 'real_25_audio.mp4', duration_seconds: 12, fps: 25 },
      { ...video('other-clip', false), name: 'other.mp4', duration_seconds: 2, fps: 30 },
    ]);
    snap.settings.task = 'video';
    snap.engine!.features.push('result_history');
    snap.runtime.status_title = 'Complete';
    snap.runtime.last_output_path = '/out/other_2x.mp4';
    snap.jobs = [
      {
        id: 'kept-1',
        media_id: 'kept-clip',
        media_name: 'real_25_audio.mp4',
        media_kind: 'video',
        status: 'completed',
        progress: 100,
        output_path: '/out/real_25_audio_partial_0m04s.mp4',
        error: 'Stopped, kept 0:04',
        created_at: 1,
        elapsed_seconds: 54,
      },
      {
        id: 'other-1',
        media_id: 'other-clip',
        media_name: 'other.mp4',
        media_kind: 'video',
        status: 'completed',
        progress: 100,
        output_path: '/out/other_2x.mp4',
        error: '',
        created_at: 2,
        elapsed_seconds: 10,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(snap));
    api.listAllMediaResults.mockResolvedValue([
      {
        media_id: 'kept-clip',
        total_count: 1,
        completed_count: 1,
        available_count: 1,
        default_result_id: 'kept-1',
        next_before: null,
        results: [
          {
            job_id: 'kept-1',
            completed_at: 1,
            available: true,
            status: 'completed',
            kind: 'video',
            output_path: '/out/real_25_audio_partial_0m04s.mp4',
            output_name: 'real_25_audio_partial_0m04s.mp4',
            size_bytes: 1024,
            model_id: 'span_photo_x4',
            model_label: 'LocalSR Photo S',
            output_duration_seconds: 4,
            output_fps: 25,
            partial: true,
            kept_seconds: 4,
            kept_frames: 100,
            finished_tiles: [],
            total_tiles: 0,
            scale: 2,
            prompt: '',
            max_dimension: 0,
            stages: [],
            notes: 'Stopped, kept 0:04',
            elapsed_seconds: 54,
            device: 'cpu',
            neural_engine: false,
            ui: { quality: 'quick', content: 'photo', recipe_name: '', fixes: [] },
            section: false,
          },
        ],
      },
    ]);
    render(App);
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Stopped, kept 0:04'),
    );
  });

  it('F9: preserves a manual Content selection across restart instead of reverting to Auto-detected content', async () => {
    window.localStorage?.removeItem('localsr.manualContentByMedia.v1');
    onTestFinished(() => {
      window.localStorage?.removeItem('localsr.manualContentByMedia.v1');
    });
    const oldClip = {
      ...video('old-clip', true),
      name: 'interlaced_tff.mp4',
      width: 720,
      height: 576,
      fps: 25,
      field_order: 'tff' as const,
    };
    const makeSnap = (content: UiSettings['content']) => {
      const snap = readySnapshot([oldClip]);
      snap.settings.task = 'video';
      snap.settings.content = content;
      snap.settings.auto_detect_content = true;
      return snap;
    };

    // First session: interlaced SD video auto-detects as Old video, user manually picks Video (photo).
    const firstSnap = makeSnap('old_video');
    const user = await mountWith(firstSnap);
    keepSavedSettings(firstSnap);
    const select = (await screen.findByLabelText('Content')) as HTMLSelectElement;
    await user.selectOptions(select, 'photo');
    await waitFor(() => expect(select.value).toBe('photo'));
    cleanup();

    // Restart: persisted settings have content='photo'. Auto-detect must NOT overwrite it back to Old video (Auto).
    api.saveSettings.mockClear();
    const secondSnap = makeSnap('photo');
    api.bootstrap.mockResolvedValue(structuredClone(secondSnap));
    keepSavedSettings(secondSnap);
    render(App);
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent ?? '').toMatch(/^Ready/),
    );
    await new Promise((resolve) => setTimeout(resolve, 100));
    const selectAfter = (await screen.findByLabelText('Content')) as HTMLSelectElement;
    expect(selectAfter.value).toBe('photo');
    expect(selectAfter.options[selectAfter.selectedIndex]?.textContent).not.toContain('(Auto)');
    expect(
      api.saveSettings.mock.calls.some(([saved]) => (saved as UiSettings).content === 'old_video'),
    ).toBe(false);
  });
});

describe('Status line and row state after stops and damaged batches', () => {
  it('ties Cancelled and Stopped notes to the stopped file and clears Stopped after Clear', async () => {
    const state = readySnapshot([image('first', true), image('fresh', false)]);
    state.settings.task = 'upscale';
    state.settings.batch_mode = false;
    state.runtime.active_job_id = 'job-1';
    state.runtime.status_title = 'Cancelling';
    state.jobs = [
      {
        id: 'job-1',
        media_id: 'first',
        media_name: 'first.png',
        media_kind: 'image',
        status: 'cancelling',
        progress: 20,
        output_path: '',
        error: '',
        created_at: 100,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.selectMedia.mockImplementation(async (id: string) => {
      state.media = state.media.map((item) => ({ ...item, selected: item.id === id }));
    });
    api.clearMedia.mockImplementation(async () => {
      state.media = [];
      state.jobs = [];
      state.runtime.status_title = 'Ready';
      state.runtime.status_detail = 'The isolated inference engine is ready.';
      state.runtime.last_output_path = '';
    });
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);
    const user = userEvent.setup();
    const strong = () => document.querySelector('.status-copy strong')?.textContent ?? '';
    const detail = () => document.querySelector('.status-detail')?.textContent ?? '';

    await waitFor(() => expect(strong()).toBe('Stopping…'));
    state.runtime.active_job_id = '';
    state.runtime.status_title = 'Cancelled';
    state.runtime.status_detail = 'Temporary output was cleaned up.';
    state.jobs = [
      { ...state.jobs[0], status: 'cancelled', progress: 0, error: 'Cancelled by the user.' },
    ];
    (api.listenForStateChange.mock.calls[0][0] as () => void)();

    await waitFor(() => expect(strong()).toBe('Cancelled'));
    expect(detail()).toBe('Stopped. 0 of 1 finished.');

    // Selecting a photo that never ran must not inherit Cancelled or Stopped.
    await user.click(screen.getAllByRole('button', { name: /fresh\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('fresh.png'),
    );
    expect(strong()).toBe('Ready');
    expect(detail()).toContain('640 × 480 →');
    expect(detail()).not.toContain('Stopped.');
    const firstRow = document.querySelectorAll('.media-pane .media-row')[0];
    expect(firstRow?.querySelector('.queue-state')?.textContent).toBe('Cancelled');

    // Returning to the cancelled photo shows its Cancelled status again.
    await user.click(screen.getAllByRole('button', { name: /first\.png/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('first.png'),
    );
    expect(strong()).toBe('Cancelled');
    expect(detail()).toBe('Stopped. 0 of 1 finished.');

    // Now stop a run keeping the unfinished part, then Clear + open a new folder.
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    state.runtime.active_job_id = 'job-2';
    state.runtime.status_title = 'Cancelling';
    state.jobs = [
      {
        id: 'job-2',
        media_id: 'first',
        media_name: 'first.png',
        media_kind: 'image',
        status: 'cancelling',
        progress: 30,
        output_path: '',
        error: '',
        created_at: 200,
      },
    ];
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() => expect(strong()).toBe('Stopping…'));

    state.runtime.active_job_id = '';
    state.runtime.status_title = 'Stopped, kept 12 of 40 tiles';
    state.runtime.last_output_path = '/out/first_partial.png';
    state.jobs = [
      {
        ...state.jobs[0],
        status: 'completed',
        progress: 100,
        output_path: '/out/first_partial.png',
      },
    ];
    emitWorker({
      type: 'job_completed',
      data: {
        job_id: 'job-2',
        media_id: 'first',
        output_path: '/out/first_partial.png',
        partial: true,
        finished_tiles: Array.from({ length: 12 }, (_, i) => [i * 256, 0, 256, 256]),
        total_tiles: 40,
      },
    });
    await waitFor(() => expect(detail()).toBe('Stopped. 0 of 1 finished, 1 kept unfinished.'));

    const mediaPane = document.querySelector('aside.media-pane') as HTMLElement;
    await user.click(within(mediaPane).getByRole('button', { name: 'Clear' }));
    const confirm = await screen.findByRole('dialog');
    await user.click(within(confirm).getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(api.clearMedia).toHaveBeenCalledTimes(1));

    state.media = [image('folder-photo', true)];
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() =>
      expect(document.querySelector('.preview-header')?.textContent).toContain('folder-photo.png'),
    );
    expect(strong()).toBe('Ready');
    expect(detail()).toContain('640 × 480 →');
    expect(detail()).not.toContain('Stopped.');
  });

  it('hides Reveal, Open and Use as input after Cancel or Discard even when an earlier output exists', async () => {
    const state = readySnapshot([image('photo', true)]);
    let generation = 0;
    state.runtime.comparison_pair = {
      media_id: '',
      generation: 0,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
      if (!pair) return;
      generation += 1;
      const slot = (target: string) =>
        target === 'original'
          ? { target_id: target, preview_data_url: '', width: 640, height: 480 }
          : {
              target_id: target,
              preview_data_url: `data:image/jpeg;base64,${target}`,
              width: 2560,
              height: 1920,
              preview_width: 2048,
              preview_height: 1536,
            };
      state.runtime.comparison_pair = {
        media_id: mediaId,
        generation,
        showing: slot(pair.showing),
        against: slot(pair.against),
      };
    });
    state.settings.task = 'upscale';
    state.jobs = [
      {
        id: 'job-1',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/job-1.png',
        error: '',
        created_at: 1,
      },
    ];
    const savedRow = row('job-1', { output_path: '/out/job-1.png', output_name: 'job-1.png' });
    const mediaHistory = historyOf('photo', [savedRow]);
    api.listMediaResults.mockResolvedValue(mediaHistory);
    api.listAllMediaResults.mockResolvedValue([mediaHistory]);
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);
    const user = userEvent.setup();

    expect(await screen.findByRole('button', { name: 'Reveal' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Open' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Use as input' })).toBeTruthy();
    await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());

    // Start a second run on the same photo and cancel/discard it: nothing was saved for this run.
    const emitWorker = api.listenForWorker.mock.calls[0][0] as (message: WorkerEnvelope) => void;
    state.runtime.active_job_id = 'job-2';
    state.runtime.status_title = 'Cancelling';
    state.jobs = [
      {
        id: 'job-2',
        media_id: 'photo',
        media_name: 'photo.png',
        media_kind: 'image',
        status: 'cancelling',
        progress: 15,
        output_path: '',
        error: '',
        created_at: 500,
      },
      ...state.jobs,
    ];
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Stopping…'),
    );
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Use as input' })).toBeNull();

    state.runtime.active_job_id = '';
    state.runtime.status_title = 'Cancelled';
    state.runtime.status_detail = 'Temporary output was cleaned up.';
    state.jobs = [
      { ...state.jobs[0], status: 'cancelled', progress: 0, error: 'Cancelled by the user.' },
      state.jobs[1],
    ];
    emitWorker({ type: 'job_cancelled', data: { job_id: 'job-2' } });
    (api.listenForStateChange.mock.calls[0][0] as () => void)();

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Cancelled'),
    );
    expect(screen.queryByRole('button', { name: 'Reveal' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Use as input' })).toBeNull();

    // Explicitly choosing the earlier saved output in Outputs shows it as Complete with its actions.
    await user.click(screen.getByRole('tab', { name: /Outputs/ }));
    await user.click(await screen.findByRole('button', { name: 'Show job-1, photo.png' }));
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Complete'),
    );
    expect(screen.getByRole('button', { name: 'Reveal' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Open' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Use as input' })).toBeTruthy();
  });

  it('shows the damaged file reason in the status bar instead of 0 × 0 → 0 × 0 before and after a batch', async () => {
    const reason = 'damaged.jpg is damaged or is not a picture format LocalSR can read.';
    const damaged: MediaItem = {
      ...image('damaged', true),
      name: 'damaged.jpg',
      width: 0,
      height: 0,
      preview_data_url: '',
      probe_status: 'failed',
      error: reason,
    };
    const state = readySnapshot([damaged, image('good', false)]);
    state.settings.task = 'upscale';
    state.settings.batch_mode = true;
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.selectMedia.mockImplementation(async (id: string) => {
      state.media = state.media.map((item) => ({ ...item, selected: item.id === id }));
    });
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toBe(reason);
    expect(document.querySelector('.status-detail')?.textContent).not.toContain('0 × 0');

    // After the batch finishes on the readable file, selecting the damaged row still shows its reason.
    state.jobs = [
      {
        id: 'job-good',
        media_id: 'good',
        media_name: 'good.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/good.png',
        error: '',
        created_at: 50,
      },
    ];
    state.runtime.status_title = 'Complete';
    state.runtime.status_detail = 'The output was written successfully.';
    state.runtime.last_output_path = '/out/good.png';
    (api.listenForStateChange.mock.calls[0][0] as () => void)();

    await waitFor(() => {
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready');
      expect(document.querySelector('.status-detail')?.textContent).toBe(reason);
    });
  });

  it('shows the damaged selected file error in the status bar even when batch_mode is off or it is the only file', async () => {
    const reason = 'truncated.jpg is damaged or is not a picture format LocalSR can read.';
    const truncated: MediaItem = {
      ...image('truncated', true),
      name: 'truncated.jpg',
      width: 0,
      height: 0,
      preview_data_url: '',
      probe_status: 'failed',
      error: reason,
    };
    const state = readySnapshot([truncated, image('good', false)]);
    state.settings.task = 'upscale';
    state.settings.batch_mode = false;
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toBe(reason);

    cleanup();
    const solo = readySnapshot([truncated]);
    solo.settings.task = 'upscale';
    solo.settings.batch_mode = false;
    api.bootstrap.mockResolvedValue(structuredClone(solo));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(solo));
    render(App);

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Ready'),
    );
    expect(document.querySelector('.status-detail')?.textContent).toBe(reason);
  });

  it('recovers from a transient pair request failure after cancelling one photo in a batch instead of keeping Loading forever', async () => {
    const four = { ...image('four_children', true), name: 'four_children.jpg' };
    const grey = { ...image('grey', false), name: 'grey.jpg' };
    const state = readySnapshot([four, grey]);
    state.settings.task = 'upscale';
    state.runtime.comparison_pair = {
      media_id: '',
      generation: 3,
      showing: { target_id: '', preview_data_url: '' },
      against: { target_id: '', preview_data_url: '' },
    };
    state.runtime.active_job_id = 'job-four-new';
    state.jobs = [
      {
        id: 'job-grey',
        media_id: 'grey',
        media_name: 'grey.jpg',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 20,
      },
      {
        id: 'job-four-new',
        media_id: 'four_children',
        media_name: 'four_children.jpg',
        media_kind: 'image',
        status: 'running',
        progress: 10,
        output_path: '',
        error: '',
        created_at: 19,
      },
      {
        id: 'job-four-prev',
        media_id: 'four_children',
        media_name: 'four_children.jpg',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/four_prev.png',
        error: '',
        created_at: 1,
      },
    ];
    let generation = 3;
    let transientFailure = true;
    api.requestImageComparison.mockImplementation(async (mediaId, pair) => {
      if (!pair) return;
      if (transientFailure) {
        transientFailure = false;
        throw new Error('the inference engine is restarting');
      }
      generation += 1;
      state.runtime.comparison_pair = {
        media_id: mediaId,
        generation,
        showing: {
          target_id: pair.showing,
          preview_data_url: `data:image/jpeg;base64,${pair.showing}`,
          width: 2560,
          height: 1920,
          preview_width: 2048,
          preview_height: 1536,
        },
        against: { target_id: 'original', preview_data_url: '', width: 640, height: 480 },
      };
    });
    api.listMediaResults.mockImplementation(async (mediaId: string) =>
      mediaId === 'four_children'
        ? historyOf('four_children', [row('job-four-prev', { model_label: 'SPAN ×4' })])
        : historyOf(
            'grey',
            state.jobs.some((j) => j.id === 'job-grey' && j.status === 'completed')
              ? [row('job-grey', { model_label: 'SPAN ×4' })]
              : [],
          ),
    );
    api.selectMedia.mockImplementation(async (id: string) => {
      state.media = state.media.map((item) => ({ ...item, selected: item.id === id }));
    });
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);
    const user = userEvent.setup();
    await waitFor(() => expect(api.listenForStateChange).toHaveBeenCalled());

    // Cancel four_children during step 1; the first pair request hits a restarting engine.
    state.runtime.active_job_id = 'job-grey';
    state.jobs = state.jobs.map((job) =>
      job.id === 'job-four-new'
        ? { ...job, status: 'cancelled', progress: 0 }
        : job.id === 'job-grey'
          ? { ...job, status: 'running', progress: 25 }
          : job,
    );
    (api.listenForStateChange.mock.calls[0][0] as () => void)();
    await waitFor(() => expect(api.requestImageComparison).toHaveBeenCalledTimes(1));
    // Must not get stuck showing "Loading SPAN ×4…" / "Creating preview" on error.
    await waitFor(() => {
      expect(screen.queryByText(/Loading SPAN/)).toBeNull();
      expect(screen.queryByText('Creating preview')).toBeNull();
    });

    // Now the batch finishes on grey.jpg and state refreshes with a ready engine: both load cleanly.
    state.runtime.active_job_id = '';
    state.runtime.status_title = 'Complete';
    state.runtime.last_output_path = '/out/grey.png';
    state.jobs = state.jobs.map((job) =>
      job.id === 'job-grey'
        ? { ...job, status: 'completed', progress: 100, output_path: '/out/grey.png' }
        : job,
    );
    (api.listenForStateChange.mock.calls[0][0] as () => void)();

    await waitFor(() =>
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain(
        'job-four-prev',
      ),
    );
    expect(screen.queryByText(/Loading SPAN/)).toBeNull();

    await user.click(screen.getAllByRole('button', { name: /grey\.jpg/i })[0]);
    await waitFor(() =>
      expect(document.querySelector('.result-image')?.getAttribute('src')).toContain('job-grey'),
    );
    expect(screen.queryByText(/Loading SPAN/)).toBeNull();
    expect(screen.queryByText('Creating preview')).toBeNull();
  });

  it('recomputes the status-bar plan line when Custom size replaces 4×', async () => {
    const state = readySnapshot([{ ...image('photo', true), width: 6000, height: 4000 }]);
    Object.assign(state.settings, {
      task: 'upscale',
      output_scale: 4,
      output_format: 'png',
      target_size: null,
    });
    const user = await mountWith(state);

    const detail = () => document.querySelector('.status-detail')?.textContent?.trim() ?? '';
    await waitFor(() => expect(detail()).toContain('6000 × 4000 → 24000 × 16000 · 4×'));

    // Switching to Custom size must update the status-bar plan line instead of staying at 24000 × 16000 · 4×.
    await user.click(screen.getByRole('radio', { name: 'Custom' }));
    const pixels = await screen.findByLabelText('Long edge');
    await user.clear(pixels);
    await user.type(pixels, '12000');
    await user.keyboard('{Enter}');

    await waitFor(() => {
      expect(detail()).toContain('6000 × 4000 → 12000 × 8000 · 2×');
      expect(detail()).not.toContain('24000 × 16000');
    });

    // Switching to a downscale custom size shows the resized dimensions.
    await user.clear(pixels);
    await user.type(pixels, '3000');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(detail()).toContain('6000 × 4000 → 3000 × 2000 · resize'));
  });

  it('blames unpainted marks rather than an unreadable file on Restore all 0 when Dust & scratches has nothing painted', async () => {
    const unreadable = {
      ...image('bad', false),
      probe_status: 'failed' as const,
      error: 'Could not read bad.png.',
      width: 0,
      height: 0,
    };
    const state = readySnapshot([image('good1', true), image('good2', false), unreadable]);
    state.engine!.features.push('image_repair', 'stage_params_and_masks');
    Object.assign(state.settings, {
      task: 'denoise',
      output_scale: 1,
      selected_model_id: '',
      fix_stages: [],
      step_stages: [{ step: 'repair' }],
    });
    await mountWith(state);

    const allButton = (await screen.findByRole('button', {
      name: 'Restore all 0',
    })) as HTMLButtonElement;
    expect(allButton.disabled).toBe(true);
    expect(allButton.title).toBe(
      'Nothing to run. Paint over the marks first, or pick another fix.',
    );
    expect(allButton.title).not.toContain('bad.png');
  });

  it('failed export shows a plain failure sentence instead of written successfully and hides Reveal, Open, and Use as input', async () => {
    const rawFfmpegError =
      'External FFmpeg failed during external_encode: [libx265 @ 0x55a123] Cannot open libx265 encoder [vost#0:0/libx265 @ 0x55a456] Error while opening encoder - maybe incorrect parameters. Conversion failed!';
    const clip = video('clip', true);
    const other = image('other', false);
    const state = readySnapshot([clip, other]);
    state.settings.task = 'video';
    state.jobs = [
      {
        id: 'job-fail',
        media_id: 'clip',
        media_name: 'clip.mp4',
        media_kind: 'video',
        status: 'failed',
        progress: 0,
        output_path: '',
        error: rawFfmpegError,
        created_at: 20,
      },
      {
        id: 'job-old',
        media_id: 'clip',
        media_name: 'clip.mp4',
        media_kind: 'video',
        status: 'completed',
        progress: 100,
        output_path: '/out/clip_old.mp4',
        error: '',
        created_at: 10,
      },
    ];
    state.runtime.status_title = 'Could not finish';
    state.runtime.status_detail = rawFfmpegError;
    state.runtime.last_output_path = '/out/other.png';
    api.listAllMediaResults.mockResolvedValue([
      historyOf('clip', [
        row('job-old', {
          output_path: '/out/clip_old.mp4',
          output_name: 'clip_old.mp4',
          available: true,
        }),
      ]),
    ]);
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);

    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).toBe('Could not finish'),
    );
    const detailEl = document.querySelector('.status-detail') as HTMLElement;
    expect(detailEl.textContent).not.toContain('The output was written successfully.');
    expect(detailEl.textContent).not.toContain('[libx265');
    expect(detailEl.textContent).not.toContain('0x55a');
    expect(detailEl.getAttribute('title')).not.toContain('[libx265');
    expect(detailEl.textContent?.trim()).toBe(
      'FFmpeg could not encode the video; try another codec or format.',
    );

    // Reveal, Open, and Use as input must not be offered for a failed export.
    expect(screen.queryByRole('button', { name: /Reveal|Show in/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Open$/i })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Use as input' })).toBeNull();

    // Queue row tooltip must also be the plain sentence, not raw ffmpeg stderr.
    const rowStatus = document.querySelector('.media-row .queue-state.failed') as HTMLElement;
    expect(rowStatus?.textContent).toBe('Could not finish');
    expect(rowStatus?.getAttribute('title')).not.toContain('[libx265');
    expect(rowStatus?.getAttribute('title')).toBe(
      'FFmpeg could not encode the video; try another codec or format.',
    );
  });

  it('refuses WebP above 16383 px at native 4× scale per scope and counts failures when a batch finishes with a failed item', async () => {
    const small = { ...image('small', true), width: 1000, height: 1000 };
    const big = { ...image('big', false), width: 6000, height: 4000 };
    const state = readySnapshot([small, big]);
    Object.assign(state.settings, {
      task: 'upscale',
      output_scale: 4,
      output_format: 'webp',
      target_size: null,
    });
    api.selectMedia.mockImplementation(async (id: string) => {
      state.media = state.media.map((item) => ({ ...item, selected: item.id === id }));
    });
    const user = await mountWith(state);
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));

    // Selected photo is 1000 × 1000 (4000 px at 4× <= 16383): Only this one stays enabled.
    const oneBtn = (await screen.findByRole('button', {
      name: 'Only this one',
    })) as HTMLButtonElement;
    const allBtn = (await screen.findByRole('button', {
      name: 'Upscale all 2',
    })) as HTMLButtonElement;
    expect(oneBtn.disabled).toBe(false);
    // Batch includes big.png (24000 × 16000 at 4× > 16383): Upscale all 2 is refused up front.
    expect(allBtn.disabled).toBe(true);
    expect(allBtn.title).toContain('16383');
    expect(allBtn.title).toContain('24000 × 16000');
    const statusNotes = () =>
      Array.from(document.querySelectorAll('.status-bar .status-note')).map(
        (el) => el.textContent?.trim() ?? '',
      );
    expect(statusNotes().some((text) => text.includes('16383') && text.includes('big.png'))).toBe(
      true,
    );

    // Selecting the 24 MP photo refuses Only this one as well.
    await user.click(screen.getAllByRole('button', { name: /big\.png/i })[0]);
    await waitFor(() => expect(oneBtn.disabled).toBe(true));
    expect(oneBtn.title).toContain('16383');

    // When a batch runs and finishes with 1 failure and 1 completion, the end status must count failures.
    const listener = api.listenForWorker.mock.calls.at(-1)?.[0] as (env: {
      type: string;
      data: Record<string, unknown>;
    }) => void;
    state.runtime.active_job_id = 'job-big';
    state.runtime.active_batch_job_ids = ['job-big', 'job-small'];
    state.jobs = [
      {
        id: 'job-big',
        media_id: 'big',
        media_name: 'big.png',
        media_kind: 'image',
        status: 'running',
        progress: 50,
        output_path: '',
        error: '',
        created_at: 10,
      },
      {
        id: 'job-small',
        media_id: 'small',
        media_name: 'small.png',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 11,
      },
    ];
    (api.listenForStateChange.mock.calls.at(-1)?.[0] as () => void)();
    await waitFor(() =>
      expect(document.querySelector('.status-copy strong')?.textContent).not.toBe('Ready'),
    );

    listener({
      type: 'job_failed',
      data: {
        job_id: 'job-big',
        media_id: 'big',
        error_message: 'A WebP image holds at most 16383 pixels on a side.',
      },
    });
    listener({
      type: 'job_started',
      data: { job_id: 'job-small', media_id: 'small', media_kind: 'image' },
    });
    state.runtime.active_job_id = '';
    state.runtime.active_batch_job_ids = [];
    state.runtime.status_title = '1 of 2 could not be saved';
    state.runtime.status_detail = 'A WebP image holds at most 16383 pixels on a side.';
    state.runtime.last_output_path = '/out/small.webp';
    state.jobs = [
      {
        ...state.jobs[0],
        status: 'failed',
        error: 'A WebP image holds at most 16383 pixels on a side.',
      },
      {
        ...state.jobs[1],
        status: 'completed',
        progress: 100,
        output_path: '/out/small.webp',
      },
    ];
    listener({
      type: 'job_completed',
      data: {
        job_id: 'job-small',
        media_id: 'small',
        output_path: '/out/small.webp',
      },
    });

    await waitFor(() => {
      const title = document.querySelector('.status-copy strong')?.textContent ?? '';
      const detail = document.querySelector('.status-detail')?.textContent ?? '';
      expect(title).toBe('1 of 2 could not be saved');
      expect(detail).toContain('16383');
      expect(detail).not.toContain('The output was written successfully.');
    });
  });

  it('shows the batch block reason in the status bar while another photo is selected and clears it when unblocked', async () => {
    const small = { ...image('small', true), name: 'grey.jpg', width: 480, height: 360 };
    const big = { ...image('big', false), name: 'large_24mp.jpg', width: 6000, height: 4000 };
    const state = readySnapshot([small, big]);
    Object.assign(state.settings, {
      task: 'upscale',
      output_scale: 4,
      output_format: 'webp',
      target_size: null,
    });
    const user = await mountWith(state);
    const note = () =>
      Array.from(document.querySelectorAll('.status-bar .status-note'))
        .map((el) => el.textContent?.trim() ?? '')
        .find((text) => text.includes('16383'));
    expect(note()).toContain('large_24mp.jpg');
    expect(note()).toContain('24000 × 16000');
    expect(document.querySelector('.app-shell')?.classList.contains('status-extra')).toBe(true);

    // Reducing scale to 2× (12000 × 8000 <= 16383) unblocks Upscale all 2 and clears the note.
    await user.click(screen.getByRole('radio', { name: '2×' }));
    await waitFor(() => expect(note()).toBeUndefined());
  });

  it('hipc: cancelling a non-active batch photo does not freeze active photo progress or disable Cancel queue', async () => {
    const a = { ...image('a', true), name: 'a.jpg' };
    const b = { ...image('b', false), name: 'b.jpg' };
    const state = readySnapshot([a, b]);
    state.settings.task = 'upscale';
    state.runtime.active_job_id = 'job-a';
    state.runtime.active_batch_job_ids = ['job-a', 'job-b'];
    state.runtime.status_title = 'Enhancing';
    state.runtime.status_detail = '1 of 10 tiles';
    state.runtime.progress = 10;
    state.jobs = [
      {
        id: 'job-a',
        media_id: 'a',
        media_name: 'a.jpg',
        media_kind: 'image',
        status: 'running',
        progress: 10,
        output_path: '',
        error: '',
        created_at: 10,
      },
      {
        id: 'job-b',
        media_id: 'b',
        media_name: 'b.jpg',
        media_kind: 'image',
        status: 'cancelling',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 11,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);

    await waitFor(() => expect(api.listenForWorker).toHaveBeenCalled());
    const cancelBtn = screen.getByRole('button', { name: 'Cancel queue' }) as HTMLButtonElement;
    expect(cancelBtn.disabled).toBe(false);

    const onWorker = api.listenForWorker.mock.calls.at(-1)![0] as (msg: WorkerEnvelope) => void;
    onWorker({
      type: 'progress',
      data: {
        job_id: 'job-a',
        completed_tiles: 5,
        total_tiles: 10,
        percentage: 50,
        elapsed_seconds: 2,
        estimated_remaining_seconds: 2,
      },
    });
    await waitFor(() => {
      expect(document.querySelector('.status-detail')?.textContent).toContain('5 of 10 tiles');
    });
  });

  it('hipc: shows Cancel queue when jobs are queued without an active job', async () => {
    const a = { ...image('a', true), name: 'a.jpg' };
    const b = { ...image('b', false), name: 'b.jpg' };
    const state = readySnapshot([a, b]);
    state.settings.task = 'upscale';
    state.runtime.active_job_id = '';
    state.runtime.queue_paused = true;
    state.jobs = [
      {
        id: 'job-a',
        media_id: 'a',
        media_name: 'a.jpg',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 10,
      },
      {
        id: 'job-b',
        media_id: 'b',
        media_name: 'b.jpg',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 11,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);

    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy());
    expect(screen.queryByRole('button', { name: /Only this one/i })).toBeNull();
  });

  it('shows Cancel queue when the engine gave up with jobs still queued', async () => {
    const a = { ...image('a', true), name: 'a.jpg' };
    const b = { ...image('b', false), name: 'b.jpg' };
    const state = readySnapshot([a, b]);
    state.settings.task = 'upscale';
    state.runtime.active_job_id = '';
    state.runtime.worker = 'failed';
    state.jobs = [
      {
        id: 'job-a',
        media_id: 'a',
        media_name: 'a.jpg',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 10,
      },
      {
        id: 'job-b',
        media_id: 'b',
        media_name: 'b.jpg',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 11,
      },
    ];
    api.bootstrap.mockResolvedValue(structuredClone(state));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(state));
    render(App);

    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel queue' })).toBeTruthy());
    expect(screen.queryByRole('button', { name: /Only this one/i })).toBeNull();
  });
});
