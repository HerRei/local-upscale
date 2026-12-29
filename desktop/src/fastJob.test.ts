// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App.svelte';
import { demoSnapshot } from './lib/demo';
import type { AppSnapshot, MediaItem, WorkerEnvelope } from './lib/types';

/** The start button of the open file: one name in every state (`…` while the folder is asked). */
const START_ONE = /^Process this (image|video)…?$/;

const api = vi.hoisted(() => {
  let workerHandler: ((message: WorkerEnvelope) => void) | null = null;
  return {
    getWorkerHandler: () => workerHandler,
    resetWorkerHandler: () => {
      workerHandler = null;
    },
    isTauri: vi.fn(() => true),
    bootstrap: vi.fn(),
    refreshSnapshot: vi.fn(),
    getCacheSize: vi.fn(async () => 0),
    clearCache: vi.fn(async () => 0),
    setRunLowPriority: vi.fn(async () => undefined),
    chooseMediaFiles: vi.fn(async () => []),
    chooseMediaFolder: vi.fn(async () => null),
    chooseOutputDirectory: vi.fn(async () => null),
    previewOutputName: vi.fn(async () => ({ name: 'photo_4x.png' })),
    chooseModelDirectory: vi.fn(async () => null),
    setModelDirectory: vi.fn(async () => undefined),
    resetModelDirectory: vi.fn(async () => undefined),
    listenForModelMove: vi.fn(async () => () => {}),
    dismissGpuDownloadNotice: vi.fn(async () => undefined),
    dismissLinuxMenuPrompt: vi.fn(async () => undefined),
    installLinuxMenu: vi.fn(async () => undefined),
    uninstallLinuxMenu: vi.fn(async () => undefined),
    refreshEngineCatalog: vi.fn(async () => []),
    installEngine: vi.fn(async () => undefined),
    cancelEngineInstall: vi.fn(async () => undefined),
    useEngine: vi.fn(async () => undefined),
    removeEngine: vi.fn(async () => undefined),
    chooseEngineManifest: vi.fn(async () => null),
    importEngine: vi.fn(async () => undefined),
    listenForEngineStatus: vi.fn(async () => () => {}),
    chooseCustomModel: vi.fn(async () => null),
    checkpointConsent: vi.fn(async () => false),
    addMedia: vi.fn(async () => []),
    addRequestMedia: vi.fn(async () => []),
    approveUntrustedLaunchRequest: vi.fn(async () => []),
    dismissUntrustedLaunchRequest: vi.fn(async () => undefined),
    selectMedia: vi.fn(async (_id: string) => undefined),
    getStepStrokes: vi.fn(async () => []),
    setStepStrokes: vi.fn(async () => undefined),
    removeMedia: vi.fn(async () => undefined),
    clearMedia: vi.fn(async () => undefined),
    clearResults: vi.fn(async () => undefined),
    saveSettings: vi.fn(async () => undefined),
    planJob: vi.fn(async () => []),
    systemAccent: vi.fn(async () => null),
    recordFrontendError: vi.fn(async () => undefined),
    setPreference: vi.fn(async () => undefined),
    startJobs: vi.fn(async () => undefined),
    startEdit: vi.fn(async () => undefined),
    cancelJobs: vi.fn(async () => undefined),
    cancelMediaJobs: vi.fn(async () => undefined),
    retryJobOnCpu: vi.fn(async () => undefined),
    retryEngine: vi.fn(async () => undefined),
    downloadModel: vi.fn(async () => undefined),
    downloadModels: vi.fn(async () => undefined),
    cancelModelDownload: vi.fn(async () => undefined),
    cancelAllDownloads: vi.fn(async () => undefined),
    removeModel: vi.fn(async () => undefined),
    probePath: vi.fn(async () => undefined),
    requestThumbnail: vi.fn(async () => undefined),
    listAllResults: vi.fn(async () => []),
    listMediaResults: vi.fn(async () => ({
      media_id: 'photo-1',
      results: [],
      total_count: 0,
      completed_count: 0,
      available_count: 0,
      default_result_id: null,
      next_before: null,
    })),
    requestImageComparison: vi.fn(async () => null),
    requestPreviewRegions: vi.fn(async () => undefined),
    clearPreviewRegions: vi.fn(async () => undefined),
    notePreviewCrop: vi.fn(async () => undefined),
    requestCompare: vi.fn(async () => undefined),
    requestCompareRegions: vi.fn(async () => undefined),
    clearCompareRegions: vi.fn(async () => undefined),
    prepareCompareVideo: vi.fn(async () => null),
    revealResult: vi.fn(async () => undefined),
    openResult: vi.fn(async () => undefined),
    saveResultAs: vi.fn(async () => null),
    useResultAsInput: vi.fn(async () => ''),
    listRecipes: vi.fn(async () => []),
    saveRecipe: vi.fn(async () => undefined),
    deleteRecipe: vi.fn(async () => undefined),
    updateRecipe: vi.fn(async () => undefined),
    estimateStart: vi.fn(async () => null),
    estimateEdit: vi.fn(async () => null),
    estimateTrial: vi.fn(async () => null),
    startSpeedProbe: vi.fn(async () => undefined),
    stopSpeedProbe: vi.fn(async () => undefined),
    startBenchmark: vi.fn(async () => undefined),
    cancelBenchmark: vi.fn(async () => undefined),
    getBenchmarkPlan: vi.fn(async () => null),
    getBenchmarkResults: vi.fn(async () => []),
    requestPatchPreview: vi.fn(async () => undefined),
    cancelPatchPreview: vi.fn(async () => undefined),
    findDust: vi.fn(async () => ({ count: 0, boxes: [], mask_data_url: '' })),
    cancelFindDust: vi.fn(async () => undefined),
    findText: vi.fn(async () => ({ lines: [] })),
    cancelFindText: vi.fn(async () => undefined),
    findStamps: vi.fn(async () => ({ regions: [], width: 0, height: 0 })),
    cancelFindStamps: vi.fn(async () => undefined),
    suggestPlan: vi.fn(async () => null),
    cancelSuggestPlan: vi.fn(async () => undefined),
    useSuggestion: vi.fn(async () => undefined),
    getCrashReports: vi.fn(async () => []),
    dismissCrashReports: vi.fn(async () => undefined),
    deleteCrashReport: vi.fn(async () => undefined),
    openCrashFolder: vi.fn(async () => undefined),
    chooseEditRuntime: vi.fn(async () => null),
    chooseEditReferences: vi.fn(async () => []),
    addEditReferences: vi.fn(async () => []),
    removeEditReference: vi.fn(async () => undefined),
    chooseEditUserLoras: vi.fn(async () => ({ added: [], errors: [] })),
    removeEditUserLora: vi.fn(async () => undefined),
    setEditUserLoraWeight: vi.fn(async () => undefined),
    prepareVideoComparison: vi.fn(async () => null),
    cancelVideoComparison: vi.fn(async () => undefined),
    makeSequenceProxy: vi.fn(async () => undefined),
    cancelSequenceProxy: vi.fn(async () => undefined),
    checkUpdates: vi.fn(async () => null),
    downloadUpdate: vi.fn(async () => undefined),
    installUpdate: vi.fn(async () => undefined),
    dismissUpdate: vi.fn(async () => undefined),
    openExternalUrl: vi.fn(async () => undefined),
    openDownloadPage: vi.fn(async () => undefined),
    openIntelMacHelp: vi.fn(async () => undefined),
    openModelLicense: vi.fn(async () => undefined),
    openModelSource: vi.fn(async () => undefined),
    openEditLink: vi.fn(async () => undefined),
    openPrivacyPage: vi.fn(async () => undefined),
    openLeaderboardPage: vi.fn(async () => undefined),
    benchmarkLeaderboardConfigured: vi.fn(async () => false),
    fetchBenchmarkLeaderboard: vi.fn(async () => ({ entries: [], total_runs: 0 })),
    submitBenchmarkLeaderboard: vi.fn(async () => undefined),
    consumeLaunchIntents: vi.fn(async () => []),
    getAutopilotPreferences: vi.fn(async () => null),
    getUpdateStatus: vi.fn(async () => null),
    listenForWorker: vi.fn(async (handler: (message: WorkerEnvelope) => void) => {
      workerHandler = handler;
      return () => {
        workerHandler = null;
      };
    }),
    listenForStateChange: vi.fn(async (_handler: () => void) => () => {}),
    listenForNativeMenu: vi.fn(async () => () => {}),
    listenForLaunchIntent: vi.fn(async () => () => {}),
    listenForSecondCopy: vi.fn(async () => () => {}),
    listenForFileDrops: vi.fn(async () => () => {}),
    listenForUpdate: vi.fn(async () => () => {}),
    listenForVideoPlayback: vi.fn(async () => () => {}),
    trashResult: vi.fn(async () => ({ code: 'trashed' })),
    trashAllResults: vi.fn(async (_jobIds: string[]) => ({ moved: 0, stayed: 0 })),
    reorderQueue: vi.fn(async () => undefined),
    removeQueued: vi.fn(async () => undefined),
    setMediaSettings: vi.fn(async () => undefined),
  };
});

vi.mock('./lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./lib/api')>();
  return { ...actual, ...api };
});

function photo(id = 'photo-1', selected = true): MediaItem {
  return {
    id,
    name: `${id}.png`,
    path: `/input/${id}.png`,
    kind: 'image',
    width: 1600,
    height: 1067,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,iVBORw0KGgo=',
    probe_status: 'ready',
    error: '',
    selected,
  };
}

function makeSnapshot(overrides: Partial<AppSnapshot['runtime']> = {}): AppSnapshot {
  const s = demoSnapshot();
  s.media = [photo('photo-1', true)];
  s.settings.task = 'upscale';
  s.settings.quality = 'quick';
  s.settings.selected_model_id = 'localsr_quick_x4_v1';
  s.settings.output_scale = 4;
  s.settings.output_location = 'folder';
  s.settings.output_directory = '/out';
  s.settings.check_updates_at_launch = false;
  s.settings.privacy_choice_made = true;
  s.catalog.models = s.catalog.models.map((m) =>
    m.model_id === 'localsr_quick_x4_v1' ? { ...m, installed: true } : m,
  );
  s.engine = {
    protocol_version: 1,
    minimum_protocol_version: 1,
    engine_id: 'localsr.test',
    engine_version: '0.8.0',
    features: ['image'],
    model_formats: ['.safetensors'],
    video_engines: [],
  };
  s.runtime.worker = 'ready';
  s.runtime.status_title = 'Ready';
  s.runtime.status_detail = '';
  Object.assign(s.runtime, overrides);
  return s;
}

async function flushMicrotasks(): Promise<void> {
  for (let i = 0; i < 8; i += 1) {
    await Promise.resolve();
    await tick();
  }
}

describe('F2 fast-job perceived speed (F-1a, F-2, F-3, F-4a/b)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    api.resetWorkerHandler();
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('F-1a: suppresses progress indicator under 500 ms (499/501) and %/ETA before 1 s (999/1001)', async () => {
    const snap = makeSnapshot();
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snap));
    render(App);
    await flushMicrotasks();

    const emit = api.getWorkerHandler()!;
    expect(emit).toBeTruthy();

    emit({ type: 'job_started', data: { job_id: 'job-fast' } });
    emit({
      type: 'progress',
      data: {
        job_id: 'job-fast',
        percentage: 42,
        completed_tiles: 5,
        total_tiles: 12,
        elapsed_seconds: 0.2,
        estimated_remaining_seconds: 15,
      },
    });
    // Flush the 100 ms runtime pulse coalescer, then inspect at 499 ms total.
    await vi.advanceTimersByTimeAsync(499);
    await tick();

    const bar = document.querySelector('.status-bar') as HTMLElement;
    expect(bar.querySelector('[role="progressbar"]')).toBeNull();
    expect(bar.textContent).not.toContain('42%');
    expect(bar.textContent).not.toMatch(/ETA|left/);

    // At 501 ms: progress indicator appears, but % and ETA remain suppressed until 1 s.
    await vi.advanceTimersByTimeAsync(2);
    await tick();
    expect(bar.querySelector('[role="progressbar"]')).not.toBeNull();
    expect(bar.textContent).not.toContain('42%');
    expect(bar.textContent).not.toMatch(/ETA|left/);

    // At 999 ms: % and ETA still suppressed.
    await vi.advanceTimersByTimeAsync(498);
    await tick();
    expect(bar.textContent).not.toContain('42%');
    expect(bar.textContent).not.toMatch(/ETA|left/);

    // At 1001 ms: % and ETA appear.
    await vi.advanceTimersByTimeAsync(2);
    await tick();
    expect(bar.textContent).toContain('42%');
    expect(bar.textContent).toMatch(/ETA/);
  });

  it('F-4a/b: shows Saving… and disables single-job Cancel at 300 ms (299/301), deferring file actions until job_completed', async () => {
    const snap = makeSnapshot();
    snap.jobs = [
      {
        id: 'job-save',
        media_id: 'photo-1',
        media_name: 'photo-1.png',
        media_kind: 'image',
        status: 'running',
        progress: 40,
        output_path: '',
        error: '',
        created_at: 1,
      },
    ];
    snap.runtime.active_job_id = 'job-save';
    snap.runtime.status_title = 'Enhancing';
    snap.runtime.progress = 40;
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snap));
    render(App);
    await flushMicrotasks();

    const emit = api.getWorkerHandler()!;
    // Last tile arrives (progress = 100) — must NOT trigger Saving… before save status + 300 ms.
    emit({
      type: 'progress',
      data: { job_id: 'job-save', percentage: 100, completed_tiles: 12, total_tiles: 12 },
    });
    // Message 2: write begins.
    emit({
      type: 'engine_status',
      data: {
        job_id: 'job-save',
        message: 'Writing a 6,400 × 4,268 PNG (27 MP).',
        saving: true,
      },
    });
    emit({
      type: 'result_picture_ready',
      data: { job_id: 'job-save', width: 6400, height: 4268 },
    });
    emit({
      type: 'preview_ready',
      data: {
        job_id: 'job-save',
        image_path: '',
        width: 6400,
        height: 4268,
        preview_width: 2048,
        preview_height: 1366,
        preview_url: 'data:image/png;base64,iVBORw0KGgo=',
      },
    });

    // At 299 ms: NOT Saving… yet, Cancel still enabled, no file actions.
    await vi.advanceTimersByTimeAsync(299);
    await tick();
    const bar = document.querySelector('.status-bar') as HTMLElement;
    expect(bar.querySelector('.status-copy strong')?.textContent).not.toBe('Saving…');
    const cancelBtn = screen.getByRole('button', { name: 'Cancel' }) as HTMLButtonElement;
    expect(cancelBtn.disabled).toBe(false);
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Show in/ })).toBeNull();

    // At 301 ms: title becomes Saving…, single-job Cancel is disabled with exact title, file actions still absent.
    await vi.advanceTimersByTimeAsync(2);
    await tick();
    expect(bar.querySelector('.status-copy strong')?.textContent).toBe('Saving…');
    expect((screen.getByRole('button', { name: 'Cancel' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect(screen.getByRole('button', { name: 'Cancel' }).getAttribute('title')).toBe(
      'The photo is finished and is being saved.',
    );
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Show in/ })).toBeNull();
  });

  it('F-2: shows no idle status text for engine startup or warm-up; shows Starting engine… only after Start is pressed', async () => {
    const snap = makeSnapshot({
      worker: 'starting',
      status_title: 'Starting engine',
      status_detail: 'The inference process is loading.',
    });
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snap));
    render(App);
    await flushMicrotasks();

    const bar = document.querySelector('.status-bar') as HTMLElement;
    expect(bar.textContent).not.toMatch(/Starting engine|inference process is loading/i);

    const emit = api.getWorkerHandler()!;
    emit({ type: 'worker_ready', data: {} });
    await tick();
    expect(bar.textContent).not.toMatch(/Checking engine|Negotiating/i);

    // Idle warm-up status must stay silent.
    emit({ type: 'engine_status', data: { message: 'Warming up model…' } });
    await tick();
    expect(bar.textContent).not.toContain('Warming up model…');

    // Pressing Start while engine is still starting reveals Starting engine…
    const startBtn = screen.getByRole('button', { name: START_ONE }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(false);
    await fireEvent.click(startBtn);
    await tick();
    expect(bar.querySelector('.status-copy strong')?.textContent).toBe('Starting engine…');
  });

  it('F-04: cancels a pending single-photo Start when selection changes before engine ready', async () => {
    const snap = makeSnapshot({
      worker: 'starting',
      status_title: 'Starting engine',
      status_detail: 'The inference process is loading.',
    });
    snap.media = [photo('photo-1', true), photo('photo-2', false)];
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(snap));
    api.selectMedia.mockImplementation(async (id: string) => {
      snap.media = snap.media.map((item) => ({ ...item, selected: item.id === id }));
      return undefined;
    });
    render(App);
    await flushMicrotasks();

    const startOne = screen.getByRole('button', {
      name: 'Process this image',
    }) as HTMLButtonElement;
    expect(startOne.disabled).toBe(false);
    await fireEvent.click(startOne);
    await tick();

    const bar = document.querySelector('.status-bar') as HTMLElement;
    expect(bar.querySelector('.status-copy strong')?.textContent).toBe('Starting engine…');

    // Switch selection from photo-1 to photo-2 while engine is still booting.
    const photoB = screen.getByRole('button', { name: /^photo-2\.png/ });
    await fireEvent.click(photoB);
    await flushMicrotasks();

    // Worker finishes booting and reports ready.
    const emit = api.getWorkerHandler()!;
    snap.runtime.worker = 'ready';
    emit({ type: 'worker_ready', data: {} });
    emit({ type: 'engine_info', data: snap.engine as unknown as Record<string, unknown> });
    await vi.advanceTimersByTimeAsync(50);
    await flushMicrotasks();

    expect(api.startJobs).not.toHaveBeenCalled();
    expect(bar.textContent).toMatch(/selection changed/i);
  });

  it('F-04: cancels a pending batch Start when the batch changes before engine ready', async () => {
    const snap = makeSnapshot({
      worker: 'starting',
      status_title: 'Starting engine',
      status_detail: 'The inference process is loading.',
    });
    snap.media = [photo('photo-1', true), photo('photo-2', false)];
    const stateHandlers: (() => void)[] = [];
    api.listenForStateChange.mockImplementation(async (handler: () => void) => {
      stateHandlers.push(handler);
      return () => {
        const idx = stateHandlers.indexOf(handler);
        if (idx >= 0) stateHandlers.splice(idx, 1);
      };
    });
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(snap));
    render(App);
    await flushMicrotasks();

    const startAll = screen.getByRole('button', {
      name: 'Process all images 2',
    }) as HTMLButtonElement;
    expect(startAll.disabled).toBe(false);
    await fireEvent.click(startAll);
    await tick();

    const bar = document.querySelector('.status-bar') as HTMLElement;
    expect(bar.querySelector('.status-copy strong')?.textContent).toBe('Starting engine…');

    // A third file enters the batch while the engine is still booting.
    snap.media = [photo('photo-1', true), photo('photo-2', false), photo('photo-3', false)];
    for (const handler of stateHandlers) handler();
    await vi.advanceTimersByTimeAsync(200);
    await flushMicrotasks();

    // Worker finishes booting and reports ready.
    const emit = api.getWorkerHandler()!;
    snap.runtime.worker = 'ready';
    emit({ type: 'worker_ready', data: {} });
    emit({ type: 'engine_info', data: snap.engine as unknown as Record<string, unknown> });
    await vi.advanceTimersByTimeAsync(50);
    await flushMicrotasks();

    expect(api.startJobs).not.toHaveBeenCalled();
    expect(bar.textContent).toMatch(/selection changed/i);
  });

  it('F-04: resumes a pending Start when selection and settings are unchanged on engine ready', async () => {
    const snap = makeSnapshot({
      worker: 'starting',
      status_title: 'Starting engine',
      status_detail: 'The inference process is loading.',
    });
    snap.media = [photo('photo-1', true), photo('photo-2', false)];
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(snap));
    render(App);
    await flushMicrotasks();

    const startOne = screen.getByRole('button', {
      name: 'Process this image',
    }) as HTMLButtonElement;
    await fireEvent.click(startOne);
    await tick();

    const emit = api.getWorkerHandler()!;
    snap.runtime.worker = 'ready';
    emit({ type: 'worker_ready', data: {} });
    emit({ type: 'engine_info', data: snap.engine as unknown as Record<string, unknown> });
    await vi.advanceTimersByTimeAsync(50);
    await flushMicrotasks();

    expect(api.startJobs).toHaveBeenCalledTimes(1);
    expect(api.startJobs).toHaveBeenCalledWith(
      expect.objectContaining({ media_ids: ['photo-1'], batch_mode: false }),
    );
  });

  it.each([
    { savedDevice: 'mps', chosenDevice: 'mps', automatic: true, delayed: false },
    { savedDevice: 'mps', chosenDevice: 'mps', automatic: false, delayed: true },
    { savedDevice: 'cuda:0', chosenDevice: 'cuda:0', automatic: true, delayed: false },
    { savedDevice: 'cuda:0', chosenDevice: 'cuda:0', automatic: true, delayed: true },
    { savedDevice: 'directml:0', chosenDevice: 'cuda:0', automatic: true, delayed: true },
  ])(
    'resumes Start on $chosenDevice after hardware detection (saved $savedDevice, automatic=$automatic, delayed=$delayed)',
    async ({ savedDevice, chosenDevice, automatic, delayed }) => {
      const snap = makeSnapshot({
        worker: 'starting',
        status_title: 'Starting engine',
        status_detail: 'The inference process is loading.',
      });
      snap.settings.device_id = savedDevice;
      snap.settings.automatic_device = automatic;
      snap.settings.automatic_device_migrated = true;
      snap.capabilities.devices[0].name = 'CPU · detecting hardware';
      api.bootstrap.mockResolvedValue(structuredClone(snap));
      api.refreshSnapshot.mockImplementation(async () => structuredClone(snap));
      render(App);
      await flushMicrotasks();

      await fireEvent.click(screen.getByRole('button', { name: START_ONE }));
      await tick();
      expect(api.startJobs).not.toHaveBeenCalled();

      const emit = api.getWorkerHandler()!;
      snap.runtime.worker = 'ready';
      emit({ type: 'worker_ready', data: {} });
      emit({ type: 'engine_info', data: snap.engine as unknown as Record<string, unknown> });
      if (delayed) {
        await vi.advanceTimersByTimeAsync(50);
        await flushMicrotasks();
        expect(api.startJobs).not.toHaveBeenCalled();
      }

      const cpu = { ...snap.capabilities.devices[0], name: 'CPU', total_memory: 16 * 1024 ** 3 };
      snap.capabilities = {
        ...snap.capabilities,
        system_ram_total: 16 * 1024 ** 3,
        devices: [
          cpu,
          {
            ...cpu,
            id: chosenDevice,
            type: chosenDevice.split(':')[0],
            name: 'GPU',
            total_memory: 8 * 1024 ** 3,
            free_memory: 6 * 1024 ** 3,
            supports_fp16: true,
          },
        ],
        device_choice: { device_id: chosenDevice, code: 'picked' },
      };
      snap.settings.device_id = chosenDevice;
      emit({
        type: 'capabilities_info',
        data: structuredClone(snap.capabilities) as unknown as Record<string, unknown>,
      });
      await vi.advanceTimersByTimeAsync(150);
      await flushMicrotasks();

      const bar = document.querySelector('.status-bar') as HTMLElement;
      expect(bar.textContent).not.toMatch(/settings changed/i);
      expect(api.startJobs).toHaveBeenCalledTimes(1);
      expect(api.startJobs).toHaveBeenCalledWith(
        expect.objectContaining({
          device: chosenDevice,
          ...(automatic ? { automatic_device: true } : {}),
        }),
      );
      if (!automatic)
        expect(api.startJobs).not.toHaveBeenCalledWith(
          expect.objectContaining({ automatic_device: true }),
        );
    },
  );

  it('F-04: cancels a pending Start when settings change before engine ready', async () => {
    const snap = makeSnapshot({
      worker: 'starting',
      status_title: 'Starting engine',
      status_detail: 'The inference process is loading.',
    });
    snap.media = [photo('photo-1', true)];
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockImplementation(async () => structuredClone(snap));
    render(App);
    await flushMicrotasks();

    await fireEvent.click(screen.getByRole('button', { name: START_ONE }));
    await tick();

    // Change scale from 4× to 2× while the engine is still booting.
    await fireEvent.click(screen.getByRole('radio', { name: '2×' }));
    await flushMicrotasks();

    const emit = api.getWorkerHandler()!;
    snap.runtime.worker = 'ready';
    emit({ type: 'worker_ready', data: {} });
    emit({ type: 'engine_info', data: snap.engine as unknown as Record<string, unknown> });
    await vi.advanceTimersByTimeAsync(50);
    await flushMicrotasks();

    expect(api.startJobs).not.toHaveBeenCalled();
    const bar = document.querySelector('.status-bar') as HTMLElement;
    expect(bar.textContent).toMatch(/settings changed/i);
  });

  it('F-1a: keeps viewport zoom and pan unchanged across job_started and job_completed', async () => {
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

    const snap = makeSnapshot();
    snap.jobs = [
      {
        id: 'job-prev',
        media_id: 'photo-1',
        media_name: 'photo-1.png',
        media_kind: 'image',
        status: 'completed',
        progress: 100,
        output_path: '/out/prev.png',
        error: '',
        created_at: 1,
      },
    ];
    snap.runtime.last_output_path = '/out/prev.png';
    snap.runtime.result_preview_data_url = 'data:image/png;base64,iVBORw0KGgo=';
    api.bootstrap.mockResolvedValue(structuredClone(snap));
    api.refreshSnapshot.mockResolvedValue(structuredClone(snap));
    render(App);
    await flushMicrotasks();

    const zoomIn = screen.getByRole('button', { name: 'Zoom in' });
    await fireEvent.click(zoomIn);
    await fireEvent.click(zoomIn);
    await tick();
    const zoomReadoutBefore = document.querySelector('.zoom-readout')?.textContent?.trim();
    expect(zoomReadoutBefore).not.toBe('100%');

    const emit = api.getWorkerHandler()!;
    emit({ type: 'job_started', data: { job_id: 'job-2' } });
    await tick();
    emit({
      type: 'job_completed',
      data: { job_id: 'job-2', output_path: '/out/job-2.png', elapsed_seconds: 1 },
    });
    await tick();

    const zoomReadoutAfter = document.querySelector('.zoom-readout')?.textContent?.trim();
    expect(zoomReadoutAfter).toBe(zoomReadoutBefore);
  });
});
