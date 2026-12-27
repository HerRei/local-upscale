// @vitest-environment jsdom

import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { afterEach, expect, it, vi } from 'vitest';
import { forgetBenchmarkAsks, markBenchmarkAsked } from './leaderboardShare';
import { resetLocaleForTests, setLocalePreference, translate } from './i18n';
import { sectionActionFor, type StatusBarActions, type StatusBarView } from './statusBar';
import type { SectionPhase } from './videoSection';
import App from '../App.svelte';
import StatusBar from '../StatusBar.svelte';
import appSource from '../App.svelte?raw';
import * as api from './api';
import { demoSnapshot } from './demo';

afterEach(() => {
  localStorage.clear();
  forgetBenchmarkAsks();
  vi.restoreAllMocks();
  resetLocaleForTests();
});

it('keeps the preview-menu window listener in App and binds the status bar to it', () => {
  const windowListener = appSource.match(/<svelte:window\b[^>]*>/)?.[0];
  const statusBar = appSource.match(/<StatusBar\b[^>]*>/)?.[0];

  expect(windowListener).toContain('on:keydown={previewMenuKeyDown}');
  expect(windowListener).toContain('on:pointerdown={previewMenuPointerDown}');
  expect(statusBar).toBeDefined();
  expect(appSource.indexOf(windowListener!)).toBeLessThan(appSource.indexOf(statusBar!));
  expect(statusBar).toContain('view={statusBarView}');
  expect(statusBar).toContain('actions={statusBarActions}');
  expect(statusBar).toMatch(/bind:anchor=\{previewMenuAnchor\}/);
  expect(statusBar).toMatch(/bind:button=\{previewMenuBtn\}/);
  expect(statusBar).toMatch(/bind:previewMenuOpen\b/);
});

it('consumes Escape while the preview menu is open and returns focus to its button', async () => {
  const snapshot = structuredClone(demoSnapshot());
  snapshot.media = [
    {
      id: 'clip',
      path: '/input/clip.mp4',
      name: 'clip.mp4',
      kind: 'video',
      width: 640,
      height: 480,
      frame_count: 240,
      fps: 24,
      duration_seconds: 10,
      preview_data_url: 'data:image/png;base64,iVBORw0KGgo=',
      probe_status: 'ready',
      error: '',
      selected: true,
    },
  ];
  Object.assign(snapshot.settings, {
    task: 'video',
    quality: 'quick',
    deflicker: true,
    selected_model_id: 'span_photo_x4',
    output_scale: 2,
    check_updates_at_launch: false,
  });
  snapshot.runtime.worker = 'ready';
  snapshot.engine = {
    protocol_version: 1,
    minimum_protocol_version: 1,
    engine_id: 'localsr.test',
    engine_version: '0.0.11-alpha',
    features: ['image', 'video_frame', 'patch_preview'],
    model_formats: ['.safetensors'],
    video_engines: ['spandrel_image'],
  };
  vi.spyOn(api, 'bootstrap').mockResolvedValue(snapshot);

  render(App);
  const trigger = await screen.findByRole('button', { name: 'Preview', expanded: false });
  await fireEvent.click(trigger);
  const menu = screen.getByRole('menu', { name: 'Preview options' });
  const item = within(menu).getByRole('menuitem', { name: /Square on this frame/ });
  await fireEvent.pointerDown(item);
  expect(screen.getByRole('menu', { name: 'Preview options' })).toBe(menu);

  item.focus();
  const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
  await fireEvent(item, escape);
  expect(escape.defaultPrevented).toBe(true);
  expect(screen.queryByRole('menu', { name: 'Preview options' })).toBeNull();
  expect(document.activeElement).toBe(trigger);
});

it.each<{ phase: SectionPhase; label: string; action: 'start' | 'stop' | 'close' | null }>([
  { phase: { kind: 'ready', seconds: 110 }, label: 'Preview · about 1:50', action: 'start' },
  { phase: { kind: 'ready', seconds: null }, label: 'Preview', action: 'start' },
  {
    phase: { kind: 'ready', seconds: 110, download: '1.3 GB' },
    label: 'Download 1.3 GB, then preview',
    action: 'start',
  },
  {
    phase: { kind: 'running', frame: 10, frames: 120, seconds: 10 },
    label: 'Stop',
    action: 'stop',
  },
  {
    phase: { kind: 'done', stale: true, seconds: 110 },
    label: 'Preview again · about 1:50',
    action: 'start',
  },
  {
    phase: { kind: 'done', stale: true, seconds: null },
    label: 'Preview again',
    action: 'start',
  },
  {
    phase: { kind: 'done', stale: false, seconds: 110 },
    label: 'Close preview',
    action: 'close',
  },
  { phase: { kind: 'failed', error: 'Out of memory' }, label: 'Try again', action: 'start' },
  { phase: { kind: 'empty', reason: 'Nothing to run' }, label: 'Preview', action: null },
])('offers $label for a section in phase $phase.kind', ({ phase, label, action }) => {
  expect(sectionActionFor(phase, translate)).toEqual({ label, action });
});

it('drives the foot preview button state machine and square menu item across all states', async () => {
  const mod = (await import('./statusBar')) as Record<string, unknown>;
  expect(typeof mod.footPreviewButtonFor).toBe('function');
  expect(typeof mod.squareMenuItemFor).toBe('function');

  const footPreviewButtonFor = mod.footPreviewButtonFor as (
    view: Record<string, unknown>,
    tr: typeof translate,
  ) => {
    label: string;
    active: boolean;
    ariaPressed: boolean | undefined;
    disabled: boolean;
    title: string;
    action: string | null;
    isMenu: boolean;
  };
  const squareMenuItemFor = mod.squareMenuItemFor as (
    view: Record<string, unknown>,
    tr: typeof translate,
  ) => {
    label: string;
    disabled: boolean;
    title: string | undefined;
  };

  const base = {
    sectionOn: false,
    sectionState: { kind: 'ready' as const, seconds: null },
    preparing: false,
    anyPreviewOn: false,
    patchOn: false,
    bothPreviewsOffered: false,
    squareOffered: true,
    patchNeedsDownload: false,
    patchDownloadSize: '',
    offline: false,
    footPreviewDisabled: false,
    footPreviewTitle: 'Drag or place one square on this photo to preview the final output (P)',
  };

  // Closed, installed
  expect(footPreviewButtonFor(base, translate)).toMatchObject({
    label: 'Preview',
    active: false,
    ariaPressed: false,
    disabled: false,
    action: 'toggle',
  });

  // Closed, download needed
  expect(
    footPreviewButtonFor(
      { ...base, patchNeedsDownload: true, patchDownloadSize: '120 MB' },
      translate,
    ),
  ).toMatchObject({
    label: 'Download 120 MB, then preview',
    active: false,
    ariaPressed: undefined,
    disabled: false,
    action: 'download',
  });

  // Closed, download needed, unknown size
  expect(
    footPreviewButtonFor({ ...base, patchNeedsDownload: true, patchDownloadSize: '' }, translate),
  ).toMatchObject({
    label: 'Download, then preview',
    active: false,
    ariaPressed: undefined,
    action: 'download',
  });

  // Square open and healthy
  expect(
    footPreviewButtonFor({ ...base, anyPreviewOn: true, patchOn: true }, translate),
  ).toMatchObject({
    label: 'Preview on',
    active: true,
    ariaPressed: true,
    action: 'toggle',
  });

  // Square open but blocked on a missing model -> unpressed, no aria-pressed
  expect(
    footPreviewButtonFor(
      {
        ...base,
        anyPreviewOn: true,
        patchOn: true,
        patchNeedsDownload: true,
        patchDownloadSize: '45 MB',
      },
      translate,
    ),
  ).toMatchObject({
    label: 'Download 45 MB, then preview',
    active: false,
    ariaPressed: undefined,
    disabled: false,
    action: 'download',
  });

  // Both previews offered: foot stays menu, square menu item carries download size
  expect(
    footPreviewButtonFor(
      {
        ...base,
        bothPreviewsOffered: true,
        patchNeedsDownload: true,
        patchDownloadSize: '120 MB',
      },
      translate,
    ),
  ).toMatchObject({
    label: 'Preview',
    isMenu: true,
    ariaPressed: undefined,
    action: 'menu',
  });
  expect(
    squareMenuItemFor(
      {
        squareDisabled: false,
        squareDisabledReason: '',
        patchNeedsDownload: true,
        patchDownloadSize: '120 MB',
        offline: false,
      },
      translate,
    ),
  ).toEqual({
    label: 'Square on this frame · 120 MB download',
    disabled: false,
    title: undefined,
  });

  // Offline disables download-dependent square menu item with explanation
  expect(
    squareMenuItemFor(
      {
        squareDisabled: false,
        squareDisabledReason: '',
        patchNeedsDownload: true,
        patchDownloadSize: '120 MB',
        offline: true,
      },
      translate,
    ),
  ).toEqual({
    label: 'Square on this frame · 120 MB download',
    disabled: true,
    title: 'Connect to the internet to download the required models.',
  });
});

it('strips SOV download title suffixes when dlPrefix is empty in StatusBar', () => {
  setLocalePreference('de');
  const snapshot = demoSnapshot();
  const noop = async () => {};
  const view = {
    runtime: { ...snapshot.runtime, active_job_id: 'job-1', worker: 'ready', progress: 0.5 },
    settings: snapshot.settings,
    booting: false,
    cancelling: false,
    saving: false,
    savingShown: false,
    optimisticRun: false,
    optimisticRunCount: 0,
    startingEngine: false,
    showJobProgress: true,
    showProgressNumbers: false,
    selectedIsSaving: false,
    activeStepTitle: '',
    downloadStatus: {
      count: 1,
      title: 'SPAN wird heruntergeladen',
      detail: '42%',
      percent: 42,
      resuming: false,
      preparingOnly: false,
    },
    preparing: false,
    downloadFailureLine: null,
    effectiveStatusTitle: 'Verarbeitung',
    queuedCount: 0,
    activityDetail: 'Bild wird skaliert',
    downloadedNote: '',
    visibleStoppedNote: '',
    idleSummary: '',
    runningStatusDetail: '',
    effectiveStatusDetail: '',
    downloadDetailText: '',
    folderScanNote: '',
    resumedQueueNote: '',
    addNote: '',
    skippedUnreadableNote: '',
    allBlockedNote: '',
    savedCopyNote: '',
    hardwareNote: '',
    hardwareHint: null,
    queueEta: null,
    nextQueueEstimate: null,
    shownEta: { current: null, queue: null, next: null },
    livePreviewWarning: '',
    retryingEngine: false,
    resultActionsVisible: false,
    selectedOutputName: '',
    resultActions: { reveal: 'Show', open: 'Open' },
    canSaveResultAs: false,
    savingResultCopy: false,
    queueStuck: false,
    addLabel: { pair: false },
    addSingleDisabled: false,
    addSingleTitle: '',
    canAddMore: false,
    addMoreTitle: '',
    canCancelSelectedImage: false,
    cancellingImage: false,
    selectedIsRunning: true,
    selectedMedia: undefined,
    inflightJobCount: 1,
    preparingCancelled: false,
    activeDownloads: [],
    preparingPendingIds: [],
    cancellingDownloads: false,
    squareOffered: false,
    sectionOffer: false,
    sectionOn: false,
    sectionState: { kind: 'ready', seconds: null },
    anyPreviewOn: false,
    bothPreviewsOffered: false,
    footPreviewDisabled: false,
    footPreviewTitle: '',
    squareDisabled: false,
    squareDisabledReason: '',
    sectionDisabled: false,
    sectionDisabledReason: '',
    scopeChoice: false,
    canStartOne: false,
    canPrepareOne: false,
    oneTitle: '',
    startBlockReason: '',
    offerEditRest: false,
    canStartAll: false,
    canPrepareAll: false,
    allTitle: '',
    allBlockReason: '',
    downloads: { models: [], totalBytes: 0, missing: false },
    allPhrase: '',
    canStartRest: false,
    editBatchLeft: [],
    canPrepare: false,
    singleHint: '',
    startVerb: 'Start',
    startAfterOffer: false,
    batchLabel: false,
    queueSelection: [],
    startAfterDownload: '',
    canStart: false,
  } as unknown as StatusBarView;
  const actions = {
    openDownloadLibrary: () => {},
    revealSavedCopy: noop,
    openDownloadPage: noop,
    retryEngine: noop,
    revealResult: noop,
    openResult: noop,
    saveResultAs: noop,
    useResultAsInput: noop,
    addToQueue: noop,
    cancelSelectedImage: noop,
    cancelWork: noop,
    cancelPreparation: noop,
    cancelAllDownloads: noop,
    clickFootPreview: noop,
    startSection: noop,
    stopSection: noop,
    openSquarePreview: noop,
    openSectionPreview: noop,
    startScope: noop,
    startEditRest: noop,
    prepareAndStart: noop,
    armStartAfterDownload: noop,
  } as unknown as StatusBarActions;

  const { container } = render(StatusBar, {
    props: {
      view,
      actions,
      anchor: undefined,
      button: undefined,
      previewMenuOpen: false,
    },
  });
  const text = container.textContent ?? '';
  expect(text).toContain('Außerdem wird SPAN heruntergeladen · 42%');
  expect(text).not.toContain('SPAN wird heruntergeladen heruntergeladen');
});

it('offers View benchmark while running and View benchmark + Dismiss when finished', async () => {
  const snapshot = structuredClone(demoSnapshot());
  snapshot.runtime.worker = 'ready';
  snapshot.runtime.active_job_id = 'benchmark-1';
  snapshot.runtime.status_title = 'Benchmark running';
  snapshot.runtime.status_detail = 'Loading the LocalSR v4 benchmark workload.';
  snapshot.runtime.progress = 35;

  const refreshed = structuredClone(snapshot);
  refreshed.runtime.active_job_id = '';
  refreshed.runtime.status_title = 'Benchmark complete';
  refreshed.runtime.status_detail = 'Recommended: Apple M1 Pro (3.7 s / input MP).';
  refreshed.runtime.progress = 100;

  let workerListener: ((msg: { type: string; data: Record<string, unknown> }) => void) | undefined;
  vi.spyOn(api, 'bootstrap').mockResolvedValue(snapshot);
  vi.spyOn(api, 'refreshSnapshot').mockResolvedValue(refreshed);
  vi.spyOn(api, 'listenForWorker').mockImplementation(async (cb) => {
    workerListener = cb as typeof workerListener;
    return () => {};
  });

  render(App);
  const bar = await screen.findByRole('region', { name: 'Actions' });
  expect(await within(bar).findByRole('button', { name: 'View benchmark' })).toBeTruthy();
  expect(within(bar).queryByRole('button', { name: /Add to queue/ })).toBeNull();

  workerListener?.({
    type: 'benchmark_completed',
    data: {
      job_id: 'benchmark-1',
      result: {
        workload_version: 'localsr-benchmark-v4',
        recommended_device: 'mps',
        recommended_device_name: 'Apple M1 Pro',
        recommended_device_seconds_per_input_mp: 3.7,
        total_elapsed_seconds: 60,
        score: 1000,
      },
    },
  });

  const dismissBtn = await within(bar).findByRole('button', { name: 'Dismiss' });
  expect(within(bar).getByText('Benchmark complete')).toBeTruthy();
  expect(within(bar).getByRole('button', { name: 'View benchmark' })).toBeTruthy();

  dismissBtn.focus();
  expect(document.activeElement).toBe(dismissBtn);
  await fireEvent.click(dismissBtn);
  expect(within(bar).queryByText('Benchmark complete')).toBeNull();
  expect(within(bar).getByText('Ready')).toBeTruthy();
  expect(within(bar).queryByRole('button', { name: 'Dismiss' })).toBeNull();
  expect(document.activeElement).not.toBe(document.body);
  expect(document.activeElement instanceof HTMLButtonElement).toBe(true);
  expect((document.activeElement as HTMLButtonElement).disabled).toBe(false);
});

it('opens Settings > Benchmark directly from View benchmark and clears stale benchmark status', async () => {
  const snapshot = structuredClone(demoSnapshot());
  snapshot.runtime.worker = 'ready';
  snapshot.runtime.active_job_id = '';
  snapshot.runtime.status_title = 'Benchmark complete';
  snapshot.runtime.status_detail = 'Recommended: Apple M1 Pro (3.7 s / input MP).';
  snapshot.runtime.progress = 100;
  vi.spyOn(api, 'bootstrap').mockResolvedValue(snapshot);
  vi.spyOn(api, 'refreshSnapshot').mockResolvedValue(snapshot);

  render(App);
  const bar = await screen.findByRole('region', { name: 'Actions' });
  const viewBtn = await within(bar).findByRole('button', { name: 'View benchmark' });
  await fireEvent.click(viewBtn);

  const dialog = await screen.findByRole('dialog', { name: 'Settings' });
  expect(within(dialog).getByRole('heading', { name: 'Benchmark' })).toBeTruthy();
  expect(within(bar).queryByText('Benchmark complete')).toBeNull();
});

it('rescues keyboard focus to an enabled control when dismissing a benchmark with no open media', async () => {
  const snapshot = structuredClone(demoSnapshot());
  snapshot.media = [];
  snapshot.runtime.worker = 'ready';
  snapshot.runtime.active_job_id = '';
  snapshot.runtime.status_title = 'Benchmark complete';
  snapshot.runtime.status_detail = 'Recommended: Apple M1 Pro (3.7 s / input MP).';
  snapshot.runtime.progress = 100;
  vi.spyOn(api, 'bootstrap').mockResolvedValue(snapshot);
  vi.spyOn(api, 'refreshSnapshot').mockResolvedValue(snapshot);

  render(App);
  const bar = await screen.findByRole('region', { name: 'Actions' });
  const dismissBtn = await within(bar).findByRole('button', { name: 'Dismiss' });
  dismissBtn.focus();
  expect(document.activeElement).toBe(dismissBtn);

  await fireEvent.click(dismissBtn);
  expect(within(bar).queryByRole('button', { name: 'Dismiss' })).toBeNull();
  const startBtn = within(bar).getByRole('button', { name: 'Upscale' }) as HTMLButtonElement;
  expect(startBtn.disabled).toBe(true);
  expect(document.activeElement).not.toBe(document.body);
  expect(document.activeElement instanceof HTMLButtonElement).toBe(true);
  expect((document.activeElement as HTMLButtonElement).disabled).toBe(false);
});

function eligibleV4Result(cvPercent = 6.8, completedAtUnix = 1798350000) {
  const stable = cvPercent <= 5.0;
  const makeRow = (
    preset: 'quick' | 'best' | 'cleanup',
    device: string,
    deviceType: string,
    modelId: string,
    seconds: number,
    partScore: number,
    psnr: number | null,
    cv: number,
  ) => ({
    device,
    device_type: deviceType,
    device_name: device === 'neural-engine' ? 'Apple Neural Engine' : 'Apple M1 Pro',
    device_slot: 0,
    preset,
    model_id: modelId,
    model_name: preset,
    seconds_per_input_mp: seconds,
    part_score: partScore,
    score: 1,
    matched_cpu: true,
    psnr_db: psnr,
    cv_percent: cv,
    status: 'ok',
    status_note: null,
    stable: cv <= 5.0,
    thermal_state: 'nominal',
    warmup_iterations: 2,
    scenes: [],
  });
  return {
    workload_version: 'localsr-benchmark-v4',
    workload_check: 'ok',
    spec_digest: '2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13',
    completed_at_unix: completedAtUnix,
    stable,
    cv_percent: cvPercent,
    thermal_state: 'nominal',
    total_elapsed_seconds: 120,
    result_elapsed_seconds: 120,
    recommended_device: 'mps',
    recommended_device_name: 'Apple M1 Pro',
    recommended_device_seconds_per_input_mp: 3.7,
    score: 1003,
    scores: { overall: 1003, cpu: 153, gpu: 779, npu: 1003 },
    device_results: [
      makeRow('quick', 'cpu', 'cpu', 'bench_v4_pulse_64x8', 3.001, 120, null, 1.21),
      makeRow('quick', 'mps', 'mps', 'bench_v4_pulse_64x8', 0.598, 601, 104.37, cvPercent),
      makeRow('quick', 'neural-engine', 'coreml', 'bench_v4_pulse_64x8', 0.3582, 1003, 52.41, 1.46),
      makeRow('best', 'cpu', 'cpu', 'bench_v4_realplksr_64x28', 76.55, 101, null, 0.52),
      makeRow('best', 'mps', 'mps', 'bench_v4_realplksr_64x28', 7.683, 1003, 99.12, 0.31),
      makeRow('cleanup', 'cpu', 'cpu', 'bench_v4_cleanup', 0.0476, 1003, null, 2.05),
    ],
  };
}

it('shows Share score… on a finished 6.8% CV v4 benchmark and opens the leaderboard share dialog', async () => {
  const snapshot = structuredClone(demoSnapshot());
  snapshot.runtime.worker = 'ready';
  snapshot.runtime.active_job_id = '';
  snapshot.runtime.status_title = 'Benchmark complete';
  snapshot.runtime.status_detail = 'Recommended: Apple M1 Pro (3.7 s / input MP).';
  snapshot.runtime.progress = 100;
  snapshot.latest_benchmark = eligibleV4Result(6.8, 1798350123) as never;
  // Even if the run was already seen earlier, clicking Share score… must open the modal.
  markBenchmarkAsked(1798350123);

  vi.spyOn(api, 'bootstrap').mockResolvedValue(snapshot);
  vi.spyOn(api, 'refreshSnapshot').mockResolvedValue(snapshot);
  vi.spyOn(api, 'benchmarkLeaderboardConfigured').mockResolvedValue(true);
  vi.spyOn(api, 'benchmarkShareModelSpeeds').mockResolvedValue([]);

  render(App);
  const bar = await screen.findByRole('region', { name: 'Actions' });
  const shareBtn = await within(bar).findByRole('button', { name: 'Share score…' });
  await fireEvent.click(shareBtn);

  expect(
    await screen.findByRole('dialog', { name: 'Share this result on the public leaderboard?' }),
  ).toBeTruthy();
  expect(within(bar).queryByText('Benchmark complete')).toBeNull();
});

it('hides Share score… when the latest benchmark was already shared or exceeds 10% CV', async () => {
  const sharedSnap = structuredClone(demoSnapshot());
  sharedSnap.runtime.worker = 'ready';
  sharedSnap.runtime.active_job_id = '';
  sharedSnap.runtime.status_title = 'Benchmark complete';
  sharedSnap.runtime.status_detail = 'Recommended: Apple M1 Pro (3.7 s / input MP).';
  sharedSnap.runtime.progress = 100;
  sharedSnap.latest_benchmark = eligibleV4Result(4.2, 1798350999) as never;
  localStorage.setItem(
    'localsr.benchmark.uploaded.v1',
    JSON.stringify({ completedAtUnix: 1798350999, message: 'ok' }),
  );
  vi.spyOn(api, 'bootstrap').mockResolvedValue(sharedSnap);
  vi.spyOn(api, 'refreshSnapshot').mockResolvedValue(sharedSnap);
  vi.spyOn(api, 'benchmarkLeaderboardConfigured').mockResolvedValue(true);

  const first = render(App);
  const bar = await screen.findByRole('region', { name: 'Actions' });
  expect(await within(bar).findByRole('button', { name: 'View benchmark' })).toBeTruthy();
  expect(within(bar).queryByRole('button', { name: 'Share score…' })).toBeNull();
  first.unmount();

  localStorage.clear();
  const highCvSnap = structuredClone(sharedSnap);
  highCvSnap.latest_benchmark = eligibleV4Result(11.4, 1798351000) as never;
  vi.spyOn(api, 'bootstrap').mockResolvedValue(highCvSnap);
  vi.spyOn(api, 'refreshSnapshot').mockResolvedValue(highCvSnap);

  render(App);
  const bar2 = await screen.findByRole('region', { name: 'Actions' });
  expect(await within(bar2).findByRole('button', { name: 'View benchmark' })).toBeTruthy();
  expect(within(bar2).queryByRole('button', { name: 'Share score…' })).toBeNull();
});
