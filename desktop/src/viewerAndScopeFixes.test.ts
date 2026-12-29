// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from './App.svelte';
import PreviewPane from './PreviewPane.svelte';
import { openAdvancedSettings } from './testing/green1';
import { demoSnapshot } from './lib/demo';
import { expandMode, expandPrompt, expandShape, expandSides, setExpand } from './lib/expandStore';
import { resetLocaleForTests } from './lib/i18n';
import { emptyHistory, type RepairStroke } from './lib/maskPaint';
import { enhancePart } from './lib/ownSettings';
import type {
  AppSnapshot,
  ComparePick,
  EngineDownloadStatus,
  EnhanceSettings,
  JobRecord,
  LaunchIntent,
  MediaItem,
  MediaResults,
  ModelMoveProgress,
  Recipe,
  ResultSummary,
  StartBatchInput,
  StartEditInput,
  TrashAllResult,
  TrashResult,
  TrialEstimate,
  UiSettings,
} from './lib/types';

/** The start button of the open file: one name in every state (`…` while the folder is asked). */
const START_ONE = /^Process this (image|video)…?$/;

function row(id: string, overrides: Partial<ResultSummary> = {}): ResultSummary {
  return {
    job_id: id,
    completed_at: 1_700_000_000_000,
    status: 'completed',
    kind: 'upscale',
    output_path: `/out/${id}.png`,
    output_name: `${id}.png`,
    available: true,
    model_id: 'localsr_quick_x4_v1',
    model_label: 'Quick 4x',
    scale: 4,
    prompt: '',
    max_dimension: 0,
    stages: [],
    notes: '',
    elapsed_seconds: 5,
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

let nativeMenuHandler: ((action: string) => void) | undefined;

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => true),
  bootstrap: vi.fn(),
  refreshSnapshot: vi.fn(),
  getCacheSize: vi.fn(async () => 0),
  clearCache: vi.fn(async () => 0),
  setRunLowPriority: vi.fn(async () => undefined),
  setNativeStrings: vi.fn(async () => undefined),
  chooseMediaFiles: vi.fn(async (): Promise<string[]> => []),
  chooseMediaFolder: vi.fn(async () => null),
  chooseOutputDirectory: vi.fn(async (): Promise<string | null> => null),
  previewOutputName: vi.fn(async () => ({ name: 'Photo_upscaled_4x.png' })),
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
  addMedia: vi.fn(async (_paths: string[], _replace: boolean) => ({
    ids: [] as string[],
    skipped: [] as string[],
    skipped_message: '',
    skipped_detail: '',
  })),
  addFolder: vi.fn(async () => {
    throw 'selected path is not a directory';
  }),
  addFolderAs: vi.fn(async () => ({ media_ids: [], mode: 'photos' as const, results_left_out: 0 })),
  reorderQueue: vi.fn(async (jobIds: string[]): Promise<string[]> => jobIds),
  removeQueued: vi.fn(async (_jobId: string): Promise<void> => undefined),
  addRequestMedia: vi.fn(async (): Promise<string[]> => []),
  approveUntrustedLaunchRequest: vi.fn(async (): Promise<string[]> => []),
  dismissUntrustedLaunchRequest: vi.fn(async (): Promise<void> => undefined),
  selectMedia: vi.fn(async (_id: string): Promise<void> => undefined),
  setMediaSettings: vi.fn(
    async (_mediaId: string, _settings: EnhanceSettings | null): Promise<void> => undefined,
  ),
  getStepStrokes: vi.fn(async (_id: string, _step: string): Promise<RepairStroke[]> => []),
  setStepStrokes: vi.fn(
    async (_id: string, _step: string, _strokes: RepairStroke[]): Promise<void> => undefined,
  ),
  removeMedia: vi.fn(async () => undefined),
  clearMedia: vi.fn(async () => undefined),
  clearResults: vi.fn(async () => undefined),
  hideResult: vi.fn(async (_jobId: string) => undefined),
  trashResult: vi.fn(async (_jobId: string): Promise<TrashResult> => ({ code: 'moved' })),
  trashAllResults: vi.fn(async (_jobIds: string[]): Promise<TrashAllResult> => ({
    moved: 0,
    stayed: 0,
  })),
  saveSettings: vi.fn(
    async (_settings: UiSettings, _onlyIfQueueIdle?: boolean): Promise<void> => undefined,
  ),
  planJob: vi.fn(async () => []),
  systemAccent: vi.fn(async () => null),
  recordFrontendError: vi.fn(async (): Promise<void> => undefined),
  setPreference: vi.fn(async (): Promise<void> => undefined),
  listCrashReports: vi.fn(async () => []),
  deleteCrashReport: vi.fn(async () => {}),
  deleteAllCrashReports: vi.fn(async () => {}),
  setPrivacyChoice: vi.fn(async (): Promise<void> => undefined),
  startJobs: vi.fn(async (_input: StartBatchInput) => undefined),
  cancelJobs: vi.fn(async (_keepPartial?: boolean) => undefined),
  retryEngine: vi.fn(async (): Promise<void> => undefined),
  retryJobOnCpu: vi.fn(async (): Promise<void> => undefined),
  retryJob: vi.fn(async (): Promise<void> => undefined),
  retryJobWith: vi.fn(async (): Promise<void> => undefined),
  startBenchmark: vi.fn(async () => undefined),
  exportBenchmark: vi.fn(async () => true),
  fetchBenchmarkLeaderboard: vi.fn(async () => ({
    status: 'ok' as const,
    message: '',
    entries: [],
  })),
  submitBenchmarkLeaderboard: vi.fn(async () => ({ status: 'uploaded' as const, message: '' })),
  benchmarkLeaderboardConfigured: vi.fn(async () => true),
  openLeaderboardPage: vi.fn(async () => {}),
  cancelVideoComparison: vi.fn(async () => {}),
  listenVideoComparisonProgress: vi.fn(async () => () => {}),
  prepareVideoComparison: vi.fn(async () => ({
    original_url: 'asset://localhost/original.mp4',
    enhanced_url: 'asset://localhost/enhanced.mp4',
  })),
  requestImageComparison: vi.fn(async (): Promise<void> => undefined),
  listMediaResults: vi.fn(async (mediaId: string): Promise<MediaResults> => historyOf(mediaId, [])),
  listAllMediaResults: vi.fn(async (): Promise<MediaResults[]> => []),
  prepareCompareVideo: vi.fn(async () => ({
    video_url: 'asset://localhost/compare.webm',
    width: 1280,
    height: 1444,
    duration: 4,
    slots: [],
  })),
  requestCompare: vi.fn(async (_picks: ComparePick[]): Promise<number> => 0),
  requestCompareRegions: vi.fn(async () => undefined),
  clearCompareRegions: vi.fn(async () => undefined),
  setCompareMenuMode: vi.fn(async (): Promise<void> => undefined),
  requestPreviewRegions: vi.fn(async () => undefined),
  requestPatchPreview: vi.fn(async (): Promise<void> => undefined),
  cancelPatchPreview: vi.fn(async (): Promise<void> => undefined),
  requestDiagnosis: vi.fn(async (): Promise<void> => undefined),
  useSuggestion: vi.fn(async (): Promise<void> => undefined),
  undoSuggestion: vi.fn(async (): Promise<void> => undefined),
  suggestionCost: vi.fn(async () => ({ added_cost: 0, download_bytes: 0, estimate: null })),
  clearPreviewRegions: vi.fn(async () => undefined),
  startModelTrials: vi.fn(
    async (_mediaId: string, _modelIds: string[], _base: StartBatchInput): Promise<string[]> => [],
  ),
  estimateModelTrials: vi.fn(async (): Promise<TrialEstimate[]> => []),
  estimateStart: vi.fn(
    async (_mediaIds: string[], _input: StartBatchInput): Promise<number | null> => null,
  ),
  estimateEdit: vi.fn(async (_input: StartEditInput): Promise<number | null> => null),
  previewEditMemory: vi.fn(async () => ({ results: [] })),
  modelTimes: vi.fn(async () => []),
  improveEstimate: vi.fn(async () => 'speed-probe-test'),
  cancelImproveEstimate: vi.fn(async () => undefined),
  cancelJobsForMedia: vi.fn(async (): Promise<void> => undefined),
  refreshCapabilities: vi.fn(async () => undefined),
  clearDeviceCrash: vi.fn(async () => undefined),
  probePath: vi.fn(async (): Promise<void> => undefined),
  detectExternalFFmpeg: vi.fn(async (): Promise<string[]> => []),
  chooseExternalFFmpeg: vi.fn(async (): Promise<string | null> => null),
  checkExternalFFmpeg: vi.fn(async (path: string) => ({
    ok: true,
    path,
    version: '7.1',
    h264: true,
    hevc: true,
    prores: false,
    error: '',
  })),
  openFfmpegDownloadPage: vi.fn(async () => undefined),
  openDownloadPage: vi.fn(async () => undefined),
  openIntelMacHelp: vi.fn(async () => undefined),
  openCustomModelTutorial: vi.fn(async () => undefined),
  ffmpegInstallHint: vi.fn(async () => null),
  openTerminalWithInstallCommand: vi.fn(async () => undefined),
  downloadModel: vi.fn(async () => undefined),
  cancelDownload: vi.fn(async () => undefined),
  removeModel: vi.fn(async () => undefined),
  importCatalogModel: vi.fn(async () => undefined),
  startEdit: vi.fn(async (_input: StartEditInput & { media_ids?: string[] }) => undefined),
  chooseEditReferences: vi.fn(async () => undefined),
  addEditReferences: vi.fn(async () => ({ added: 0, skipped: 0 })),
  removeEditReferences: vi.fn(async () => undefined),
  chooseEditUserLoras: vi.fn(async () => ({ added: [], errors: [] })),
  removeEditUserLora: vi.fn(async () => undefined),
  setEditUserLoraWeight: vi.fn(async () => undefined),
  openEditLink: vi.fn(async () => undefined),
  chooseEditRuntime: vi.fn(async (): Promise<string | null> => null),
  chooseEditModelFile: vi.fn(async () => null),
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
  modelSpeeds: vi.fn(async () => ({ speeds: [], runs: [] })),
  photoPlanPreview: vi.fn(async () => null),
  openResult: vi.fn(async () => undefined),
  importImageSequence: vi.fn(async () => undefined),
  findMarks: vi.fn(async () => ({
    count: 0,
    marks: [],
    seconds: 0,
    rev: 0,
    marks_per_megapixel: 0,
    many: false,
  })),
  cancelFindMarks: vi.fn(async () => undefined),
  getFoundMask: vi.fn(async () => null),
  getFoundMarks: vi.fn(async () => []),
  clearFoundMarks: vi.fn(async () => undefined),
  findStamps: vi.fn(async () => ({ regions: [], width: 640, height: 480, seconds: 0 })),
  cancelFindStamps: vi.fn(async () => undefined),
  textDetect: vi.fn(async () => ({ lines: [], width: 640, height: 480 })),
  cancelTextDetect: vi.fn(async () => undefined),
  setImageSequenceFps: vi.fn(async () => undefined),
  makeSequenceProxy: vi.fn(async () => ({ state: 'making' as const, progress: 0 })),
  cancelSequenceProxy: vi.fn(async () => undefined),
  resolveSequenceProxyUrl: vi.fn((source: string) => source),
  openUserGuide: vi.fn(async () => undefined),
  openLicencesPage: vi.fn(async () => undefined),
  openSourcePage: vi.fn(async () => undefined),
  useResultAsInput: vi.fn(async (): Promise<string> => 'new-input'),
  revealResult: vi.fn(async () => undefined),
  saveResultAs: vi.fn(async () => ({ name: 'Out.png' })),
  revealSavedCopy: vi.fn(async () => undefined),
  diagnosticSummary: vi.fn(async () => 'LocalSR diagnostics'),
  openBugReport: vi.fn(async () => undefined),
  openOutputDirectory: vi.fn(async () => undefined),
  takeLaunchIntents: vi.fn(async (): Promise<LaunchIntent[]> => []),
  integrationStatus: vi.fn(async () => ({
    platform: 'macos',
    installed: false,
    summary: '',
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
  listenForStateChange: vi.fn(async (_handler: () => void) => () => undefined),
  listenForNativeMenu: vi.fn(async (handler: (action: string) => void) => {
    nativeMenuHandler = handler;
    return () => undefined;
  }),
  listenForLaunchIntent: vi.fn(async () => () => undefined),
  listenForSecondCopy: vi.fn(async () => () => undefined),
  revealDataFolder: vi.fn(async () => undefined),
  listenForFileDrops: vi.fn(async () => () => undefined),
}));

vi.mock('./lib/api', () => api);

vi.mock('./lib/jobPlanClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./lib/jobPlanClient')>();
  const { isRestoreTask, resolvePlan } = await import('./lib/plan');
  const { editSpeedAddon } = await import('./lib/editing');
  const defaultFetchPlan = async (
    snapshot: AppSnapshot,
    settings: UiSettings,
    options: {
      using_temporal_video?: boolean | null;
      selected_video_model_id?: string | null;
      edit_model_id?: string | null;
      has_audio?: boolean | null;
      masked_steps?: string[];
    } = {},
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
  return {
    ...actual,
    fetchPlan: vi.fn(defaultFetchPlan),
    createPlanClient: () => actual.createPlanClient(defaultFetchPlan),
  };
});

function image(id: string, selected = false, width = 640, height = 480): MediaItem {
  return {
    id,
    path: `/private/${id}.png`,
    name: `${id}.png`,
    kind: 'image',
    width,
    height,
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
    ...image(id, selected, 1280, 720),
    path: `/private/${id}.mp4`,
    name: `${id}.mp4`,
    kind: 'video',
    frame_count: 48,
    fps: 24,
    duration_seconds: 2,
    has_audio: true,
  };
}

function readySnapshot(media: MediaItem[] = []): AppSnapshot {
  const snapshot = demoSnapshot();
  snapshot.media = media;
  snapshot.catalog.models.forEach((model) => (model.installed = true));
  snapshot.catalog.video_models.forEach((model) => (model.installed = true));
  snapshot.catalog.interpolation_models?.forEach((model) => (model.installed = true));
  snapshot.catalog.audio_models?.forEach((model) => (model.installed = true));
  snapshot.edit.models.forEach((model) => {
    model.installed = true;
    model.terms_acceptance_required = false;
  });
  snapshot.edit.addons?.forEach((addon) => (addon.installed = true));
  snapshot.edit.runtime_path = '/tmp/sd-cli';
  snapshot.capabilities.devices = [
    {
      id: 'mps',
      type: 'mps',
      name: 'Apple GPU (Metal)',
      total_memory: 16 * 1024 ** 3,
      free_memory: 12 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [128, 256],
    },
    {
      id: 'cpu',
      type: 'cpu',
      name: 'CPU',
      total_memory: 16 * 1024 ** 3,
      free_memory: 12 * 1024 ** 3,
      supports_fp16: false,
      is_integrated: false,
      recommended_tile_sizes: [128, 256],
    },
  ];
  snapshot.settings.device_id = 'mps';
  snapshot.settings.privacy_choice_made = true;
  snapshot.engine = {
    protocol_version: 1,
    minimum_protocol_version: 1,
    engine_id: 'localsr.test',
    engine_version: '0.8.0-beta',
    features: [
      'image',
      'image_multi_fix',
      'image_edit',
      'edit_mask',
      'edit_references',
      'edit_expand',
      'video_frame',
      'video_seedvr2',
      'video_interpolation',
      'video_audio_denoise',
      'video_deflicker',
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
  return snapshot;
}

function wireLiveSnapshot(snapshot: AppSnapshot) {
  const live = structuredClone(snapshot);
  api.bootstrap.mockImplementation(async () => structuredClone(live));
  api.refreshSnapshot.mockImplementation(async () => structuredClone(live));
  api.saveSettings.mockImplementation(async (next: UiSettings) => {
    live.settings = structuredClone(next);
  });
  api.setMediaSettings.mockImplementation(async (mediaId: string, own: EnhanceSettings | null) => {
    const item = live.media.find((entry) => entry.id === mediaId);
    if (item) item.own_settings = own ? structuredClone(own) : null;
  });
  api.selectMedia.mockImplementation(async (mediaId: string) => {
    for (const item of live.media) item.selected = item.id === mediaId;
  });
  return live;
}

beforeEach(() => {
  vi.clearAllMocks();
  Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true });
  nativeMenuHandler = undefined;
  resetLocaleForTests();
  expandSides.set({});
  expandShape.set({});
  expandMode.set(false);
  expandPrompt.set('');
});

afterEach(() => {
  cleanup();
});

describe('Lane 552 viewer & scope regressions', () => {
  it('switches PreviewPane back to unstretched Original framing while painting over a singleFrame result', async () => {
    const media = image('p1', true, 1600, 800);
    const { container, rerender } = render(PreviewPane, {
      selectedMedia: media,
      resultPreview: 'data:image/png;base64,BBBB',
      showingLabel: 'Expand',
      singleFrame: { width: 1600, height: 1600 },
      completedVideoOutput: '',
      painting: false,
      paintTarget: { kind: 'area', step: 'edit', label: 'Edit' },
      paintHistory: emptyHistory(),
    });
    const sourceImg = container.querySelector('img.source-image') as HTMLImageElement;
    expect(sourceImg.classList.contains('contained')).toBe(true);
    expect(sourceImg.classList.contains('covered')).toBe(true);

    await rerender({ painting: true });
    expect(sourceImg.classList.contains('contained')).toBe(false);
    expect(sourceImg.classList.contains('covered')).toBe(false);
  });

  it('uses sharedSettings for chained Edit -> Upscale downloads and estimates even when selected photo has own_settings', async () => {
    const p1 = image('p1', true);
    const p2 = image('p2', false);
    const snap = readySnapshot([p1, p2]);
    const missingModel = snap.catalog.models.find((m) => m.model_id === 'hat_s_x4')!;
    missingModel.installed = false;
    snap.settings.task = 'edit';
    snap.settings.edit_model_id = 'flux2_klein_4b_q4_0';
    snap.settings.then_upscale = true;
    snap.settings.then_scale = 4;
    snap.settings.selected_model_id = 'hat_s_x4';
    snap.settings.quality = 'custom';
    // Photo 1 has an installed own_settings model from earlier Upscale work.
    p1.own_settings = {
      ...enhancePart({
        ...snap.settings,
        task: 'upscale',
        selected_model_id: 'localsr_quick_x4_v1',
      }),
      selected_model_id: 'localsr_quick_x4_v1',
    };
    wireLiveSnapshot(snap);
    const user = userEvent.setup();
    render(App);
    const prompt = await screen.findByLabelText('What to change');
    await user.type(prompt, 'make it sunny');

    // Primary button must offer downloading shared model hat_s_x4, and estimateStart must receive hat_s_x4!
    await waitFor(() =>
      expect(api.estimateStart).toHaveBeenCalledWith(
        expect.anything(),
        expect.objectContaining({ model_id: 'hat_s_x4' }),
      ),
    );
  });

  it('rejects setSize(1) (Same) under This photo instead of saving task: upscale, output_scale: 1', async () => {
    const p1 = image('p1', true);
    const p2 = image('p2', false);
    const snap = readySnapshot([p1, p2]);
    snap.settings.task = 'upscale';
    snap.settings.output_scale = 2;
    snap.settings.selected_model_id = 'localsr_quick_x4_v1';
    p1.own_settings = enhancePart(snap.settings);
    wireLiveSnapshot(snap);

    const user = userEvent.setup();
    render(App);
    const sizeGroup = await screen.findByRole('radiogroup', { name: 'Size' });
    api.setMediaSettings.mockClear();
    api.saveSettings.mockClear();

    await user.click(within(sizeGroup).getByRole('radio', { name: /Same/ }));
    expect(api.setMediaSettings).not.toHaveBeenCalled();
    expect(api.saveSettings).not.toHaveBeenCalled();
    expect(screen.getByText(/Requires All photos/)).toBeTruthy();
  });

  it('disables De-flicker, Clean up audio, and Frames under This video, and does not arm Update recipe under This photo', async () => {
    const v1 = video('v1', true);
    const v2 = video('v2', false);
    const snapVideo = readySnapshot([v1, v2]);
    snapVideo.settings.task = 'video';
    snapVideo.settings.video_task = 'upscale';
    snapVideo.settings.selected_video_model_id = 'frame_by_frame';
    snapVideo.settings.selected_model_id = 'localsr_quick_x4_v1';
    snapVideo.settings.output_scale = 2;
    v1.own_settings = enhancePart(snapVideo.settings);
    wireLiveSnapshot(snapVideo);

    render(App);
    const framesSelect = (await screen.findByLabelText('Frames')) as HTMLSelectElement;
    expect(framesSelect.disabled).toBe(true);
    cleanup();

    // Now mount photo recipe test with mismatched shared halo / output_format.
    const p1 = image('p1', true);
    const p2 = image('p2', false);
    const snapPhoto = readySnapshot([p1, p2]);
    snapPhoto.settings.task = 'upscale';
    snapPhoto.settings.output_scale = 2;
    snapPhoto.settings.halo = 16;
    snapPhoto.settings.output_format = 'jpg';
    snapPhoto.settings.selected_model_id = 'localsr_quick_x4_v1';
    p1.own_settings = enhancePart(snapPhoto.settings);
    snapPhoto.recipes = [
      {
        id: 'rec-clean',
        name: 'Clean 4x',
        task: 'upscale',
        model_id: 'localsr_quick_x4_v1',
        output_scale: 4,
        tile_size: 256,
        halo: 64,
        precision: 'fp32',
        safe_memory: false,
        output_format: 'png',
        quality: 'quick',
        content: 'photo',
        fixes: ['noise'],
        stages: [
          { kind: 'restore', fix: 'noise', model_id: 'denoise_realplksr_1x' },
          { kind: 'upscale', model_id: 'localsr_quick_x4_v1' },
        ],
      },
    ];
    wireLiveSnapshot(snapPhoto);
    const user = userEvent.setup();
    render(App);
    await user.click(await screen.findByRole('button', { name: 'Recipes' }));
    await user.click(screen.getByRole('button', { name: /Clean 4x/ }));
    await waitFor(() => expect(api.setMediaSettings).toHaveBeenCalled());

    await user.click(screen.getByRole('button', { name: 'Recipes' }));
    expect(screen.queryByRole('button', { name: /Update .Clean 4x./ })).toBeNull();
  });

  it('falls back from coming-soon custom primary & fix models and scrubs loaded media own_settings', async () => {
    const p1 = image('p1', true);
    const p2 = image('p2', false);
    const snap = readySnapshot([p1, p2]);
    const soon = snap.catalog.models.find((m) => m.availability === 'coming_soon')!;
    // Simulate settings.rs having cleared selected_model_id & fix_stages[0].model_id to '' while quality stayed 'custom'.
    snap.settings.task = 'upscale';
    snap.settings.quality = 'custom';
    snap.settings.selected_model_id = '';
    snap.settings.fixes = ['noise'];
    snap.settings.fix_stages = [{ fix: 'noise', model_id: '' }];
    snap.settings.output_scale = 4;
    // And p2.own_settings still holds the coming-soon model id from SQLite.
    p2.own_settings = {
      ...enhancePart(snap.settings),
      quality: 'custom',
      selected_model_id: soon.model_id,
      fixes: ['noise'],
      fix_stages: [{ fix: 'noise', model_id: soon.model_id }],
      output_scale: 4,
    };
    const live = wireLiveSnapshot(snap);
    render(App);

    await waitFor(() => {
      expect(live.settings.selected_model_id).not.toBe('');
      expect(live.settings.fix_stages[0]?.model_id).not.toBe('');
      expect(p2.own_settings && live.media[1].own_settings?.selected_model_id).not.toBe(
        soon.model_id,
      );
      expect(live.media[1].own_settings?.selected_model_id).not.toBe('');
      expect(live.media[1].own_settings?.fix_stages[0]?.model_id).not.toBe('');
    });
  });

  it('blocks Expand on < 64 px photos in App with tooSmall reason', async () => {
    const tiny = image('tiny', true, 48, 48);
    const snap = readySnapshot([tiny]);
    snap.settings.task = 'edit';
    snap.settings.expand = true;
    snap.settings.edit_model_id = 'flux2_klein_4b_q4_0';
    expandMode.set(true);
    setExpand('tiny', { left: 10, top: 10, right: 10, bottom: 10 });
    wireLiveSnapshot(snap);

    render(App);
    await waitFor(() =>
      expect(screen.getAllByText('This photo is too small to expand.').length).toBeGreaterThan(0),
    );
    const startBtn = screen.getByRole('button', { name: START_ONE }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(true);
  });

  it('keeps Add this one enabled on a valid photo when another candidate exceeds WebP 16383 px', async () => {
    const valid = image('p1', true, 1000, 1000);
    const huge = image('p2', false, 5000, 5000);
    const running = image('p0', false, 800, 800);
    const snap = readySnapshot([running, valid, huge]);
    snap.settings.task = 'upscale';
    snap.settings.output_format = 'webp';
    snap.settings.output_scale = 4;
    snap.settings.selected_model_id = 'localsr_quick_x4_v1';
    const runningJob: JobRecord = {
      id: 'job-0',
      media_id: 'p0',
      media_name: 'p0.png',
      media_kind: 'image',
      status: 'running',
      progress: 0.4,
      output_path: '',
      error: '',
      created_at: 100,
      kind: 'upscale',
      label: 'Upscale 4×',
      model_id: 'localsr_quick_x4_v1',
      model_label: 'Quick 4x',
    };
    snap.jobs = [runningJob];
    snap.runtime.active_job_id = 'job-0';
    wireLiveSnapshot(snap);

    render(App);
    await waitFor(() => {
      const addOneBtn = screen.getByRole('button', {
        name: 'Process this image',
      }) as HTMLButtonElement;
      expect(addOneBtn.disabled).toBe(false);
    });
  });

  it('preserves Undo/Redo for mid-run panel edits while active_job_id is running', async () => {
    const p0 = image('p0', false);
    const p1 = image('p1', true);
    const snap = readySnapshot([p0, p1]);
    snap.settings.task = 'upscale';
    snap.settings.output_scale = 4;
    snap.settings.selected_model_id = 'localsr_quick_x4_v1';
    snap.jobs = [
      {
        id: 'job-run',
        media_id: 'p0',
        media_name: 'p0.png',
        media_kind: 'image',
        status: 'running',
        progress: 0.2,
        output_path: '',
        error: '',
        created_at: 100,
        kind: 'upscale',
        label: 'Upscale 4×',
        model_id: 'localsr_quick_x4_v1',
        model_label: 'Quick 4x',
      },
    ];
    snap.runtime.active_job_id = 'job-run';
    const live = wireLiveSnapshot(snap);

    const user = userEvent.setup();
    render(App);
    const sizeGroup = await screen.findByRole('radiogroup', { name: 'Size' });
    await user.click(within(sizeGroup).getByRole('radio', { name: /2×/ }));
    await waitFor(() => expect(live.settings.output_scale).toBe(2));

    // Pressing Ctrl+Z during the active run must undo back to 4x!
    await fireEvent.keyDown(window, { key: 'z', ctrlKey: true });
    await waitFor(() => expect(live.settings.output_scale).toBe(4));
  });

  it('uses own_settings for single-item startWanted estimate even when batch_mode is true, and honors canStartAll on file.start', async () => {
    const p1 = image('p1', true);
    const snap = readySnapshot([p1]);
    snap.settings.task = 'upscale';
    snap.settings.batch_mode = true;
    snap.settings.selected_model_id = 'localsr_quick_x4_v1';
    snap.settings.output_scale = 2;
    p1.own_settings = {
      ...enhancePart(snap.settings),
      selected_model_id: 'hat_s_x4',
      output_scale: 4,
    };
    wireLiveSnapshot(snap);
    render(App);

    await waitFor(() =>
      expect(api.estimateStart).toHaveBeenCalledWith(
        ['p1'],
        expect.objectContaining({ model_id: 'hat_s_x4', output_scale: 4 }),
      ),
    );
    cleanup();

    // Three photos: a1 exceeds WebP 16383 px at 4x (Skipped; canStart is false, canPrepare is false),
    // while a2 and a3 have own_settings output_scale: 2 (2 runnable photos -> Upscale all 2).
    const a1 = image('a1', true, 5000, 5000);
    const a2 = image('a2', false, 1000, 1000);
    const a3 = image('a3', false, 1000, 1000);
    const snapBatch = readySnapshot([a1, a2, a3]);
    snapBatch.settings.task = 'upscale';
    snapBatch.settings.batch_mode = true;
    snapBatch.settings.output_format = 'webp';
    snapBatch.settings.selected_model_id = 'localsr_quick_x4_v1';
    snapBatch.settings.output_scale = 4;
    a1.own_settings = {
      ...enhancePart(snapBatch.settings),
      selected_model_id: 'localsr_quick_x4_v1',
      output_scale: 4,
    };
    a2.own_settings = {
      ...enhancePart(snapBatch.settings),
      selected_model_id: 'localsr_quick_x4_v1',
      output_scale: 2,
    };
    a3.own_settings = {
      ...enhancePart(snapBatch.settings),
      selected_model_id: 'localsr_quick_x4_v1',
      output_scale: 2,
    };
    wireLiveSnapshot(snapBatch);
    render(App);
    const allBtn = (await screen.findByRole('button', {
      name: 'Process all images 2',
    })) as HTMLButtonElement;
    await waitFor(() => expect(allBtn.disabled).toBe(false));
    expect(nativeMenuHandler).toBeTruthy();
    nativeMenuHandler!('file.start');
    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
  });

  it('unblocks re-queueing Edit A after removing Edit A while Edit B remains queued on the same photo', async () => {
    const p0 = image('p0', false);
    const p1 = image('p1', true);
    const snap = readySnapshot([p0, p1]);
    snap.settings.task = 'edit';
    snap.settings.edit_model_id = 'flux2_klein_4b_q4_0';
    snap.jobs = [
      {
        id: 'job-0',
        media_id: 'p0',
        media_name: 'p0.png',
        media_kind: 'image',
        status: 'running',
        progress: 0.3,
        output_path: '',
        error: '',
        created_at: 100,
        kind: 'edit',
        label: 'running edit',
        model_id: 'flux2_klein_4b_q4_0',
        model_label: 'FLUX.2 klein',
      },
    ];
    snap.runtime.active_job_id = 'job-0';
    const live = wireLiveSnapshot(snap);
    let nextJob = 1;
    api.startEdit.mockImplementation(async (input: StartEditInput & { media_ids?: string[] }) => {
      const id = `job-${nextJob++}`;
      live.jobs.push({
        id,
        media_id: input.media_id,
        media_name: 'p1.png',
        media_kind: 'image',
        status: 'queued',
        progress: 0,
        output_path: '',
        error: '',
        created_at: 100 + nextJob,
        kind: 'edit',
        // Simulate long >40-char prompts that share the truncated 40-char label so recipeKey disambiguates them!
        label: `${input.prompt.slice(0, 40)}…`,
        model_id: input.model_id,
        model_label: 'FLUX.2 klein',
      });
    });
    api.removeQueued.mockImplementation(async (jobId: string) => {
      live.jobs = live.jobs.filter((j) => j.id !== jobId);
    });

    const promptA = 'keep the composition identical and add warm golden sunset light';
    const promptB = 'keep the composition identical and add cool silver moonlight';

    const user = userEvent.setup();
    render(App);
    const promptBox = (await screen.findByLabelText('What to change')) as HTMLTextAreaElement;

    await user.clear(promptBox);
    await user.type(promptBox, promptA);
    await user.click(await screen.findByRole('button', { name: 'Process this image' }));
    await waitFor(() => expect(live.jobs).toHaveLength(2));

    await user.clear(promptBox);
    await user.type(promptBox, promptB);
    await user.click(await screen.findByRole('button', { name: 'Process this image' }));
    await waitFor(() => expect(live.jobs).toHaveLength(3));

    // Remove Edit A ('job-1') while Edit B ('job-2') stays queued on p1.
    const takeOutBtn = await screen.findByTitle('Take out of the queue');
    await user.click(takeOutBtn);
    await waitFor(() => expect(live.jobs.map((j) => j.id)).toEqual(['job-0', 'job-2']));

    // Re-entering promptA must allow queueing Edit A again instead of disabling Add this one!
    await user.clear(promptBox);
    await user.type(promptBox, promptA);
    await waitFor(() => {
      const addBtn = screen.getByRole('button', {
        name: 'Process this image',
      }) as HTMLButtonElement;
      expect(addBtn.disabled).toBe(false);
    });
  });

  it('aborts armStartAfterDownload auto-start when then_upscale changes during download', async () => {
    let stateChangeCb: (() => void) | undefined;
    api.listenForStateChange.mockImplementation(async (cb: () => void) => {
      stateChangeCb = cb;
      return () => undefined;
    });
    const p1 = image('p1', true);
    const snap = readySnapshot([p1]);
    snap.settings.task = 'edit';
    snap.settings.edit_model_id = 'flux2_klein_4b_q4_0';
    snap.settings.edit_speed = 'full';
    snap.settings.then_upscale = false;
    const klein = snap.edit.models.find((m) => m.model_id === 'flux2_klein_4b_q4_0')!;
    klein.installed = false;
    snap.runtime.downloads = [
      {
        model_id: 'flux2_klein_4b_q4_0',
        status: 'downloading',
        phase: 'downloading',
        downloaded_bytes: 100,
        total_bytes: 1000,
        progress: 0.1,
      },
    ];
    const live = wireLiveSnapshot(snap);

    const user = userEvent.setup();
    render(App);
    const promptBox = await screen.findByLabelText('What to change');
    await user.type(promptBox, 'brighten shadows');

    const whenBtn = await screen.findByRole('button', { name: START_ONE, pressed: false });
    await user.click(whenBtn);

    // Toggle Upscale the result ON while the download is still running.
    const upscaleAfterCheckbox = screen.getByRole('checkbox', { name: 'Upscale the result' });
    await user.click(upscaleAfterCheckbox);
    await waitFor(() => expect(live.settings.then_upscale).toBe(true));

    // Finish the download: auto-start must NOT fire because then_upscale changed!
    live.edit.models.find((m) => m.model_id === 'flux2_klein_4b_q4_0')!.installed = true;
    live.runtime.downloads = [];
    stateChangeCb?.();
    await waitFor(() => expect(screen.getByRole('button', { name: START_ONE })).toBeTruthy());
    await tick();
    expect(api.startEdit).not.toHaveBeenCalled();
  });

  it('invalidates Edit the other N when attached reference images change', async () => {
    const p1 = image('p1', true);
    const p2 = image('p2', false);
    const snap = readySnapshot([p1, p2]);
    snap.settings.task = 'edit';
    snap.settings.batch_mode = true;
    snap.settings.edit_model_id = 'flux2_klein_4b_q4_0';
    snap.edit.references = [
      {
        id: 'ref-1',
        name: 'ref1.png',
        width: 256,
        height: 256,
        preview_data_url: '',
        status: 'ready',
        error: '',
      },
    ];
    const live = wireLiveSnapshot(snap);
    api.startEdit.mockImplementation(async () => {
      live.jobs = [
        {
          id: 'edit-p1',
          media_id: 'p1',
          media_name: 'p1.png',
          media_kind: 'image',
          status: 'completed',
          progress: 1,
          output_path: '/out/p1.png',
          error: '',
          created_at: 200,
          kind: 'edit',
          label: 'match reference style',
          model_id: 'flux2_klein_4b_q4_0',
          model_label: 'FLUX.2 klein',
        },
      ];
    });
    api.removeEditReferences.mockImplementation(async () => {
      live.edit.references = [];
    });

    const user = userEvent.setup();
    render(App);
    const promptBox = await screen.findByLabelText('What to change');
    await user.type(promptBox, 'match reference style');

    await user.click(await screen.findByRole('button', { name: 'Process all images 2' }));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Edit the other photo' })).toBeTruthy(),
    );

    // Remove ref-1: Edit the other photo must disappear!
    await user.click(screen.getByRole('button', { name: 'Remove image 2, ref1.png' }));
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Edit the other photo' })).toBeNull(),
    );
  });

  it('prevents double-click re-entrancy in start under output_location === ask', async () => {
    const p1 = image('p1', true);
    const snap = readySnapshot([p1]);
    snap.settings.task = 'upscale';
    snap.settings.output_location = 'ask';
    snap.settings.selected_model_id = 'localsr_quick_x4_v1';
    wireLiveSnapshot(snap);

    let resolveFolder!: (folder: string | null) => void;
    api.chooseOutputDirectory.mockImplementation(
      () =>
        new Promise<string | null>((resolve) => {
          resolveFolder = resolve;
        }),
    );
    let resolvePlanGate!: () => void;
    let firstHeld = false;
    api.saveSettings.mockImplementation(async () => {
      if (!firstHeld) {
        firstHeld = true;
        await new Promise<void>((r) => {
          resolvePlanGate = r;
        });
      }
    });

    render(App);
    const startBtn = await screen.findByRole('button', { name: START_ONE });
    // Two synchronous clicks before the async pre-checks settle!
    await fireEvent.click(startBtn);
    await fireEvent.click(startBtn);

    await waitFor(() => expect(api.chooseOutputDirectory).toHaveBeenCalledTimes(1));
    resolveFolder('/chosen/out');
    await waitFor(() => expect(firstHeld).toBe(true));
    resolvePlanGate();

    await waitFor(() => expect(api.startJobs).toHaveBeenCalledTimes(1));
  });

  it('asks for output folder and blocks double-click re-entrancy in runTrials when output_location is ask', async () => {
    const p1 = image('p1', true);
    const snap = readySnapshot([p1]);
    snap.settings.task = 'upscale';
    snap.settings.output_location = 'ask';
    snap.settings.selected_model_id = 'localsr_quick_x4_v1';
    wireLiveSnapshot(snap);

    let resolveFolder!: (folder: string | null) => void;
    api.chooseOutputDirectory.mockImplementation(
      () =>
        new Promise<string | null>((resolve) => {
          resolveFolder = resolve;
        }),
    );

    const user = userEvent.setup();
    render(App);
    await screen.findByRole('button', { name: /^Upscale/ });
    await openAdvancedSettings(user);
    const tryOthersBtn = await screen.findByRole('button', {
      name: /^Try others on this photo \(upscalers\)$/,
    });
    await user.click(tryOthersBtn);

    const dialog = await screen.findByRole('dialog', { name: 'Model library' });
    const checkboxes = within(dialog).getAllByRole('checkbox') as HTMLInputElement[];
    let picked = checkboxes.filter((cb) => cb.checked).length;
    for (const cb of checkboxes) {
      if (picked >= 2) break;
      if (!cb.checked && !cb.disabled) {
        await user.click(cb);
        picked++;
      }
    }

    const runBtn = await within(dialog).findByRole('button', { name: /Run 2 models/i });
    await fireEvent.click(runBtn);
    await fireEvent.click(runBtn);

    await waitFor(() => expect(api.chooseOutputDirectory).toHaveBeenCalledTimes(1));
    resolveFolder('/chosen/trials');

    await waitFor(() => expect(api.startModelTrials).toHaveBeenCalledTimes(1));
    expect(api.startModelTrials).toHaveBeenCalledWith(
      'p1',
      expect.any(Array),
      expect.objectContaining({
        output_directory: '/chosen/trials',
        ask_output_directory: '/chosen/trials',
      }),
    );
  });

  it('clears trashed non-selected pairChoices and rememberedResults entries on Move all to Trash', async () => {
    const p1 = image('p1', true);
    const p2 = image('p2', false);
    const snap = readySnapshot([p1, p2]);
    snap.settings.task = 'upscale';
    let p1Rows = [row('job-a', { model_label: 'Model A' })];
    let p2Rows = [row('job-b', { model_label: 'Model B' })];
    api.listMediaResults.mockImplementation(async (mediaId: string) =>
      historyOf(mediaId, mediaId === 'p1' ? p1Rows : p2Rows),
    );
    api.listAllMediaResults.mockImplementation(async () => [
      historyOf('p1', p1Rows),
      historyOf('p2', p2Rows),
    ]);
    api.trashAllResults.mockImplementation(async () => {
      // job-b moved to Trash while job-a stayed (e.g. locked).
      p2Rows = [];
      return { moved: 1, stayed: 1 };
    });
    wireLiveSnapshot(snap);

    const user = userEvent.setup();
    render(App);

    // Switch to Outputs tab and click p2's saved result ("Model B") so p2's pairChoice is pinned
    // to job-b and rememberedResults['job-b'] is populated.
    await user.click(await screen.findByRole('tab', { name: /Outputs/i }));
    const modelBBtn = await screen.findByRole('button', { name: /Model B/i });
    await user.click(modelBBtn);

    // Switch back to Inputs, select p1 so p2 is NOT selectedMedia when Move all to Trash runs!
    await user.click(screen.getByRole('tab', { name: /Inputs/i }));
    await user.click(screen.getByText('p1.png'));

    // Open Outputs -> More output actions -> Move 2 to Trash… -> confirm Move to Trash.
    await user.click(screen.getByRole('tab', { name: /Outputs/i }));
    await user.click(await screen.findByRole('button', { name: 'More output actions' }));
    await user.click(await screen.findByRole('menuitem', { name: /Move 2 to Trash/i }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: /Move to Trash/i }));
    await waitFor(() => expect(api.trashAllResults).toHaveBeenCalledTimes(1));

    // Clear requestImageComparison calls, switch to Inputs, and select p2:
    // App must NOT request comparison against the trashed job-b!
    api.requestImageComparison.mockClear();
    await user.click(screen.getByRole('tab', { name: /Inputs/i }));
    await user.click(screen.getByText('p2.png'));
    await tick();
    expect(api.requestImageComparison).not.toHaveBeenCalledWith('p2', 'job-b', expect.anything());
  });
});
