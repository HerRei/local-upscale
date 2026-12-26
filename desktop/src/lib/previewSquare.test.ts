import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from './api';
import { demoSnapshot } from './demo';
import { setLocalePreference, translate } from './i18n';
import { plainError } from './plainError';
import { patchAnswer } from './previewPatch';
import {
  PreviewSquare,
  bundleUsesTaef1,
  draftSettingsFor,
  followAutopilotSuggestionPick,
  footPreviewTitleFor,
  isFootPreviewDisabled,
  isPatchActive,
  isSectionDisabled,
  isSectionOffer,
  isSectionSequence,
  isSquareDisabled,
  isSquareOffered,
  memoryLimitedPatchSizeFor,
  patchActiveAnswerFor,
  patchBBundleFor,
  patchBModelFor,
  patchBNameFor,
  patchCompareFor,
  patchDownloadSizeFor,
  patchDragReadyFor,
  patchEstimateSecondsFor,
  patchInputFor,
  patchMissingModelFor,
  patchMissingStageFor,
  patchMissingStepIdFor,
  patchMissingTargetFor,
  patchPendingDownloads,
  patchRowLabel,
  patchSlotStageFor,
  patchStageLimitFor,
  patchSyncPlanFor,
  previewMediaReasonFor,
  sectionDisabledReasonFor,
  squareDisabledReasonFor,
  suggestionModelNameFor,
  type PatchSlot,
  type PatchWanted,
  type SuggestionPick,
} from './previewSquare';
import type { PlanStage } from './plan';
import { buildStartInput } from './startInput';
import type {
  AppSnapshot,
  AutopilotPlan,
  CatalogModel,
  CatalogVideoModel,
  MediaItem,
  PatchReplace,
  PatchState,
} from './types';

vi.mock('./api', () => ({
  isTauri: () => true,
  requestPatchPreview: vi.fn(),
  cancelPatchPreview: vi.fn(),
}));

const requestPatchPreview = vi.mocked(api.requestPatchPreview);
const region = { x: 0, y: 0, width: 384, height: 384 };

function request(slot: PatchSlot, modelId: string, stageLimit?: number): PatchWanted {
  const input = buildStartInput(demoSnapshot().settings, {
    mediaIds: ['photo'],
    task: 'upscale',
    batchMode: false,
  });
  return { mediaId: 'photo', slot, region, input: { ...input, model_id: modelId }, stageLimit };
}

function setup(before?: PatchState) {
  const setPending = vi.fn<(value: Record<PatchSlot, boolean>) => void>();
  const setErrors = vi.fn<(value: Record<PatchSlot, string>) => void>();
  const square = new PreviewSquare({
    isOpen: () => true,
    patchState: () => before,
    setPending,
    setErrors,
    onWantedKeyChange: () => {},
    onAnsweredKeyChange: () => {},
    onSettleTimersChange: () => {},
  });
  return { square, setPending, setErrors };
}

function deferAnswer() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  const answer = new Promise<void>((resolveAnswer, rejectAnswer) => {
    resolve = resolveAnswer;
    reject = rejectAnswer;
  });
  requestPatchPreview.mockReturnValueOnce(answer);
  return { resolve, reject };
}

describe('PreviewSquare requests', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(1000);
    requestPatchPreview.mockReset().mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    setLocalePreference('en');
  });

  it('formats coded host errors and localizes host validation errors on preview patch requests', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { square, setErrors } = setup();
    requestPatchPreview.mockRejectedValueOnce({
      code: 'errors.host.engineNotReady',
      detail: 'the inference engine is not ready',
    });
    square.syncPatch('a', request('a', 'first'), '');
    await vi.advanceTimersByTimeAsync(0);
    const codedError = setErrors.mock.calls.at(-1)?.[0].a ?? '';
    expect(patchAnswer(undefined, codedError, 'photo', region)?.error).toBe(
      plainError({ code: 'errors.host.engineNotReady' }).message,
    );

    setLocalePreference('de');
    requestPatchPreview.mockRejectedValueOnce({
      code: 'errors.host.engineNotReady',
      detail: 'the inference engine is not ready',
    });
    square.syncPatch('a', { ...request('a', 'second'), region: { ...region, x: 16 } }, '');
    await vi.advanceTimersByTimeAsync(0);
    expect(setErrors.mock.calls.at(-1)?.[0].a).toBe(translate('errors.host.engineNotReady'));

    requestPatchPreview.mockRejectedValueOnce('photo.jpg is no longer available');
    square.syncPatch('a', { ...request('a', 'third'), region: { ...region, x: 32 } }, '');
    await vi.advanceTimersByTimeAsync(0);
    expect(setErrors.mock.calls.at(-1)?.[0].a).toBe(
      translate('errors.host.mediaNotAvailable', { name: 'photo.jpg' }),
    );

    requestPatchPreview.mockRejectedValueOnce('The preview patch is turned off in Settings.');
    square.syncPatch('a', { ...request('a', 'fourth'), region: { ...region, x: 48 } }, '');
    await vi.advanceTimersByTimeAsync(0);
    expect(setErrors.mock.calls.at(-1)?.[0].a).toBe(
      'Das Vorschaufeld ist in den Einstellungen ausgeschaltet.',
    );
  });

  it('drops superseded answers and keeps each slot pending independently', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { square, setPending, setErrors } = setup();
    const firstA = deferAnswer();
    const firstB = deferAnswer();
    const latestA = deferAnswer();
    square.syncPatch('a', request('a', 'first'), '');
    square.syncPatch('b', request('b', 'first'), '');
    square.syncPatch('a', { ...request('a', 'latest'), region: { ...region, x: 16 } }, '');
    expect(requestPatchPreview).toHaveBeenCalledTimes(3);
    expect(setPending).toHaveBeenLastCalledWith({ a: true, b: true });

    firstA.reject(new Error('Superseded request'));
    firstB.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(setErrors).not.toHaveBeenCalled();
    expect(setPending).toHaveBeenLastCalledWith({ a: true, b: false });

    latestA.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(setPending).toHaveBeenLastCalledWith({ a: false, b: false });
  });

  it('keeps the old picture pending for 300 ms after the host answers', async () => {
    const { square, setPending } = setup({
      state: 'ready',
      media_id: 'photo',
      region,
      estimate_seconds: 0,
      error: '',
      steps: [
        {
          kind: 'upscale',
          fix: 'upscale',
          model_id: 'old',
          state: 'done',
          url: 'old.png',
          width: 384,
          height: 384,
          seconds: 0,
          note: '',
        },
      ],
    });
    const answer = deferAnswer();
    square.syncPatch('a', request('a', 'new'), '');
    await vi.advanceTimersByTimeAsync(500);
    answer.resolve();
    await vi.advanceTimersByTimeAsync(299);
    expect(setPending).toHaveBeenCalledExactlyOnceWith({ a: true, b: false });
    await vi.advanceTimersByTimeAsync(1);
    expect(setPending).toHaveBeenLastCalledWith({ a: false, b: false });
  });

  it('throttles slider requests to 100 ms and sends the latest value at the interval', async () => {
    const { square } = setup();
    square.syncPatch('a', request('a', 'first', 1), '', false, true);
    await vi.advanceTimersByTimeAsync(25);
    square.syncPatch('a', request('a', 'second', 1), '', false, true);
    await vi.advanceTimersByTimeAsync(25);
    square.syncPatch('a', request('a', 'latest', 1), '', false, true);
    await vi.advanceTimersByTimeAsync(49);
    expect(requestPatchPreview).toHaveBeenCalledTimes(1);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({ input: expect.objectContaining({ model_id: 'first' }) }),
    );
    await vi.advanceTimersByTimeAsync(1);
    expect(requestPatchPreview).toHaveBeenCalledTimes(2);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({
        input: expect.objectContaining({ model_id: 'latest' }),
        stageLimit: 1,
        force: false,
      }),
    );
  });

  it.each([true, false])('immediately redoes a held request with force=%s', async (force) => {
    const { square, setPending } = setup();
    square.syncPatch('a', request('a', 'initial'), '');
    await vi.advanceTimersByTimeAsync(0);

    const oldAnswer = deferAnswer();
    const latest = request('a', 'new');
    square.syncPatch('a', latest, '', force);
    await vi.advanceTimersByTimeAsync(force ? 0 : 400);
    expect(requestPatchPreview).toHaveBeenCalledTimes(2);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(expect.objectContaining({ force }));

    square.holdPatch('a');
    square.holdPatch('a');
    oldAnswer.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(setPending).toHaveBeenLastCalledWith({ a: true, b: false });
    expect(requestPatchPreview).toHaveBeenCalledTimes(2);

    square.syncPatch('a', latest, '');
    expect(requestPatchPreview).toHaveBeenCalledTimes(3);
    expect(requestPatchPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({ input: latest.input, force }),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(setPending).toHaveBeenLastCalledWith({ a: false, b: false });
  });
});

function makePhoto(overrides: Partial<MediaItem> = {}): MediaItem {
  return {
    id: 'photo-1',
    path: '/tmp/photo.png',
    name: 'photo.png',
    kind: 'image',
    width: 1000,
    height: 1000,
    probe_status: 'ready',
    ...overrides,
  } as MediaItem;
}

function makeStage(overrides: Partial<PlanStage> = {}): PlanStage {
  return {
    kind: 'upscale',
    role: 'primary',
    label: 'Upscale',
    installed: true,
    canDownload: false,
    needsFile: false,
    sizeBytes: 0,
    ...overrides,
  };
}

function makePatchState(overrides: Partial<PatchState> = {}): PatchState {
  return {
    state: 'ready',
    media_id: 'photo-1',
    region,
    estimate_seconds: 0,
    error: '',
    steps: [],
    ...overrides,
  };
}

describe('PreviewSquare S42 plan and estimate derivations', () => {
  it('picks the first downloadable missing stage including step edit models', () => {
    const snap = demoSnapshot();
    const model = snap.catalog.models[0];
    const editModel = snap.edit.step_models?.[0] ?? snap.edit.models[0];
    const nonStepEdit = makeStage({
      kind: 'edit',
      role: 'primary',
      editModel,
      installed: false,
      canDownload: true,
    });
    const stepEdit = makeStage({
      kind: 'dereflect',
      role: 'step',
      editModel,
      installed: false,
      canDownload: true,
    });
    const primaryModel = makeStage({
      kind: 'upscale',
      role: 'primary',
      model,
      installed: false,
      canDownload: true,
    });

    expect(patchMissingStageFor([nonStepEdit])).toBeUndefined();
    expect(patchMissingStageFor([nonStepEdit, stepEdit, primaryModel])).toBe(stepEdit);
    expect(
      patchMissingStageFor([
        makeStage({ model, installed: true, canDownload: true }),
        makeStage({ model, installed: false, canDownload: false }),
        primaryModel,
      ]),
    ).toBe(primaryModel);
  });

  it('selects active answer, missing step id, missing model, target and download size', () => {
    const snap = demoSnapshot();
    const downloadableModel: CatalogModel = {
      ...snap.catalog.models[0],
      model_id: 'missing_model_1',
      installed: false,
      automated_download_allowed: true,
      size_bytes: 10_000_000,
    };
    const manualModel: CatalogModel = {
      ...snap.catalog.models[0],
      model_id: 'manual_model_1',
      installed: false,
      automated_download_allowed: false,
      size_bytes: 5_000_000,
    };
    const photoBundle: CatalogVideoModel = {
      ...(snap.catalog.photo_models?.[0] ?? snap.catalog.video_models[0]),
      model_id: 'photo_bundle_1',
      installed: false,
      automated_download_allowed: true,
      total_size_bytes: 2_000_000_000,
    };
    snap.catalog.models = [downloadableModel, manualModel];
    snap.catalog.photo_models = [photoBundle];

    const answerA = makePatchState({
      steps: [
        {
          kind: 'upscale',
          fix: '',
          model_id: 'missing_model_1',
          state: 'missing',
          url: '',
          width: 0,
          height: 0,
          seconds: 0,
          note: '',
        },
      ],
    });
    const answerB = makePatchState({
      steps: [
        {
          kind: 'upscale',
          fix: '',
          model_id: 'photo_bundle_1',
          state: 'missing',
          url: '',
          width: 0,
          height: 0,
          seconds: 0,
          note: '',
        },
      ],
    });
    const bPick: PatchReplace = { slot: 'b', fix: 'upscale', model_id: 'photo_bundle_1' };

    expect(
      patchActiveAnswerFor({
        patchBPick: null,
        suggestionPick: null,
        patchSide: 'b',
        patchAnswerA: answerA,
        patchAnswerB: answerB,
      }),
    ).toBe(answerA);
    expect(
      patchActiveAnswerFor({
        patchBPick: bPick,
        suggestionPick: null,
        patchSide: 'b',
        patchAnswerA: answerA,
        patchAnswerB: answerB,
      }),
    ).toBe(answerB);

    expect(patchMissingStepIdFor(answerA)).toBe('missing_model_1');
    expect(patchMissingStepIdFor(null)).toBe('');
    expect(patchMissingModelFor(snap, 'missing_model_1')).toBe(downloadableModel);
    expect(patchMissingModelFor(snap, '')).toBeUndefined();

    const fallbackStage = makeStage({
      model: downloadableModel,
      installed: false,
      canDownload: true,
      sizeBytes: 3_000_000,
    });
    expect(patchMissingTargetFor(downloadableModel, fallbackStage)).toBe(downloadableModel);
    expect(patchMissingTargetFor(manualModel, fallbackStage)).toBe(downloadableModel);
    expect(patchMissingTargetFor(undefined, undefined)).toBeUndefined();

    expect(patchDownloadSizeFor(downloadableModel, fallbackStage)).toBe('10 MB');
    expect(patchDownloadSizeFor(photoBundle, fallbackStage)).toBe('2.0 GB');
    expect(patchDownloadSizeFor(manualModel, fallbackStage)).toBe('3 MB');
    expect(patchDownloadSizeFor(undefined, undefined)).toBe('');
  });

  it('derives patchActive and patchEstimateSeconds for photos, frame video and temporal video', () => {
    const photo = makePhoto({ width: 1000, height: 1000 });
    const video = makePhoto({
      id: 'video-1',
      kind: 'video',
      width: 1920,
      height: 1080,
      frame_count: 100,
    });
    const planEntry = [{ name: '×2' }];

    expect(
      isPatchActive({
        patchAvailable: true,
        patchOn: true,
        patchJobBusy: false,
        speedProbeState: 'idle',
        patchMedia: photo,
        patchPlan: planEntry,
        suggestionPick: null,
        patchRegion: region,
        paintingRepair: false,
        planStatus: 'ready',
      }),
    ).toBe(true);
    expect(
      isPatchActive({
        patchAvailable: true,
        patchOn: true,
        patchJobBusy: false,
        speedProbeState: 'running',
        patchMedia: photo,
        patchPlan: planEntry,
        suggestionPick: null,
        patchRegion: region,
        paintingRepair: false,
        planStatus: 'ready',
      }),
    ).toBe(false);
    expect(
      isPatchActive({
        patchAvailable: true,
        patchOn: true,
        patchJobBusy: false,
        speedProbeState: undefined,
        patchMedia: photo,
        patchPlan: [],
        suggestionPick: {
          planId: 'p1',
          mediaId: 'photo-1',
          change: { fix: 'noise', model_id: '', strength: 0.5 },
        },
        patchRegion: region,
        paintingRepair: false,
        planStatus: 'ready',
      }),
    ).toBe(true);

    expect(
      patchEstimateSecondsFor({
        patchActive: false,
        patchMedia: photo,
        patchRegion: region,
        startSeconds: 10,
        usingTemporalVideo: false,
      }),
    ).toBe(0);
    expect(
      patchEstimateSecondsFor({
        patchActive: true,
        patchMedia: photo,
        patchRegion: region,
        startSeconds: null,
        usingTemporalVideo: false,
      }),
    ).toBe(0);

    // Photo: areaRatio = ((384+64)*(384+64)) / 1_000_000 = 0.200704 > 0.15
    const photoEst = patchEstimateSecondsFor({
      patchActive: true,
      patchMedia: photo,
      patchRegion: region,
      startSeconds: 10,
      usingTemporalVideo: false,
    });
    expect(photoEst).toBeCloseTo(10 * ((448 * 448) / 1_000_000), 6);

    // Frame-by-frame video: perFrame = 100 / 100 = 1, areaRatio ~ 0.0968 < 0.15 -> floored at 0.15
    const frameVideoEst = patchEstimateSecondsFor({
      patchActive: true,
      patchMedia: video,
      patchRegion: region,
      startSeconds: 100,
      usingTemporalVideo: false,
    });
    expect(frameVideoEst).toBeCloseTo(0.15, 6);

    // Temporal video: max(1, 200 * (5/100) * max(0.18, areaRatio)) = max(1, 10 * 0.18) = 1.8
    const temporalEst = patchEstimateSecondsFor({
      patchActive: true,
      patchMedia: video,
      patchRegion: region,
      startSeconds: 200,
      usingTemporalVideo: true,
    });
    expect(temporalEst).toBeCloseTo(1.8, 6);
  });

  it('derives draftSettings, patchStageLimit, patchDragReady and patchInput', () => {
    const snap = demoSnapshot();
    const settings = {
      ...snap.settings,
      task: 'upscale' as const,
      step_stages: [
        { step: 'lowlight', params: { strength: 0.4, keep: true } },
        { step: 'sharpen', params: { strength: 0.2 } },
      ],
    };
    const draft = { step: 'lowlight', params: { strength: 0.85 } };

    expect(draftSettingsFor(settings, null)).toBe(settings);
    const drafted = draftSettingsFor(settings, draft);
    expect(drafted.step_stages).toEqual([
      { step: 'lowlight', params: { strength: 0.85, keep: true } },
      { step: 'sharpen', params: { strength: 0.2 } },
    ]);

    const stages: PlanStage[] = [
      makeStage({ kind: 'deblock', role: 'fix' }),
      makeStage({ kind: 'lowlight', role: 'step' }),
      makeStage({ kind: 'upscale', role: 'primary' }),
    ];
    expect(patchStageLimitFor(stages, null)).toBeNull();
    expect(patchStageLimitFor(stages, draft)).toBe(2);
    expect(patchStageLimitFor(stages, { step: 'missing', params: {} })).toBeNull();

    const photo = makePhoto();
    const patches: AppSnapshot['runtime']['patches'] = {
      a: makePatchState(),
      b: makePatchState({ state: 'running' }),
    };
    const isStepDone = vi.fn((state: PatchState | undefined) => state?.state === 'ready');
    expect(
      patchDragReadyFor({
        patches,
        patchMedia: photo,
        patchRegion: region,
        patchStageLimit: 2,
        isStepDone,
      }),
    ).toEqual({ a: true, b: false });
    expect(
      patchDragReadyFor({
        patches,
        patchMedia: photo,
        patchRegion: region,
        patchStageLimit: null,
        isStepDone,
      }),
    ).toEqual({ a: false, b: false });

    expect(
      patchInputFor({
        patchActive: false,
        patchMedia: photo,
        draftSettings: drafted,
        task: 'upscale',
        audioHasSource: false,
      }),
    ).toBeNull();
    const input = patchInputFor({
      patchActive: true,
      patchMedia: photo,
      draftSettings: drafted,
      task: 'upscale',
      audioHasSource: false,
    });
    expect(input).not.toBeNull();
    expect(input?.media_ids).toEqual(['photo-1']);
    expect(input?.step_stages).toEqual(drafted.step_stages);
  });

  it('forwards capabilities to buildStartInput so fixed-speed devices drop Faster and Finest in live patches', () => {
    const snap = demoSnapshot();
    const photo = makePhoto();
    const base = snap.capabilities;
    const capabilities = {
      ...base,
      device_choice: {
        device_id: 'cpu',
        code: 'cpu_faster' as const,
      },
      devices: [
        ...base.devices,
        {
          ...base.devices[0],
          id: 'xpu:0',
          type: 'xpu',
          name: 'Intel Arc A770 (Intel XPU, discrete)',
          speed_modes: { faster: false, finest: false },
        },
        {
          ...base.devices[0],
          id: 'cuda:0',
          type: 'cuda',
          name: 'NVIDIA GeForce RTX 4070',
          speed_modes: { faster: false, finest: true },
        },
      ],
    };

    const autoFixed = patchInputFor({
      patchActive: true,
      patchMedia: photo,
      draftSettings: {
        ...snap.settings,
        automatic_device: true,
        device_id: 'mps',
        speed_mode: 'faster',
      },
      task: 'upscale',
      audioHasSource: false,
      capabilities,
    });
    expect(autoFixed?.device).toBe('cpu');
    expect('speed_mode' in (autoFixed ?? {})).toBe(false);

    const xpuFixed = patchInputFor({
      patchActive: true,
      patchMedia: photo,
      draftSettings: {
        ...snap.settings,
        automatic_device: false,
        device_id: 'xpu:0',
        speed_mode: 'finest',
      },
      task: 'upscale',
      audioHasSource: false,
      capabilities,
    });
    expect('speed_mode' in (xpuFixed ?? {})).toBe(false);

    const cudaFaster = patchInputFor({
      patchActive: true,
      patchMedia: photo,
      draftSettings: {
        ...snap.settings,
        automatic_device: false,
        device_id: 'cuda:0',
        speed_mode: 'faster',
      },
      task: 'upscale',
      audioHasSource: false,
      capabilities,
    });
    expect('speed_mode' in (cudaFaster ?? {})).toBe(false);

    const cudaFinest = patchInputFor({
      patchActive: true,
      patchMedia: photo,
      draftSettings: {
        ...snap.settings,
        automatic_device: false,
        device_id: 'cuda:0',
        speed_mode: 'finest',
      },
      task: 'upscale',
      audioHasSource: false,
      capabilities,
    });
    expect(cudaFinest?.speed_mode).toBe('finest');
  });

  it('builds slot a/b sync plans with pick renewal and suggestion install state', () => {
    const snap = demoSnapshot();
    const installedModel: CatalogModel = {
      ...snap.catalog.models[0],
      model_id: 'inst_m',
      installed: true,
    };
    const missingModel: CatalogModel = {
      ...snap.catalog.models[0],
      model_id: 'miss_m',
      installed: false,
    };
    snap.catalog.models = [installedModel, missingModel];
    const photo = makePhoto({ repair_rev: 2, remove_rev: 3 });
    const input = buildStartInput(snap.settings, {
      mediaIds: [photo.id],
      task: 'upscale',
      batchMode: false,
    });
    const suggestion: SuggestionPick = {
      planId: 'plan-42',
      mediaId: photo.id,
      change: {
        fix: 'noise',
        model_id: 'inst_m',
        strength: 0.5,
        fixes: [{ fix: 'noise', model_id: 'inst_m', strength: 0.5 }],
      },
    };

    const sync = patchSyncPlanFor({
      installed: '10',
      seenPick: '',
      patchBPick: null,
      suggestionPick: suggestion,
      catalog: snap.catalog,
      patchInput: input,
      patchMedia: photo,
      patchRegion: region,
      patchFrame: -1,
      patchPlan: [{ name: '×2' }],
      patchStageLimit: null,
      patchDragReady: { a: false, b: true },
    });

    expect(sync.pickKey).toBe('alt:plan-42');
    expect(sync.a.request).toEqual({
      mediaId: photo.id,
      slot: 'a',
      region,
      frameIndex: -1,
      input,
      repairRev: 2,
      removeRev: 3,
      stageLimit: null,
    });
    expect(sync.a.installed).toBe('10');
    expect(sync.a.renewed).toBe(false);
    expect(sync.a.dragReady).toBe(false);
    expect(sync.b.request).toEqual({
      mediaId: photo.id,
      slot: 'b',
      region,
      frameIndex: -1,
      input,
      alternative: 'plan-42',
      repairRev: 2,
      removeRev: 3,
      stageLimit: null,
    });
    expect(sync.b.installed).toBe('10|1');
    expect(sync.b.renewed).toBe(true);
    expect(sync.b.dragReady).toBe(true);

    // Same seenPick -> renewed is false; missing suggestion model -> bInstalled is '0'.
    const second = patchSyncPlanFor({
      installed: '10',
      seenPick: 'alt:plan-42',
      patchBPick: null,
      suggestionPick: {
        ...suggestion,
        change: { fix: 'noise', model_id: 'miss_m', strength: 0.5 },
      },
      catalog: snap.catalog,
      patchInput: input,
      patchMedia: photo,
      patchRegion: region,
      patchFrame: -1,
      patchPlan: [],
      patchStageLimit: 1,
      patchDragReady: { a: false, b: false },
    });
    expect(second.a.request).toBeNull();
    expect(second.b.installed).toBe('10|0');
    expect(second.b.renewed).toBe(false);
  });

  it('resolves slot stages, B candidates, autopilot follow-up, compare models/plans and row labels', () => {
    const snap = demoSnapshot();
    const currentModel: CatalogModel = {
      ...snap.catalog.models[0],
      model_id: 'curr_m',
      name: 'Current 4x Photo — role',
      display_name: undefined,
    };
    const candidateModel: CatalogModel = {
      ...snap.catalog.models[0],
      model_id: 'cand_m',
      name: 'Candidate 4x Photo — role',
      display_name: undefined,
    };
    const photoBundle: CatalogVideoModel = {
      ...(snap.catalog.photo_models?.[0] ?? snap.catalog.video_models[0]),
      model_id: 'bundle_m',
      name: 'Kandinsky Photo — photo bundle',
    };
    snap.catalog.models = [currentModel, candidateModel];
    snap.catalog.photo_models = [photoBundle];

    const stages: PlanStage[] = [
      makeStage({ kind: 'restore', role: 'fix', fix: 'noise', model: currentModel }),
      makeStage({ kind: 'upscale', role: 'primary', photoModel: photoBundle }),
    ];
    expect(patchSlotStageFor(stages, 'noise')).toBe(stages[0]);
    expect(patchSlotStageFor(stages, 'upscale')).toBe(stages[1]);
    expect(patchSlotStageFor(stages, 'blur')).toBeUndefined();

    const modelPick: PatchReplace = { slot: 'b', fix: 'noise', model_id: 'cand_m' };
    const bundlePick: PatchReplace = { slot: 'b', fix: 'upscale', model_id: 'bundle_m' };
    expect(patchBModelFor(snap.catalog, modelPick)).toBe(candidateModel);
    expect(patchBBundleFor(snap.catalog, modelPick)).toBeUndefined();
    expect(patchBBundleFor(snap.catalog, bundlePick)).toBe(photoBundle);
    expect(patchBNameFor(candidateModel, undefined)).toBe('Candidate ×4 Photo');
    expect(patchBNameFor(undefined, photoBundle)).toBe('Kandinsky Photo');
    expect(patchBNameFor(undefined, undefined)).toBe('');

    const modelCompare = patchCompareFor({
      patchBPick: modelPick,
      patchBModel: candidateModel,
      patchBBundle: undefined,
      patchBName: 'Candidate ×4 Photo',
      getSlotStage: (fix) => patchSlotStageFor(stages, fix),
      suggestionPick: null,
      patchPlan: [{ name: 'Noise' }],
      patchAnswerB: null,
      suggestionModelName: '',
      snapshot: snap,
    });
    expect(modelCompare).toEqual({
      kind: 'model',
      label: 'Noise model',
      aName: 'Current ×4 Photo',
      bName: 'Candidate ×4 Photo',
      fix: 'noise',
      modelId: 'cand_m',
    });

    const bundleCompare = patchCompareFor({
      patchBPick: bundlePick,
      patchBModel: undefined,
      patchBBundle: photoBundle,
      patchBName: 'Kandinsky Photo',
      getSlotStage: (fix) => patchSlotStageFor(stages, fix),
      suggestionPick: null,
      patchPlan: [{ name: '×2' }],
      patchAnswerB: null,
      suggestionModelName: '',
      snapshot: snap,
    });
    expect(bundleCompare).toEqual({
      kind: 'model',
      label: 'Upscaler',
      aName: 'Kandinsky Photo',
      bName: 'Kandinsky Photo',
      fix: 'upscale',
      modelId: 'bundle_m',
    });

    const suggestion: SuggestionPick = {
      planId: 'old-plan',
      mediaId: 'photo-1',
      change: { fix: 'noise', model_id: 'cand_m', strength: 0.5 },
    };
    const autopilot: AutopilotPlan = {
      media_id: 'photo-1',
      plan_id: 'new-plan',
      state: 'suggest',
      change: { fix: '', model_id: '', strength: 0, upscaler_model_id: 'unknown_id' },
      alternatives: [],
      findings: [],
      reasons: [],
      regions: [],
      rejected: [],
      explain: [],
    } as unknown as AutopilotPlan;

    const updated = followAutopilotSuggestionPick(suggestion, autopilot);
    expect(updated).toEqual({
      planId: 'new-plan',
      mediaId: 'photo-1',
      change: { fix: '', model_id: '', strength: 0, upscaler_model_id: 'unknown_id' },
    });
    // Keeps original object reference when plan_id already matches or is in alternatives.
    expect(followAutopilotSuggestionPick(updated, autopilot)).toBe(updated);
    expect(
      followAutopilotSuggestionPick(suggestion, {
        ...autopilot,
        alternatives: [{ plan_id: 'old-plan', label: 'Alt', change: {} } as never],
      }),
    ).toBe(suggestion);

    expect(suggestionModelNameFor(snap, suggestion)).toBe('Candidate ×4 Photo');
    expect(suggestionModelNameFor(snap, updated)).toBe('unknown_id');
    expect(suggestionModelNameFor(snap, null)).toBe('');

    const planCompare = patchCompareFor({
      patchBPick: null,
      patchBModel: undefined,
      patchBBundle: undefined,
      patchBName: '',
      getSlotStage: () => undefined,
      suggestionPick: suggestion,
      patchPlan: [{ name: '×2', key: 'upscale', modelId: 'curr_m' }],
      patchAnswerB: null,
      suggestionModelName: 'Candidate ×4 Photo',
      snapshot: snap,
    });
    expect(planCompare).toMatchObject({
      kind: 'plan',
      label: 'Plan',
      groupLabel: 'Compare plans',
      aName: 'As set',
      bName: 'Suggested',
    });

    expect(patchRowLabel('lowlight')).toBe('Low light');
    expect(patchRowLabel('upscale')).toBe('Upscaler');
    expect(patchRowLabel('noise')).toBe('Noise');
    expect(patchRowLabel('unknown_row')).toBe('');
  });
});

describe('PreviewSquare S43 foot preview and preview-menu derivations', () => {
  it('derives previewMediaReason, squareOffered, sectionOffer and sectionSequence', () => {
    const readyPhoto = makePhoto({ probe_status: 'ready' });
    const pendingVideo = makePhoto({
      id: 'vid-1',
      name: 'clip.mp4',
      kind: 'video',
      probe_status: 'pending',
    });
    const failedPhoto = makePhoto({
      id: 'bad-1',
      name: 'broken.png',
      probe_status: 'failed',
      error: 'Unsupported format',
    });
    const seqVideo = makePhoto({
      id: 'seq-1',
      kind: 'video',
      image_sequence: { fps: 24, pattern: 'frame_%04d.png' } as never,
    });

    expect(previewMediaReasonFor(undefined)).toBe('');
    expect(previewMediaReasonFor(readyPhoto)).toBe('');
    expect(previewMediaReasonFor(pendingVideo)).toBe(
      'Preparing preview… Wait for “clip.mp4” before starting.',
    );
    expect(previewMediaReasonFor(failedPhoto)).toBe(
      '“broken.png” cannot be processed: Unsupported format',
    );
    expect(previewMediaReasonFor(pendingVideo, (media) => `custom:${media.name}`)).toBe(
      'custom:clip.mp4',
    );

    expect(
      isSquareOffered({
        task: 'upscale',
        singleFrame: false,
        patchAvailable: true,
        patchMedia: readyPhoto,
        patchSequence: false,
      }),
    ).toBe(true);
    expect(
      isSquareOffered({
        task: 'edit',
        singleFrame: false,
        patchAvailable: true,
        patchMedia: readyPhoto,
        patchSequence: false,
      }),
    ).toBe(false);
    expect(
      isSquareOffered({
        task: 'upscale',
        singleFrame: true,
        patchAvailable: true,
        patchMedia: readyPhoto,
        patchSequence: false,
      }),
    ).toBe(false);
    expect(
      isSquareOffered({
        task: 'video',
        singleFrame: false,
        patchAvailable: true,
        patchMedia: undefined,
        patchSequence: true,
      }),
    ).toBe(true);

    expect(
      isSectionOffer({
        sectionOffered: true,
        task: 'upscale',
        selectedMedia: makePhoto({ kind: 'video' }),
      }),
    ).toBe(true);
    expect(
      isSectionOffer({
        sectionOffered: false,
        task: 'video',
        selectedMedia: pendingVideo,
      }),
    ).toBe(true);
    expect(
      isSectionOffer({
        sectionOffered: true,
        task: 'edit',
        selectedMedia: makePhoto({ kind: 'video' }),
      }),
    ).toBe(false);
    expect(
      isSectionOffer({
        sectionOffered: true,
        task: 'upscale',
        selectedMedia: readyPhoto,
      }),
    ).toBe(false);

    expect(isSectionSequence(seqVideo)).toBe(true);
    expect(isSectionSequence(pendingVideo)).toBe(false);
    expect(isSectionSequence(readyPhoto)).toBe(false);
  });

  it('derives squareDisabled and squareDisabledReason in precedence order', () => {
    const plan = [{ name: '4×' }];
    const suggestion: SuggestionPick = {
      planId: 'p1',
      mediaId: 'photo-1',
      change: { fix: 'noise', model_id: 'm', strength: 0.5 },
    };

    const enabled = {
      patchJobBusy: false,
      previewMediaReason: '',
      patchSequence: false,
      patchPlan: plan,
      suggestionPick: null,
    };
    expect(isSquareDisabled(enabled)).toBe(false);
    expect(squareDisabledReasonFor(enabled)).toBe('');

    expect(isSquareDisabled({ ...enabled, patchPlan: [], suggestionPick: suggestion })).toBe(false);
    expect(squareDisabledReasonFor({ ...enabled, patchPlan: [], suggestionPick: suggestion })).toBe(
      '',
    );

    expect(isSquareDisabled({ ...enabled, patchPlan: [] })).toBe(true);
    expect(squareDisabledReasonFor({ ...enabled, patchPlan: [] })).toBe(
      'Tick a tool or choose a larger size first.',
    );

    expect(isSquareDisabled({ ...enabled, patchSequence: true, patchPlan: [] })).toBe(true);
    expect(squareDisabledReasonFor({ ...enabled, patchSequence: true, patchPlan: [] })).toBe(
      'Available when the playback copy is ready.',
    );

    expect(
      squareDisabledReasonFor({
        ...enabled,
        previewMediaReason: 'Preparing preview…',
        patchSequence: true,
      }),
    ).toBe('Preparing preview…');

    expect(
      squareDisabledReasonFor({
        ...enabled,
        patchJobBusy: true,
        previewMediaReason: 'Preparing preview…',
      }),
    ).toBe('Available when the job finishes.');
  });

  it('derives sectionDisabled and sectionDisabledReason in precedence order', () => {
    const enabled = {
      otherJobBusy: false,
      previewMediaReason: '',
      sectionSequence: false,
      previewVideoWaiting: false,
      previewVideoReady: true,
      hasNothingToRun: false,
    };
    expect(isSectionDisabled(enabled)).toBe(false);
    expect(sectionDisabledReasonFor(enabled)).toBe('');

    expect(isSectionDisabled({ ...enabled, hasNothingToRun: true })).toBe(true);
    expect(sectionDisabledReasonFor({ ...enabled, hasNothingToRun: true })).toBe(
      'Tick a fix or choose a larger size first.',
    );

    expect(
      sectionDisabledReasonFor({ ...enabled, previewVideoReady: false, hasNothingToRun: true }),
    ).toBe('Available once video playback loads.');

    expect(
      sectionDisabledReasonFor({ ...enabled, sectionSequence: true, previewVideoReady: false }),
    ).toBe('Available when the playback copy is ready.');

    // Playback that failed is not loading: the reason says so (GUI campaign B12).
    expect(
      sectionDisabledReasonFor({ ...enabled, previewVideoReady: false, previewVideoFailed: true }),
    ).toBe(
      'Playback failed, and a section preview needs the video to play. Use Try again in the viewer.',
    );

    expect(
      sectionDisabledReasonFor({
        ...enabled,
        previewMediaReason: 'Preparing preview…',
        sectionSequence: true,
      }),
    ).toBe('Preparing preview…');

    expect(
      sectionDisabledReasonFor({
        ...enabled,
        previewVideoWaiting: true,
        previewMediaReason: 'Preparing preview…',
      }),
    ).toBe('Available when the job finishes.');

    expect(sectionDisabledReasonFor({ ...enabled, otherJobBusy: true })).toBe(
      'Available when the job finishes.',
    );
  });

  it('derives footPreviewDisabled and footPreviewTitle across all preview modes', () => {
    const baseDisabled = {
      anyPreviewOn: false,
      bothPreviewsOffered: false,
      patchJobBusy: false,
      otherJobBusy: false,
      previewMediaReason: '',
      squareOffered: false,
      squareDisabled: false,
      sectionDisabled: false,
    };
    expect(
      isFootPreviewDisabled({ ...baseDisabled, anyPreviewOn: true, sectionDisabled: true }),
    ).toBe(false);
    expect(
      isFootPreviewDisabled({
        ...baseDisabled,
        bothPreviewsOffered: true,
        patchJobBusy: true,
        otherJobBusy: false,
      }),
    ).toBe(false);
    expect(
      isFootPreviewDisabled({
        ...baseDisabled,
        bothPreviewsOffered: true,
        patchJobBusy: true,
        otherJobBusy: true,
      }),
    ).toBe(true);
    expect(
      isFootPreviewDisabled({
        ...baseDisabled,
        bothPreviewsOffered: true,
        previewMediaReason: 'Preparing…',
      }),
    ).toBe(true);
    expect(
      isFootPreviewDisabled({
        ...baseDisabled,
        squareOffered: true,
        squareDisabled: true,
        sectionDisabled: false,
      }),
    ).toBe(true);
    expect(
      isFootPreviewDisabled({
        ...baseDisabled,
        squareOffered: false,
        squareDisabled: false,
        sectionDisabled: true,
      }),
    ).toBe(true);

    const baseTitle = {
      anyPreviewOn: false,
      patchOn: false,
      sectionOn: false,
      sectionState: { kind: 'ready' as const, seconds: null },
      bothPreviewsOffered: false,
      patchJobBusy: false,
      otherJobBusy: false,
      previewMediaReason: '',
      squareOffered: false,
      squareDisabled: false,
      patchSequence: false,
      selectedMediaKind: 'image' as const,
      sectionOffer: false,
      sectionDisabled: false,
      sectionDisabledReason: '',
    };

    expect(footPreviewTitleFor({ ...baseTitle, anyPreviewOn: true, patchOn: true })).toBe(
      'Close the one-square preview (P or Esc)',
    );
    expect(footPreviewTitleFor({ ...baseTitle, anyPreviewOn: true, sectionOn: true })).toBe('');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        anyPreviewOn: true,
        sectionOn: true,
        sectionState: { kind: 'done', stale: false, seconds: 10 },
      }),
    ).toBe('Close (Esc)');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        anyPreviewOn: true,
        sectionOn: true,
        sectionState: { kind: 'empty', reason: 'Nothing to run. Pick what to fix.' },
      }),
    ).toBe('Nothing to run. Pick what to fix.');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        bothPreviewsOffered: true,
        patchJobBusy: true,
        otherJobBusy: true,
      }),
    ).toBe('Available when the job finishes.');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        bothPreviewsOffered: true,
        previewMediaReason: 'Preparing…',
      }),
    ).toBe('Preparing…');
    expect(footPreviewTitleFor({ ...baseTitle, bothPreviewsOffered: true })).toBe(
      'Preview a square or a few seconds (P, ⇧P)',
    );
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        squareOffered: true,
        squareDisabled: true,
        patchJobBusy: true,
      }),
    ).toBe('Available when the job finishes.');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        squareOffered: true,
        squareDisabled: true,
        previewMediaReason: 'Preparing…',
      }),
    ).toBe('Preparing…');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        squareOffered: true,
        squareDisabled: true,
        patchSequence: true,
      }),
    ).toBe('Available when the playback copy is ready.');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        squareOffered: true,
        squareDisabled: true,
      }),
    ).toBe('Choose a larger size or tick a tool first.');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        squareOffered: true,
        selectedMediaKind: 'video',
      }),
    ).toBe('Drag or place one square on this video frame to preview the final output (P)');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        squareOffered: true,
        selectedMediaKind: 'image',
      }),
    ).toBe('Drag or place one square on this photo to preview the final output (P)');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        sectionOffer: true,
        sectionDisabled: true,
        sectionDisabledReason: 'Available once video playback loads.',
      }),
    ).toBe('Available once video playback loads.');
    expect(
      footPreviewTitleFor({
        ...baseTitle,
        sectionOffer: true,
        sectionDisabled: false,
      }),
    ).toBe('Runs the plan on a few seconds of this video (P)');
    expect(footPreviewTitleFor(baseTitle)).toBe('');
  });

  it('derives download-then-preview and offline titles and disabled states', () => {
    const baseTitle = {
      anyPreviewOn: false,
      patchOn: false,
      sectionOn: false,
      sectionState: { kind: 'ready' as const, seconds: null },
      bothPreviewsOffered: false,
      patchJobBusy: false,
      otherJobBusy: false,
      previewMediaReason: '',
      squareOffered: true,
      squareDisabled: false,
      patchSequence: false,
      selectedMediaKind: 'image' as const,
      sectionOffer: false,
      sectionDisabled: false,
      sectionDisabledReason: '',
    };

    expect(
      footPreviewTitleFor({
        ...baseTitle,
        patchNeedsDownload: true,
        patchDownloadSize: '120 MB',
      }),
    ).toBe('Downloads the missing models (120 MB), then previews one square (P)');

    expect(
      footPreviewTitleFor({
        ...baseTitle,
        anyPreviewOn: true,
        patchOn: true,
        patchNeedsDownload: true,
        patchDownloadSize: '120 MB',
      }),
    ).toBe('Close the one-square preview (P or Esc)');

    expect(
      footPreviewTitleFor({
        ...baseTitle,
        patchNeedsDownload: true,
        patchDownloadSize: '120 MB',
        offline: true,
      }),
    ).toBe('Connect to the internet to download the required models.');

    expect(
      isFootPreviewDisabled({
        anyPreviewOn: false,
        bothPreviewsOffered: false,
        patchJobBusy: false,
        otherJobBusy: false,
        previewMediaReason: '',
        squareOffered: true,
        squareDisabled: false,
        sectionDisabled: false,
        patchNeedsDownload: true,
        offline: true,
      }),
    ).toBe(true);

    expect(
      isFootPreviewDisabled({
        anyPreviewOn: false,
        bothPreviewsOffered: false,
        patchJobBusy: false,
        otherJobBusy: false,
        previewMediaReason: '',
        squareOffered: true,
        squareDisabled: false,
        sectionDisabled: false,
        patchNeedsDownload: false,
        offline: true,
      }),
    ).toBe(false);
  });

  it('computes combined remaining download size with dedupe, resumable bytes, and both comparison sides', async () => {
    const mod = (await import('./previewSquare')) as Record<string, unknown>;
    expect(typeof mod.patchPendingDownloads).toBe('function');
    const patchPendingDownloads = mod.patchPendingDownloads as (input: Record<string, unknown>) => {
      targets: { model_id: string }[];
      bytes: number;
      unknownSize: boolean;
      sizeLabel: string;
      hasManualOrTermsMissing: boolean;
    };

    const baseCatalogModel = demoSnapshot().catalog.models[0];
    const makeModel = (
      id: string,
      sizeBytes: number,
      extra: Partial<CatalogModel> = {},
    ): CatalogModel => ({
      ...baseCatalogModel,
      model_id: id,
      name: id,
      filename: `${id}.safetensors`,
      sha256: `sha-${id}`,
      size_bytes: sizeBytes,
      installed: false,
      automated_download_allowed: true,
      terms_acceptance_required: false,
      ...extra,
    });
    const makePhotoBundle = (
      id: string,
      totalBytes: number,
      extra: Partial<CatalogVideoModel> = {},
    ): CatalogVideoModel => ({
      model_id: id,
      name: id,
      description: '',
      family: 'kandinsky',
      engine_kind: 'kandinsky',
      files: [],
      license_name: 'MIT',
      license_url: '',
      author: 'Test',
      source_url: '',
      min_unified_memory_gb: 16,
      min_vram_gb: 8,
      temporal_window: 1,
      temporal_overlap: 0,
      commercial_use_allowed: true,
      automated_download_allowed: true,
      terms_acceptance_required: false,
      engine_id: 'localsr.kandinsky',
      support_tier: 'supported',
      total_size_bytes: totalBytes,
      installed: false,
      ...extra,
    });

    const sharedVae = {
      role: 'vae',
      filename: 'shared_vae.safetensors',
      size_bytes: 50_000_000,
      sha256: 'sha-vae',
      download_url: 'https://example.test/vae',
    };
    const modelA = {
      ...makeModel('denoise_a', 100_000_000, { installed: false }),
      filename: 'denoise_a.safetensors',
      sha256: 'sha-a',
    };
    const detector = {
      ...makeModel('detector_x', 20_000_000, { installed: false }),
      filename: 'detector_x.onnx',
      sha256: 'sha-det',
    };
    const bundleA = {
      ...makePhotoBundle('bundle_a', 150_000_000, { installed: false }),
      files: [
        {
          role: 'transformer',
          filename: 'bundle_a.safetensors',
          size_bytes: 100_000_000,
          sha256: 'sha-ba',
          download_url: 'https://example.test/ba',
        },
        sharedVae,
      ],
    };
    const bundleB = {
      ...makePhotoBundle('bundle_b', 170_000_000, { installed: false }),
      files: [
        {
          role: 'transformer',
          filename: 'bundle_b.safetensors',
          size_bytes: 120_000_000,
          sha256: 'sha-bb',
          download_url: 'https://example.test/bb',
        },
        sharedVae,
      ],
    };
    const videoOnlyModel = makeModel('interp_model', 500_000_000, { installed: false });
    const snap = {
      catalog: {
        models: [modelA, detector, videoOnlyModel],
        video_models: [],
        interpolation_models: [],
        audio_models: [],
        photo_models: [bundleA, bundleB],
      },
      edit: { models: [], addons: [], step_models: [], runtime_path: '' },
    };

    const plan = [
      {
        kind: 'restore',
        role: 'fix',
        fix: 'noise',
        label: 'Noise',
        model: modelA,
        downloads: [detector],
        installed: false,
        canDownload: true,
        needsFile: false,
        sizeBytes: 120_000_000,
      },
      {
        kind: 'upscale',
        role: 'primary',
        label: 'Upscale ×4',
        photoModel: bundleA,
        downloads: [detector],
        installed: false,
        canDownload: true,
        needsFile: false,
        sizeBytes: 170_000_000,
      },
      {
        kind: 'interpolate',
        role: 'video',
        label: 'Frame rate',
        model: videoOnlyModel,
        installed: false,
        canDownload: true,
        needsFile: false,
        sizeBytes: 500_000_000,
      },
    ];

    // Combined: modelA (100M - 30M kept = 70M) + detector (20M, deduped across stages)
    // + bundleA (150M) + bundleB (170M - 50M shared VAE = 120M) = 360M; video-only ignored.
    const result = patchPendingDownloads({
      plan,
      snapshot: snap,
      patchBPick: { slot: 'b', fix: 'upscale', model_id: 'bundle_b' },
      kept: { denoise_a: 30_000_000 },
    });
    expect(result.targets.map((t) => t.model_id)).toEqual([
      'denoise_a',
      'detector_x',
      'bundle_a',
      'bundle_b',
    ]);
    expect(result.bytes).toBe(360_000_000);
    expect(result.sizeLabel).toBe('360 MB');
    expect(result.unknownSize).toBe(false);

    // Unknown size (0 bytes) falls back cleanly.
    const unknownModel = makeModel('unknown_m', 0, { installed: false });
    const unknownResult = patchPendingDownloads({
      plan: [
        {
          kind: 'upscale',
          role: 'primary',
          label: 'Upscale ×4',
          model: unknownModel,
          installed: false,
          canDownload: true,
          needsFile: false,
          sizeBytes: 0,
        },
      ],
      snapshot: { ...snap, catalog: { ...snap.catalog, models: [unknownModel] } },
    });
    expect(unknownResult.targets.map((t) => t.model_id)).toEqual(['unknown_m']);
    expect(unknownResult.unknownSize).toBe(true);
    expect(unknownResult.sizeLabel).toBe('');
  });

  it('cancels an in-flight host preview when syncPatch(slot, null) follows holdPatch(slot)', () => {
    const cancelPatchPreview = vi.mocked(api.cancelPatchPreview);
    cancelPatchPreview.mockClear();
    requestPatchPreview.mockReset();
    requestPatchPreview.mockReturnValue(new Promise<void>(() => {}));

    const { square } = setup();
    square.syncPatch('a', request('a', 'localsr_quick_x4_v1'), '1');
    expect(requestPatchPreview).toHaveBeenCalledTimes(1);

    square.holdPatch('a');
    square.syncPatch('a', null, '');
    expect(cancelPatchPreview).toHaveBeenCalledWith('a');
  });

  it('keeps frameIndex in patchPlaces during slider drag so release does not force an immediate recompute', () => {
    vi.useFakeTimers();
    try {
      requestPatchPreview.mockReset();
      requestPatchPreview.mockResolvedValue(undefined);

      const { square } = setup();
      const baseReq = { ...request('a', 'localsr_quick_x4_v1'), frameIndex: 12 };
      square.syncPatch('a', baseReq, '1');
      expect(requestPatchPreview).toHaveBeenCalledTimes(1);
      requestPatchPreview.mockClear();

      // Dragging a step slider sends stageLimit != null without changing place.
      square.syncPatch('a', { ...baseReq, stageLimit: 0 }, '1', false, true);
      expect(requestPatchPreview).toHaveBeenCalledTimes(1);
      expect(requestPatchPreview).toHaveBeenLastCalledWith(
        expect.objectContaining({ stageLimit: 0, force: false }),
      );
      requestPatchPreview.mockClear();

      // Releasing the slider (stageLimit cleared) on the same frame and region must debounce
      // with force: false instead of mistaking the place as moved and firing force: true immediately.
      square.syncPatch(
        'a',
        {
          ...baseReq,
          stageLimit: undefined,
          input: { ...baseReq.input, tile_size: 192 },
        },
        '1',
      );
      expect(requestPatchPreview).not.toHaveBeenCalled();

      vi.advanceTimersByTime(400);
      expect(requestPatchPreview).toHaveBeenCalledTimes(1);
      expect(requestPatchPreview).toHaveBeenLastCalledWith(
        expect.objectContaining({ force: false }),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('tracks TAEF1 fast preview decoder in patchPendingDownloads and steps down generative preview size under tight live memory', () => {
    const snap = demoSnapshot();
    const taef1Entry: CatalogModel = {
      ...snap.catalog.models[0],
      model_id: 'taef1',
      name: 'TAEF1 Preview Decoder',
      filename: 'taef1.safetensors',
      size_bytes: 9_848_636,
      sha256: 'sha-taef1',
      download_url: 'https://example.test/taef1',
      commercial_use_allowed: true,
      automated_download_allowed: true,
      terms_acceptance_required: false,
      installed: false,
    };
    const baseBundle: CatalogVideoModel = {
      model_id: 'kandinsky_imagesr_2_q8',
      name: 'Kandinsky ImageSR 2.0 — Q8',
      description: '',
      family: 'kandinsky_imagesr_2',
      engine_kind: 'kandinsky_sr',
      files: [],
      scales: [2, 4],
      parameters: ['creativity', 'fast_preview_decoder'],
      license_name: 'MIT',
      license_url: '',
      author: 'ai-forever',
      source_url: '',
      min_unified_memory_gb: 16,
      min_vram_gb: 8,
      temporal_window: 1,
      temporal_overlap: 0,
      commercial_use_allowed: true,
      automated_download_allowed: true,
      terms_acceptance_required: false,
      engine_id: 'localsr.kandinsky',
      support_tier: 'supported',
      total_size_bytes: 5_100_000_000,
      installed: true,
    };
    const installedQ8: CatalogVideoModel = baseBundle;
    const installedInt8: CatalogVideoModel = {
      ...baseBundle,
      model_id: 'kandinsky_imagesr_2_int8',
      parameters: ['creativity'],
    };
    const flash: CatalogVideoModel = {
      ...baseBundle,
      model_id: 'kandinsky_imagesr_2_flash_q8',
      family: 'kandinsky_imagesr_2_flash',
    };
    const snapWithTaef1 = {
      ...snap,
      catalog: {
        ...snap.catalog,
        photo_models: [installedQ8, installedInt8, flash],
        step_downloads: [taef1Entry],
      },
    };
    expect(
      bundleUsesTaef1('kandinsky_imagesr_2_q8', snapWithTaef1, { fast_preview_decoder: true }),
    ).toBe(true);
    expect(
      bundleUsesTaef1('kandinsky_imagesr_2_q8', snapWithTaef1, { fast_preview_decoder: false }),
    ).toBe(false);
    expect(
      bundleUsesTaef1('kandinsky_imagesr_2_int8', snapWithTaef1, { fast_preview_decoder: true }),
    ).toBe(false);

    const q8Plan: PlanStage[] = [
      {
        kind: 'upscale',
        role: 'primary',
        label: 'Upscale ×4',
        photoModel: installedQ8,
        installed: true,
        canDownload: true,
        needsFile: false,
        sizeBytes: 0,
      },
    ];
    const onlyTaef1 = patchPendingDownloads({
      plan: q8Plan,
      snapshot: snapWithTaef1,
      primaryParams: { fast_preview_decoder: true },
    });
    expect(onlyTaef1.targets.map((t) => t.model_id)).toEqual(['taef1']);
    expect(onlyTaef1.onlyTaef1).toBe(true);
    expect(onlyTaef1.fileCount).toBe(1);
    expect(onlyTaef1.sizeLabel).toBe('10 MB');

    // Flash 4× on tight MPS memory steps down from 768 px to a smaller safe preset.
    const GIB = 1024 ** 3;
    const tightCaps = {
      ...snap.capabilities,
      system_ram_total: 16 * GIB,
      system_ram_available: 7.4 * GIB,
      devices: [
        {
          id: 'mps',
          type: 'mps',
          name: 'Apple M1 Pro',
          total_memory: 16 * GIB,
          free_memory: 7.4 * GIB,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [256],
          neural_engine: true,
        },
      ],
    };
    const stepped = memoryLimitedPatchSizeFor({
      preferredSize: 768,
      imageWidth: 3000,
      imageHeight: 2000,
      outputScale: 4,
      deviceId: 'mps',
      capabilities: tightCaps,
      liveAvailableRam: 7.4 * GIB,
      models: [flash],
    });
    expect(stepped).toBeLessThan(768);
    expect([192, 256, 384, 512]).toContain(stepped);

    // Plenty of memory keeps 768 px untouched.
    const roomyCaps = {
      ...tightCaps,
      system_ram_available: 24 * GIB,
      devices: [{ ...tightCaps.devices[0], total_memory: 32 * GIB, free_memory: 24 * GIB }],
    };
    expect(
      memoryLimitedPatchSizeFor({
        preferredSize: 768,
        imageWidth: 3000,
        imageHeight: 2000,
        outputScale: 4,
        deviceId: 'mps',
        capabilities: roomyCaps,
        liveAvailableRam: 24 * GIB,
        models: [flash],
      }),
    ).toBe(768);
  });

  it('forces an immediate preview run without 400 ms debounce when a missing dependency finishes installing', () => {
    vi.useFakeTimers();
    const isTauriSpy = vi.spyOn(api, 'isTauri').mockReturnValue(true);
    const reqSpy = vi.spyOn(api, 'requestPatchPreview').mockResolvedValue(undefined);
    try {
      const square = new PreviewSquare({
        isOpen: () => true,
        patchState: () => undefined,
        setPending: () => {},
        setErrors: () => {},
        onWantedKeyChange: () => {},
        onAnsweredKeyChange: () => {},
        onSettleTimersChange: () => {},
      });
      const baseSnap = demoSnapshot();
      const request: PatchWanted = {
        mediaId: 'm1',
        slot: 'a',
        region: { x: 160, y: 96, width: 384, height: 384 },
        input: buildStartInput(baseSnap.settings, {
          mediaIds: ['m1'],
          task: 'upscale',
          batchMode: false,
          hasAudio: false,
        }),
      };

      // Initial open while uninstalled ('10': Kandinsky installed, taef1 missing) sends initial check.
      square.syncPatch('a', request, '10');
      expect(reqSpy).toHaveBeenCalledTimes(1);
      reqSpy.mockClear();

      // External / inline download finishes ('10' -> '11') at the exact same place: fires immediately with force=true!
      square.syncPatch('a', request, '11');
      expect(reqSpy).toHaveBeenCalledTimes(1);
      expect(reqSpy.mock.calls[0][0].force).toBe(true);
    } finally {
      isTauriSpy.mockRestore();
      reqSpy.mockRestore();
      vi.useRealTimers();
    }
  });
});
