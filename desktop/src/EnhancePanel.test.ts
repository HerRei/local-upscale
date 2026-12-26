// @vitest-environment jsdom

import { cleanup, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { tick } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App.svelte';
import EnhancePanel from './EnhancePanel.svelte';
import { demoSnapshot } from './lib/demo';
import type { EnhancePanelActions, EnhancePanelView } from './lib/enhancePanel';
import { NO_AREAS } from './lib/maskPaint';
import type { PlanStage } from './lib/plan';
import type { AppSnapshot, EnhanceSettings, MediaItem, UiSettings } from './lib/types';

const scopeApi = vi.hoisted(() => ({
  enabled: false,
  bootstrap: vi.fn<() => Promise<AppSnapshot>>(),
  refreshSnapshot: vi.fn<() => Promise<AppSnapshot>>(),
  saveSettings: vi.fn<(settings: UiSettings, onlyIfQueueIdle?: boolean) => Promise<void>>(
    async () => undefined,
  ),
  setMediaSettings: vi.fn<(mediaId: string, settings: EnhanceSettings | null) => Promise<void>>(
    async () => undefined,
  ),
  selectMedia: vi.fn<(id: string) => Promise<void>>(async () => undefined),
  startJobs: vi.fn<(...args: unknown[]) => Promise<void>>(async () => undefined),
}));

vi.mock('./lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./lib/api')>();
  return {
    ...actual,
    isTauri: vi.fn(() => scopeApi.enabled),
    bootstrap: (...args: Parameters<typeof actual.bootstrap>) =>
      scopeApi.enabled ? scopeApi.bootstrap(...args) : actual.bootstrap(...args),
    refreshSnapshot: (...args: Parameters<typeof actual.refreshSnapshot>) =>
      scopeApi.enabled ? scopeApi.refreshSnapshot(...args) : actual.refreshSnapshot(...args),
    saveSettings: (...args: Parameters<typeof actual.saveSettings>) =>
      scopeApi.enabled ? scopeApi.saveSettings(...args) : actual.saveSettings(...args),
    setMediaSettings: (...args: Parameters<typeof actual.setMediaSettings>) =>
      scopeApi.enabled ? scopeApi.setMediaSettings(...args) : actual.setMediaSettings(...args),
    selectMedia: (...args: Parameters<typeof actual.selectMedia>) =>
      scopeApi.enabled ? scopeApi.selectMedia(...args) : actual.selectMedia(...args),
    startJobs: (...args: Parameters<typeof actual.startJobs>) =>
      scopeApi.enabled ? scopeApi.startJobs(...args) : actual.startJobs(...args),
    listenForWorker: vi.fn(async () => () => {}),
    listenForStateChange: vi.fn(async () => () => {}),
    listenForNativeMenu: vi.fn(async () => () => {}),
    listenForLaunchIntent: vi.fn(async () => () => {}),
    listenForSecondCopy: vi.fn(async () => () => {}),
    listenForFileDrops: vi.fn(async () => () => {}),
    listenForEngineStatus: vi.fn(async () => () => {}),
    listenForModelMove: vi.fn(async () => () => {}),
    listenForUpdates: vi.fn(async () => () => {}),
    takeLaunchIntents: vi.fn(async () => []),
    listAllMediaResults: vi.fn(async () => []),
    listAllResults: vi.fn(async () => []),
    listMediaResults: vi.fn(async () => ({
      media_id: '',
      results: [],
      total_count: 0,
      completed_count: 0,
      available_count: 0,
      default_result_id: null,
    })),
    planJob: vi.fn(async () => []),
    estimateJob: vi.fn(async () => null),
    estimateEdit: vi.fn(async () => null),
    systemAccent: vi.fn(async () => null),
    getCacheSize: vi.fn(async () => 0),
    getStepStrokes: vi.fn(async () => []),
    getRepairStrokes: vi.fn(async () => []),
    getFoundMarks: vi.fn(async () => []),
    getFoundMask: vi.fn(async () => null),
    listCrashReports: vi.fn(async () => []),
    updateStatus: vi.fn(async () => ({
      state: 'idle',
      current_version: '0.8.0',
      checked_at: null,
      update: null,
      progress: null,
      error: '',
    })),
    checkForUpdates: vi.fn(async () => null),
    previewOutputName: vi.fn(async () => ({ name: 'photo_4x.png' })),
    probePath: vi.fn(async () => undefined),
    requestThumbnail: vi.fn(async () => undefined),
    modelSpeeds: vi.fn(async () => ({ speeds: [], runs: [] })),
    prepareRequest: vi.fn(async () => undefined),
  };
});

function photoMedia(): MediaItem {
  return {
    id: 'photo-1',
    name: 'Alpine lake 1.jpg',
    path: '/photos/Alpine lake 1.jpg',
    kind: 'image',
    width: 1600,
    height: 1067,
    fps: 0,
    frame_count: 1,
    duration_seconds: 0,
    probe_status: 'ready',
    preview_data_url: '',
    error: '',
    selected: true,
    beside_folder: '/photos',
  };
}

function makeActions(): EnhancePanelActions {
  return {
    setTask: vi.fn(),
    updateSettings: vi.fn(),
    openRecipeEditor: vi.fn(async () => {}),
    openRecipesLibrary: vi.fn(),
    applyPreset: vi.fn(),
    applyRecipe: vi.fn(),
    addRecipe: vi.fn(async () => {}),
    updateRecipe: vi.fn(async () => {}),
    applyWorkflow: vi.fn(),
    setContent: vi.fn(),
    setUpscaleMethod: vi.fn(),
    radioGroupKeydown: vi.fn(),
    toggleFix: vi.fn(),
    pickFixModel: vi.fn(),
    pickUpscaler: vi.fn(),
    pickPhotoModel: vi.fn(),
    pickVideoModel: vi.fn(),
    resetPicks: vi.fn(),
    seeFixOnPhoto: vi.fn(),
    previewStepParams: vi.fn(),
    showCropGuide: vi.fn(),
    setSequenceRate: vi.fn(),
    paintRepair: vi.fn(),
    paintRemove: vi.fn(),
    paintText: vi.fn(),
    paintArea: vi.fn(),
    clearArea: vi.fn(),
    setSize: vi.fn(),
    openLibrary: vi.fn(),
    moveFix: vi.fn(async () => {}),
    chooseCustomModel: vi.fn(async () => {}),
    changeCheckpointConsent: vi.fn(async () => {}),
    openAnyLicense: vi.fn(async () => {}),
    openAnySource: vi.fn(async () => {}),
    openCustomEdit: vi.fn(),
    runDownload: vi.fn(async () => {}),
    retryPlan: vi.fn(),
    chooseEditRuntime: vi.fn(async () => {}),
    retryOnCpu: vi.fn(async () => {}),
    chooseModelFolder: vi.fn(async () => {}),
    resetModelFolder: vi.fn(async () => {}),
    chooseInAdvanced: vi.fn(),
    useDefaultsForSession: vi.fn(),
    chooseOutput: vi.fn(async () => {}),
    openSettings: vi.fn(),
    refreshCapabilities: vi.fn(async () => true),
    checkPhoto: vi.fn(async () => {}),
    cancelCheckDownload: vi.fn(async () => {}),
    useSuggestion: vi.fn(async () => {}),
    undoSuggestion: vi.fn(async () => {}),
    previewSuggestion: vi.fn(),
    dismissSuggestion: vi.fn(),
    loadSpeeds: vi.fn(async () => ({ speeds: [], runs: [] })),
  };
}

function makeView(
  patch: Partial<EnhancePanelView> = {},
  settingsPatch: Partial<UiSettings> = {},
): { snapshot: AppSnapshot; view: EnhancePanelView } {
  const snapshot = demoSnapshot();
  snapshot.engine = {
    status: 'ready',
    features: ['image_edit', 'patch_preview', 'fix_strength'],
    message: '',
  } as unknown as AppSnapshot['engine'];
  snapshot.capabilities.devices = [
    {
      id: 'mps',
      type: 'mps',
      name: 'Apple M1 Pro',
      total_memory: 16 * 1024 ** 3,
      free_memory: 12 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [256, 512],
    },
  ];
  snapshot.capabilities.system_ram_total = 16 * 1024 ** 3;
  const media = photoMedia();
  snapshot.media = [media];
  const settings: UiSettings = {
    ...snapshot.settings,
    task: 'upscale',
    content: 'illustration',
    output_scale: 4,
    quality: 'quick',
    device_id: 'mps',
    ...settingsPatch,
  };
  snapshot.settings = settings;
  const upscaler =
    snapshot.catalog.models.find((m) => m.model_id === 'localsr_illustration_s_x4_v1') ??
    snapshot.catalog.models.find(
      (m) => m.availability !== 'coming_soon' && m.purposes.includes('illustration'),
    ) ??
    snapshot.catalog.models[0];
  const editModel =
    snapshot.edit.models.find((m) => m.model_id === 'flux2_klein_4b_q4_0') ??
    snapshot.edit.models[0];
  const isEdit = settings.task === 'edit';
  const plan: PlanStage[] = isEdit
    ? [
        {
          role: 'primary',
          kind: 'edit',
          label: 'Edit',
          editModel,
          installed: true,
          canDownload: true,
          needsFile: false,
          sizeBytes: 0,
        },
      ]
    : [
        {
          role: 'primary',
          kind: 'upscale',
          label: 'Upscale',
          model: upscaler,
          installed: true,
          canDownload: true,
          needsFile: false,
          sizeBytes: 0,
        },
      ];
  const view: EnhancePanelView = {
    page: 'enhance',
    snapshot,
    settings,
    defaultSettings: settings,
    selectedMedia: media,
    settingsLocked: false,
    runBusy: false,
    paintClosedHere: false,
    movingModels: false,
    lockReason: 'Finish or cancel the run to change settings.',
    activeQuality: 'quick',
    restoring: false,
    usingTemporalVideo: false,
    videoTask: 'upscale',
    selectedModel: upscaler,
    selectedVideoModel: undefined,
    editModel,
    editFit: 'runs',
    editOverMinimum: false,
    editSpeed: null,
    editAddon: undefined,
    editRuntime: '/fixture/sd-cli',
    editingDevice: snapshot.capabilities.devices[0],
    editSupported: true,
    editBlockReason: '',
    preservingHdr: false,
    hdrPreservationAvailable: false,
    hdrModelCompatible: true,
    audioDisabled: false,
    audioModels: [],
    selectedAudioModel: undefined,
    quickDownload: '',
    bestDownload: '',
    activeRecipeIds: new Set<string>(),
    updatableRecipe: undefined,
    sizeResult: '6400 × 4268',
    sizePhotos: [[1600, 1067]],
    sizeMaxScale: 4,
    bestModel: upscaler,
    imageFixes: [],
    noRestoreModel: false,
    planState: { status: 'ready', stages: plan },
    plan,
    changedPicks: [],
    videoAvailable: {},
    activeDevice: snapshot.capabilities.devices[0],
    downloadMap: new Map(),
    downloadFailures: {},
    canOpenTrials: true,
    canTryOthers: true,
    customModelNeedsOptIn: false,
    licenseReviewModel: undefined,
    preparing: false,
    hasNothingToRun: false,
    nothingToRunReason: '',
    temporalUnavailableReason: '',
    chosenPhotoModel: undefined,
    photoModelReason: '',
    fixPlanSupported: true,
    downloads: { stages: [], bytes: 0, left: {} },
    flashVideo: false,
    videoMemoryEngine: '',
    selectedMemory: undefined,
    outputDimensions: '',
    lastFailure: '',
    acceleratorFailure: false,
    interpolationSupported: false,
    patchLink: 'photo',
    suggestionPreviewing: false,
    startSeconds: null,
    startAnswer: null,
    estimateScope: null,
    costCount: 0,
    repairFacts: { marks: 0, marked: 0, photos: 1, open: true },
    removeFacts: { marks: 0, marked: 0, photos: 1, open: true },
    textFacts: { marks: 0, marked: 0, photos: 1, open: true },
    areaFacts: NO_AREAS,
    ...patch,
  };
  return { snapshot, view };
}

afterEach(() => {
  scopeApi.enabled = false;
  scopeApi.bootstrap.mockReset();
  scopeApi.refreshSnapshot.mockReset();
  scopeApi.saveSettings.mockClear();
  scopeApi.setMediaSettings.mockClear();
  scopeApi.selectMedia.mockClear();
  scopeApi.startJobs.mockClear();
  cleanup();
  vi.useRealTimers();
});

describe('EnhancePanel', () => {
  it('shows the lock line after 0.5 s (hidden at 499 ms, visible at 501 ms) and makes the scroll area focusable', async () => {
    vi.useFakeTimers();
    const { view } = makeView({ settingsLocked: false });
    const actions = makeActions();
    const { rerender } = render(EnhancePanel, {
      props: {
        view,
        actions,
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    const scroller = screen.getByRole('region', { name: 'Enhancement settings' });
    expect(scroller.getAttribute('tabindex')).toBe('0');
    expect(screen.queryByText('Locked while running')).toBeNull();

    await rerender({
      view: { ...view, settingsLocked: true },
      actions,
      editPrompt: '',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    });

    vi.advanceTimersByTime(499);
    await tick();
    expect(screen.queryByText('Locked while running')).toBeNull();

    vi.advanceTimersByTime(2);
    await tick();
    expect(screen.getByText('Locked while running')).toBeTruthy();

    // Unlocking hides it immediately, and re-locking restarts the 0.5 s delay.
    await rerender({
      view: { ...view, settingsLocked: false },
      actions,
      editPrompt: '',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    });
    expect(screen.queryByText('Locked while running')).toBeNull();
  });

  it('a video says Try others on this frame, a photo on this photo (GUI round 2, #7)', () => {
    const video = makeView({}, { task: 'video', content: 'photo' });
    const clip: MediaItem = {
      ...video.view.selectedMedia!,
      kind: 'video',
      fps: 24,
      frame_count: 48,
      duration_seconds: 2,
    };
    const panel = (view: EnhancePanelView) => ({
      props: {
        view,
        actions: makeActions(),
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });
    render(EnhancePanel, panel({ ...video.view, selectedMedia: clip }));
    let upscale = screen.getByRole('region', { name: 'Upscale' });
    expect(within(upscale).getByRole('button', { name: 'Try others on this frame' })).toBeTruthy();
    expect(within(upscale).queryByRole('button', { name: /this photo/ })).toBeNull();

    cleanup();
    render(EnhancePanel, panel(makeView().view));
    upscale = screen.getByRole('region', { name: 'Upscale' });
    expect(within(upscale).getByRole('button', { name: 'Try others on this photo' })).toBeTruthy();
    expect(within(upscale).queryByRole('button', { name: /this frame/ })).toBeNull();
  });

  it('an unreadable file has no input-to-output size in the Upscale heading (GUI round 2, #26)', () => {
    const { view } = makeView();
    const panel = (selectedMedia: MediaItem) => ({
      props: {
        view: { ...view, selectedMedia },
        actions: makeActions(),
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });
    const heading = () =>
      screen.getByRole('region', { name: 'Upscale' }).querySelector('.panel-head-value');
    render(
      EnhancePanel,
      panel({
        ...view.selectedMedia!,
        probe_status: 'failed',
        probe_error_code: 'video_as_image',
        error: 'Could not decode TIFF header.',
      }),
    );
    expect(heading()).toBeNull();
    cleanup();
    // A readable photo keeps its sizes.
    render(EnhancePanel, panel(view.selectedMedia!));
    expect(heading()?.textContent?.trim()).toBe('1600 × 1067 → 6400 × 4268');
  });

  it('Edit is disabled for a video and says why; a photo has no such title (GUI round 2, #8)', () => {
    const video = makeView({}, { task: 'video', content: 'photo' });
    const clip: MediaItem = {
      ...video.view.selectedMedia!,
      kind: 'video',
      fps: 24,
      frame_count: 48,
      duration_seconds: 2,
    };
    const panel = (view: EnhancePanelView) => ({
      props: {
        view,
        actions: makeActions(),
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });
    const editRadio = () =>
      within(screen.getByRole('radiogroup', { name: 'Task' })).getByRole('radio', {
        name: 'Edit',
      }) as HTMLButtonElement;
    render(EnhancePanel, panel({ ...video.view, selectedMedia: clip }));
    expect(editRadio().disabled).toBe(true);
    expect(editRadio().title).toBe('Edit is for photos.');

    cleanup();
    render(EnhancePanel, panel(makeView().view));
    expect(editRadio().disabled).toBe(false);
    expect(editRadio().hasAttribute('title')).toBe(false);
  });

  it('uses shared ModelPicker at Upscale, keeps "Try others on this photo", and blocks stand-ins by pointer and keyboard', async () => {
    const user = userEvent.setup();
    const { view } = makeView({}, { task: 'upscale', content: 'illustration' });
    const actions = makeActions();
    render(EnhancePanel, {
      props: {
        view,
        actions,
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    const upscale = screen.getByRole('region', { name: 'Upscale' });
    expect(within(upscale).getByRole('button', { name: 'Try others on this photo' })).toBeTruthy();

    const trigger = within(upscale).getByRole('button', { name: /^Upscale model/ });
    await user.click(trigger);

    const pop = screen.getByRole('group', { name: 'Upscale model options' });
    const menu = within(pop).getByRole('menu', { name: 'Upscale model' });
    const standIn = within(menu).getByRole('menuitemradio', {
      name: /LocalSR Illustration M · soon/,
    }) as HTMLButtonElement;
    expect(standIn.disabled).toBe(true);
    expect(standIn.getAttribute('aria-checked')).toBe('false');

    await user.click(standIn);
    expect(actions.pickUpscaler).not.toHaveBeenCalled();

    const enabled = Array.from(
      menu.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)'),
    );
    enabled[0].focus();
    await user.keyboard('{End}{Enter}');
    expect(document.activeElement).not.toBe(standIn);
    expect(actions.pickUpscaler).not.toHaveBeenCalledWith(
      expect.objectContaining({ availability: 'coming_soon' }),
    );

    const allModels = within(pop).getByRole('button', { name: /^All \d+ models…$/ });
    await user.click(allModels);
    expect(actions.openLibrary).toHaveBeenCalledWith('primary', undefined, expect.any(String));
  });

  it('uses shared ModelPicker at Edit and blocks stand-ins by pointer and keyboard', async () => {
    const user = userEvent.setup();
    const { view } = makeView({}, { task: 'edit', edit_model_id: 'flux2_klein_4b_q4_0' });
    const actions = makeActions();
    render(EnhancePanel, {
      props: {
        view,
        actions,
        editPrompt: 'Warm sky',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    const modelSection = screen.getByRole('region', { name: 'Model plan' });
    const trigger = within(modelSection).getByRole('button', { name: /^Edit model/ });
    await user.click(trigger);

    const pop = screen.getByRole('group', { name: 'Edit model options' });
    const menu = within(pop).getByRole('menu', { name: 'Edit model' });
    const standIn = within(menu).getByRole('menuitemradio', {
      name: /LocalSR Edit · soon/,
    }) as HTMLButtonElement;
    expect(standIn.disabled).toBe(true);

    await user.click(standIn);
    expect(actions.updateSettings).not.toHaveBeenCalled();

    const enabled = Array.from(
      menu.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)'),
    );
    enabled[0].focus();
    await user.keyboard('{End}');
    expect(document.activeElement).not.toBe(standIn);

    const allModels = within(pop).getByRole('button', { name: /^All \d+ models…$/ });
    await user.click(allModels);
    expect(actions.openLibrary).toHaveBeenCalledWith('edit');
  });

  it('Stretch shows for a linear FITS only', async () => {
    const user = userEvent.setup();
    const linearFits: MediaItem = {
      ...photoMedia(),
      id: 'fits-1',
      name: 'M31.fits',
      path: '/astro/M31.fits',
      width: 4144,
      height: 2822,
      source_format: 'fits',
      bits: 32,
      fits: { linear: true, mono: true },
    };
    const { view } = makeView(
      { selectedMedia: linearFits },
      { task: 'upscale', content: 'photo', fits_stretch: 'auto' },
    );
    const actions = makeActions();
    const mounted = render(EnhancePanel, {
      props: {
        view,
        actions,
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    const stretch = screen.getByRole('radiogroup', { name: 'Stretch' });
    const buttons = within(stretch).getAllByRole('radio');
    expect(buttons.map((b) => [b.textContent, b.getAttribute('aria-checked')])).toEqual([
      ['Automatic', 'true'],
      ['None', 'false'],
    ]);
    await user.click(buttons[1]);
    expect(actions.updateSettings).toHaveBeenLastCalledWith({ fits_stretch: 'none' });

    // Non-linear FITS hides Stretch.
    await mounted.rerender({
      view: {
        ...view,
        selectedMedia: { ...linearFits, fits: { linear: false, mono: true } },
      },
    });
    expect(screen.queryByRole('radiogroup', { name: 'Stretch' })).toBeNull();

    // Regular photo hides Stretch.
    await mounted.rerender({
      view: { ...view, selectedMedia: photoMedia() },
    });
    expect(screen.queryByRole('radiogroup', { name: 'Stretch' })).toBeNull();
  });

  it('Deinterlacer shows under Scan on an interlaced clip and keeps_steps keeps sections visible', async () => {
    const user = userEvent.setup();
    const { snapshot, view } = makeView(
      {},
      {
        task: 'video',
        video_task: 'upscale',
        selected_video_model_id: 'localsr_vsr_2x',
        output_scale: 2,
      },
    );
    const baseModel = snapshot.catalog.models[0];
    snapshot.catalog.models.push({
      ...structuredClone(baseModel),
      model_id: 'deint_clean',
      name: 'Deint Clean',
      display_name: 'Deint Clean',
      purposes: ['deinterlace'],
      native_scale: 1,
      availability: 'coming_soon',
      size_bytes: 0,
      installed: false,
    });
    const baseVideo = snapshot.catalog.video_models[0];
    const vsrModel = {
      ...structuredClone(baseVideo),
      model_id: 'localsr_vsr_2x',
      name: 'LocalSR Video Upscale 2× — Labs',
      engine_kind: 'localsr_vsr',
      keeps_steps: true,
      scales: [2],
      parameters: ['vsr_tuning'],
      installed: true,
    };
    snapshot.catalog.video_models.push(vsrModel);
    const clip: MediaItem = {
      ...photoMedia(),
      id: 'vid-1',
      name: 'tape.mp4',
      path: '/video/tape.mp4',
      kind: 'video',
      width: 768,
      height: 576,
      fps: 25,
      frame_count: 250,
      duration_seconds: 10,
      field_order: 'tff',
      has_audio: true,
    };
    snapshot.media = [clip];
    snapshot.engine = {
      ...snapshot.engine!,
      features: ['image_multi_fix', 'video_deinterlace', 'video_temporal_denoise', 'fix_strength'],
      video_engines: ['spandrel_image', 'localsr_vsr', 'flashvsr'],
    };
    const actions = makeActions();
    render(EnhancePanel, {
      props: {
        view: {
          ...view,
          snapshot,
          selectedMedia: clip,
          usingTemporalVideo: true,
          selectedVideoModel: vsrModel,
          videoAvailable: {},
        },
        actions,
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    // Motion & timing and Clean up & detail remain visible for keeps_steps models.
    expect(screen.getByRole('region', { name: 'Motion and timing' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Clean up and detail' })).toBeTruthy();
    // Content is hidden under Video AI even with keeps_steps.
    expect(screen.queryByRole('button', { name: /^Content,/ })).toBeNull();
    // Tuning control appears for vsr_tuning models.
    expect(screen.getByRole('radiogroup', { name: 'Tuning' })).toBeTruthy();
    // Deinterlacer row appears under Scan on an interlaced clip and lists Deint Clean · soon.
    const deintBtn = screen.getByRole('button', { name: /^Deinterlacer/ });
    expect(deintBtn.textContent?.trim()).toBe('Standard');
    await user.click(deintBtn);
    const menu = screen.getByRole('menu', { name: 'Deinterlacer' });
    const items = within(menu).getAllByRole('menuitemradio') as HTMLButtonElement[];
    expect(items.map((item) => item.querySelector('.picker-name')?.textContent?.trim())).toEqual([
      'Standard',
      'Deint Clean · soon',
    ]);
    expect(items[1].disabled).toBe(true);
  });

  it("Use it switches the edit model to the family's fitting size", async () => {
    vi.useFakeTimers();
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      const { snapshot, view } = makeView(
        {},
        {
          task: 'edit',
          suggestions: true,
          edit_model_id: 'qwen_edit_2511_q4_k_m',
          edit_max_dimension: 512,
        },
      );
      snapshot.capabilities.devices = [
        {
          id: 'mps',
          type: 'mps',
          name: 'Apple M1 Max',
          total_memory: 48 * 1024 ** 3,
          free_memory: 36 * 1024 ** 3,
          supports_fp16: true,
          is_integrated: true,
          recommended_tile_sizes: [256, 512],
        },
      ];
      snapshot.capabilities.system_ram_total = 48 * 1024 ** 3;
      snapshot.capabilities.system_ram_available = 36 * 1024 ** 3;
      snapshot.edit.edit_kinds = demoSnapshot({ editKinds: true }).edit.edit_kinds;
      const qwen = snapshot.edit.models.find((m) => m.model_id === 'qwen_edit_2511_q4_k_m')!;
      const actions = makeActions();
      render(EnhancePanel, {
        props: {
          view: {
            ...view,
            snapshot,
            editModel: qwen,
            editingDevice: snapshot.capabilities.devices[0],
            plan: [
              {
                role: 'primary',
                kind: 'edit',
                label: 'Edit',
                editModel: qwen,
                installed: true,
                canDownload: true,
                needsFile: false,
                sizeBytes: 0,
              },
            ],
          },
          actions,
          editPrompt: '',
          recipeName: '',
          recipeEditorOpen: false,
          termsAccepted: {},
        },
      });

      const promptBox = screen.getByLabelText('What to change');
      await user.type(promptBox, 'remove the cable');
      // Not shown before the 600 ms debounce settles.
      expect(screen.queryByText(/suits this better/)).toBeNull();
      vi.advanceTimersByTime(600);
      await tick();

      expect(screen.getByText('FLUX.2 klein 4B suits this better')).toBeTruthy();
      const useIt = screen.getByRole('button', { name: /^Use it/ });
      await user.click(useIt);
      expect(actions.updateSettings).toHaveBeenCalledWith({
        edit_model_id: 'flux2_klein_4b_q8_0',
        edit_steps: 0,
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it('a size above the recommended one gets the note above Start', () => {
    const { snapshot, view } = makeView(
      {},
      {
        task: 'edit',
        edit_model_id: 'flux2_klein_4b_q4_0',
        edit_max_dimension: 1024,
        edit_allow_any_size: true,
      },
    );
    snapshot.capabilities.devices = [
      {
        id: 'cuda:0',
        type: 'cuda',
        name: 'NVIDIA GeForce GTX 1650 (CUDA)',
        total_memory: 4 * 1024 ** 3,
        free_memory: 3.5 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [256, 512],
      },
    ];
    snapshot.capabilities.system_ram_total = 32 * 1024 ** 3;
    snapshot.capabilities.system_ram_available = 24 * 1024 ** 3;
    snapshot.engine = {
      ...snapshot.engine!,
      features: ['image_edit', 'edit_placement', 'edit_expert'],
    };
    const flux = snapshot.edit.models.find((m) => m.model_id === 'flux2_klein_4b_q4_0')!;
    const actions = makeActions();
    render(EnhancePanel, {
      props: {
        view: {
          ...view,
          snapshot,
          editModel: flux,
          editingDevice: snapshot.capabilities.devices[0],
          editRuntime: '/fixture/sd-cli',
          editSupported: true,
          editBlockReason: '',
          editOverMinimum: false,
          plan: [
            {
              role: 'primary',
              kind: 'edit',
              label: 'Edit',
              editModel: flux,
              installed: true,
              canDownload: true,
              needsFile: false,
              sizeBytes: 0,
            },
          ],
        },
        actions,
        editPrompt: 'make it warmer',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    expect(
      screen.getByText(
        '1024 px is above the 512 px LocalSR recommends here. The edit may be very slow or run out of memory.',
      ),
    ).toBeTruthy();
  });

  it('Upscale the result stores then_upscale and its size', async () => {
    const user = userEvent.setup();
    const { view } = makeView(
      {},
      { task: 'edit', edit_model_id: 'flux2_klein_4b_q4_0', then_upscale: false, then_scale: 2 },
    );
    const actions = makeActions();
    const { rerender } = render(EnhancePanel, {
      props: {
        view,
        actions,
        editPrompt: 'Remove the cable on the left',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    const promptSection = screen.getByRole('region', { name: 'Edit prompt' });
    expect(within(promptSection).getByText('After')).toBeTruthy();
    await user.click(within(promptSection).getByRole('button', { name: 'About After' }));
    expect(screen.getByRole('tooltip').textContent).toBe(
      'Upscales each edited photo straight after its edit, with the Upscale & restore settings and the size chosen here. The edit is saved too.',
    );

    const tick = within(promptSection).getByRole('checkbox', {
      name: 'Upscale the result',
    }) as HTMLInputElement;
    const scale = within(promptSection).getByRole('combobox', {
      name: 'Upscale size after edit',
    }) as HTMLSelectElement;
    expect(tick.checked).toBe(false);
    expect(scale.value).toBe('2');
    expect(Array.from(scale.options).map((o) => o.textContent)).toEqual(['2×', '3×', '4×']);

    await user.click(tick);
    expect(actions.updateSettings).toHaveBeenLastCalledWith({
      then_upscale: true,
      then_scale: 2,
    });

    await rerender({
      view: { ...view, settings: { ...view.settings, then_upscale: true, then_scale: 2 } },
      actions,
      editPrompt: 'Remove the cable on the left',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    });

    await user.selectOptions(scale, '3');
    expect(actions.updateSettings).toHaveBeenLastCalledWith({ then_scale: 3 });

    await rerender({
      view: { ...view, settings: { ...view.settings, then_upscale: true, then_scale: 3 } },
      actions,
      editPrompt: 'Remove the cable on the left',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    });
    await user.click(tick);
    expect(actions.updateSettings).toHaveBeenLastCalledWith({
      then_upscale: false,
      then_scale: 3,
    });
  });

  it('the switch shows only with two or more files', async () => {
    const p1 = photoMedia();
    const p2: MediaItem = { ...photoMedia(), id: 'photo-2', name: 'Bridge.jpg', selected: false };
    const { snapshot, view } = makeView({}, { task: 'upscale', content: 'photo' });
    snapshot.media = [p1];
    const actions = makeActions();
    const mounted = render(EnhancePanel, {
      props: {
        view: { ...view, snapshot, selectedMedia: p1 },
        actions,
        editPrompt: '',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });

    // One file: no Applies to switch.
    expect(screen.queryByRole('radiogroup', { name: 'Applies to' })).toBeNull();

    // Two photos: Applies to switch with All photos / This photo.
    snapshot.media = [p1, p2];
    await mounted.rerender({
      view: { ...view, snapshot: { ...snapshot, media: [p1, p2] }, selectedMedia: p1 },
    });
    const group = screen.getByRole('radiogroup', { name: 'Applies to' });
    const radios = within(group).getAllByRole('radio');
    expect(radios.map((r) => [r.textContent?.trim(), r.getAttribute('aria-checked')])).toEqual([
      ['All photos', 'true'],
      ['This photo', 'false'],
    ]);

    // Edit task: no Applies to switch even with two photos.
    await mounted.rerender({
      view: {
        ...view,
        snapshot: { ...snapshot, media: [p1, p2] },
        settings: { ...view.settings, task: 'edit' },
        selectedMedia: p1,
      },
    });
    expect(screen.queryByRole('radiogroup', { name: 'Applies to' })).toBeNull();
  });
});

describe('Applies to scope switch (W-24)', () => {
  function twoPhotoHost(): AppSnapshot {
    const snapshot = demoSnapshot();
    snapshot.runtime.worker = 'ready';
    snapshot.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'demo',
      engine_version: '0.8.0',
      features: ['image_multi_fix', 'fix_strength'],
      model_formats: ['pth'],
      video_engines: [],
    };
    const p1: MediaItem = {
      ...photoMedia(),
      id: 'photo-1',
      name: 'Market.jpg',
      path: '/photos/Market.jpg',
      selected: true,
    };
    const p2: MediaItem = {
      ...photoMedia(),
      id: 'photo-2',
      name: 'Bridge.jpg',
      path: '/photos/Bridge.jpg',
      selected: false,
    };
    snapshot.media = [p1, p2];
    snapshot.settings = {
      ...snapshot.settings,
      task: 'upscale',
      quality: 'quick',
      content: 'photo',
      output_scale: 4,
      selected_model_id: 'localsr_quick_x4_v1',
      fixes: [],
      fix_stages: [],
      step_stages: [],
      output_directory: '/Users/test/Desktop',
      output_format: 'png',
      device_id: 'mps',
      tile_size: 256,
      check_updates_at_launch: false,
    };
    return snapshot;
  }

  async function mountTwoPhotos(snapshot: AppSnapshot) {
    scopeApi.enabled = true;
    const live = structuredClone(snapshot);
    scopeApi.bootstrap.mockResolvedValue(structuredClone(live));
    scopeApi.refreshSnapshot.mockImplementation(async () => structuredClone(live));
    scopeApi.setMediaSettings.mockImplementation(
      async (mediaId: string, own: EnhanceSettings | null) => {
        const target = live.media.find((m) => m.id === mediaId);
        if (target) target.own_settings = own ? structuredClone(own) : null;
      },
    );
    scopeApi.saveSettings.mockImplementation(async (next: UiSettings) => {
      live.settings = structuredClone(next);
    });
    scopeApi.selectMedia.mockImplementation(async (id: string) => {
      live.media = live.media.map((m) => ({ ...m, selected: m.id === id }));
    });
    render(App);
    const scope = await screen.findByRole('radiogroup', { name: 'Applies to' });
    return { scope, live };
  }

  it('This photo copies the shared settings to the open photo', async () => {
    const user = userEvent.setup();
    const { scope } = await mountTwoPhotos(twoPhotoHost());
    const thisPhoto = within(scope).getByRole('radio', { name: 'This photo' });

    await user.click(thisPhoto);
    await waitFor(() => expect(scopeApi.setMediaSettings).toHaveBeenCalledTimes(1));
    const [mediaId, copied] = scopeApi.setMediaSettings.mock.calls[0];
    expect(mediaId).toBe('photo-1');
    expect(copied).toEqual(
      expect.objectContaining({
        quality: 'quick',
        content: 'photo',
        output_scale: 4,
        selected_model_id: 'localsr_quick_x4_v1',
      }),
    );
    const record = copied as unknown as Record<string, unknown>;
    expect(record.output_directory).toBeUndefined();
    expect(record.device_id).toBeUndefined();
    expect(thisPhoto.getAttribute('aria-checked')).toBe('true');
  });

  it("a change goes to the photo's own settings when it has them", async () => {
    const user = userEvent.setup();
    const { scope, live } = await mountTwoPhotos(twoPhotoHost());
    await user.click(within(scope).getByRole('radio', { name: 'This photo' }));
    await waitFor(() => expect(scopeApi.setMediaSettings).toHaveBeenCalledTimes(1));
    scopeApi.saveSettings.mockClear();
    scopeApi.setMediaSettings.mockClear();

    const sharedScaleBefore = live.settings.output_scale;
    const sizeGroup = screen.getByRole('radiogroup', { name: 'Size' });
    await user.click(within(sizeGroup).getByRole('radio', { name: '2×' }));

    await waitFor(() => expect(scopeApi.setMediaSettings).toHaveBeenCalledTimes(1));
    expect(scopeApi.setMediaSettings).toHaveBeenCalledWith(
      'photo-1',
      expect.objectContaining({ output_scale: 2 }),
    );
    expect(scopeApi.saveSettings).not.toHaveBeenCalled();
    expect(live.settings.output_scale).toBe(sharedScaleBefore);
  });

  it('All photos drops them', async () => {
    const user = userEvent.setup();
    const { scope } = await mountTwoPhotos(twoPhotoHost());
    await user.click(within(scope).getByRole('radio', { name: 'This photo' }));
    await waitFor(() => expect(scopeApi.setMediaSettings).toHaveBeenCalledTimes(1));
    scopeApi.setMediaSettings.mockClear();

    const allPhotos = within(scope).getByRole('radio', { name: 'All photos' });
    expect(allPhotos.getAttribute('title')).toBe(
      "Drops this photo's own settings and uses the shared ones.",
    );
    await user.click(allPhotos);

    await waitFor(() => expect(scopeApi.setMediaSettings).toHaveBeenCalledWith('photo-1', null));
    expect(allPhotos.getAttribute('aria-checked')).toBe('true');
    const status = document.querySelector('.status-bar [role="status"]');
    expect(status?.textContent).toContain('Market.jpg uses the shared settings again.');
  });

  it('Ctrl+Z restores item-scoped settings without touching shared settings, and Redo reapplies them', async () => {
    const user = userEvent.setup();
    const { scope, live } = await mountTwoPhotos(twoPhotoHost());
    // Give photo-1 its own settings and change Size to 2×.
    await user.click(within(scope).getByRole('radio', { name: 'This photo' }));
    await waitFor(() => expect(scopeApi.setMediaSettings).toHaveBeenCalledTimes(1));
    scopeApi.saveSettings.mockClear();
    scopeApi.setMediaSettings.mockClear();

    const sizeGroup = screen.getByRole('radiogroup', { name: 'Size' });
    await user.click(within(sizeGroup).getByRole('radio', { name: '2×' }));
    await waitFor(() =>
      expect(scopeApi.setMediaSettings).toHaveBeenLastCalledWith(
        'photo-1',
        expect.objectContaining({ output_scale: 2 }),
      ),
    );
    expect(scopeApi.saveSettings).not.toHaveBeenCalled();

    // Ctrl+Z undoes photo-1's Size back to 4× via set_media_settings and announces Undone: Size.
    await user.keyboard('{Control>}z{/Control}');
    await waitFor(() =>
      expect(scopeApi.setMediaSettings).toHaveBeenLastCalledWith(
        'photo-1',
        expect.objectContaining({ output_scale: 4 }),
      ),
    );
    expect(scopeApi.saveSettings).not.toHaveBeenCalled();
    expect(live.settings.output_scale).toBe(4);
    expect(document.querySelector('.status-bar [role="status"]')?.textContent).toContain(
      'Undone: Size',
    );

    // Ctrl+Shift+Z redoes photo-1's Size back to 2× and announces Redone: Size.
    await user.keyboard('{Control>}{Shift>}z{/Shift}{/Control}');
    await waitFor(() =>
      expect(scopeApi.setMediaSettings).toHaveBeenLastCalledWith(
        'photo-1',
        expect.objectContaining({ output_scale: 2 }),
      ),
    );
    expect(document.querySelector('.status-bar [role="status"]')?.textContent).toContain(
      'Redone: Size',
    );
  });
});

describe('Model row without a dot (GUI check 18 Dec, item 10)', () => {
  const panelProps = (view: EnhancePanelView) => ({
    props: {
      view,
      actions: makeActions(),
      editPrompt: '',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    },
  });

  it('a hand-picked upscaler shows no dot and says Chosen by you', () => {
    const { view } = makeView({}, { task: 'upscale', content: 'illustration' });
    const picked = view.plan[0].model!;
    render(
      EnhancePanel,
      panelProps({
        ...view,
        changedPicks: [{ key: 'upscaler', model: picked, preset: undefined }],
      }),
    );
    const row = document.querySelector('.upscale-model-row') as HTMLElement;
    expect(row.querySelector('.pick-mark')).toBeNull();
    // The spoken text and the note still say it was chosen by hand.
    expect(row.querySelector('.upscale-model-name .visually-hidden')?.textContent?.trim()).toBe(
      ', chosen by you',
    );
    expect(row.querySelector('.plan-note')?.textContent?.trim()).toMatch(/^Chosen by you · /);
  });

  it('a hand-picked several-frames video model and a Redraw photo model say Chosen by you', () => {
    const { snapshot, view } = makeView({}, { task: 'upscale', content: 'photo' });
    const video = snapshot.catalog.video_models.find(
      (model) => model.model_id === 'seedvr2_3b_q4',
    )!;
    const photo = (snapshot.catalog.photo_models ?? []).find(
      (model) => model.model_id === 'kandinsky_imagesr_2_q8',
    )!;
    const pick = (model: unknown) => [
      { key: 'upscaler' as const, model: model as never, preset: undefined },
    ];
    render(
      EnhancePanel,
      panelProps({
        ...view,
        usingTemporalVideo: true,
        selectedVideoModel: video,
        changedPicks: pick(video),
      }),
    );
    let note = document.querySelector('.upscale-model-row .plan-note')?.textContent?.trim() ?? '';
    expect(note).toMatch(/^Chosen by you · Several frames at once/);
    expect(document.querySelector('.upscale-model-row .pick-mark')).toBeNull();
    cleanup();
    render(
      EnhancePanel,
      panelProps({ ...view, chosenPhotoModel: photo, changedPicks: pick(photo) }),
    );
    note = document.querySelector('.upscale-model-row .plan-note')?.textContent?.trim() ?? '';
    expect(note).toMatch(/^Chosen by you · Invents fine texture/);
    // Without a pick the note starts as before.
    cleanup();
    render(EnhancePanel, panelProps({ ...view, chosenPhotoModel: photo }));
    note = document.querySelector('.upscale-model-row .plan-note')?.textContent?.trim() ?? '';
    expect(note).toMatch(/^Invents fine texture/);
  });

  it('the Size tip says Same redraws only for a photo model that runs at 1×', () => {
    const { snapshot, view } = makeView({}, { task: 'upscale', content: 'photo' });
    const bundle = (id: string) =>
      (snapshot.catalog.photo_models ?? []).find((model) => model.model_id === id)!;
    render(EnhancePanel, panelProps({ ...view, chosenPhotoModel: bundle('vosr_2') }));
    let text = document.body.textContent ?? '';
    expect(text).not.toContain('Same redraws the photo');
    expect(text).toContain('Same keeps the pixel size and runs only your ticked tools.');
    cleanup();
    render(
      EnhancePanel,
      panelProps({ ...view, chosenPhotoModel: bundle('kandinsky_imagesr_2_q8') }),
    );
    text = document.body.textContent ?? '';
    expect(text).toContain('Same redraws the photo');
  });
});

describe('Method segments (GUI check 18 Dec, item 2)', () => {
  const panelProps = (view: EnhancePanelView) => ({
    props: {
      view,
      actions: makeActions(),
      editPrompt: '',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    },
  });
  const method = () => screen.getByRole('radiogroup', { name: 'Method' });

  it('the selected Method segment has no accent class, for photos and videos', async () => {
    const user = userEvent.setup();
    const { snapshot, view } = makeView({}, { task: 'upscale', content: 'photo' });
    // The photo Method switch lists generative bundles the engine can run.
    (snapshot.engine!.features as string[]).push('image_kandinsky_sr');
    const photo = (snapshot.catalog.photo_models ?? []).find(
      (model) => model.model_id === 'kandinsky_imagesr_2_q8',
    )!;
    render(EnhancePanel, panelProps({ ...view, chosenPhotoModel: photo }));
    let redraw = within(method()).getByRole('radio', { name: 'Redraw' });
    expect(redraw.getAttribute('aria-checked')).toBe('true');
    expect(redraw.classList.contains('active')).toBe(true);
    expect(redraw.classList.contains('active-accent')).toBe(false);
    cleanup();
    render(EnhancePanel, panelProps(view));
    const faithful = within(method()).getByRole('radio', { name: 'Faithful' });
    expect(faithful.classList.contains('active')).toBe(true);
    expect(faithful.className).not.toContain('accent');

    cleanup();
    const video = makeView({}, { task: 'video', content: 'photo' });
    const clip = {
      ...video.view.selectedMedia!,
      kind: 'video' as const,
      fps: 24,
      frame_count: 48,
      duration_seconds: 2,
    };
    const temporal = video.snapshot.catalog.video_models.find(
      (model) => model.model_id === 'seedvr2_3b_q4',
    )!;
    render(
      EnhancePanel,
      panelProps({
        ...video.view,
        selectedMedia: clip,
        usingTemporalVideo: true,
        selectedVideoModel: temporal,
      }),
    );
    redraw = within(method()).getByRole('radio', { name: 'Redraw' });
    expect(redraw.getAttribute('aria-checked')).toBe('true');
    expect(redraw.classList.contains('active-accent')).toBe(false);
    // The video Method help names the segment as it reads: Redraw, not Video AI.
    await user.click(screen.getByRole('button', { name: 'About Method' }));
    const tip = screen.getByRole('tooltip').textContent ?? '';
    expect(tip).toContain('Redraw runs multi-frame models');
    expect(tip).not.toContain('Video AI');
  });
});

describe('Time row in the foot (GUI check 18 Dec, items 3 and 4)', () => {
  const at = new Date('2026-12-05T10:00:00').getTime() / 1000;
  const answer = (seconds: number) => ({
    seconds,
    low: seconds,
    high: seconds,
    source: 'probe' as const,
    measured_at: at,
    parts: [],
    device_name: 'Apple GPU',
  });
  const scope = { kind: 'plan' as const, plan_id: 'p1' };
  const props = (view: EnhancePanelView) => ({
    view,
    actions: makeActions(),
    editPrompt: '',
    recipeName: '',
    recipeEditorOpen: false,
    termsAccepted: {},
  });
  const row = () => document.querySelector('.foot-cost') as HTMLElement | null;

  it('counts videos as videos, not photos (GUI test R2 B2-09)', () => {
    const { view } = makeView({ costCount: 3 }, { task: 'video' });
    render(EnhancePanel, {
      props: props({ ...view, startAnswer: answer(600), estimateScope: scope }),
    });
    const value = row()!.querySelector('.foot-cost-time')!;
    expect(value.textContent).toContain('for 3 videos');
    expect(value.textContent).not.toContain('photos');
  });

  it('the estimate is a Time row with no date in its value', () => {
    const { view } = makeView();
    render(EnhancePanel, {
      props: props({ ...view, startAnswer: answer(2), estimateScope: scope }),
    });
    expect(row()!.querySelector('.foot-output-key')?.textContent?.trim()).toBe('Time');
    const value = row()!.querySelector('.foot-cost-time')!;
    expect(value.querySelector('.foot-cost-value')?.textContent?.trim()).toBe('2 s');
    expect(value.querySelector('.foot-cost-word')?.textContent?.trim()).toBe('measured');
    expect(value.textContent).not.toContain('·');
    expect(value.textContent).not.toContain('Dec');
    // The date stays in the tooltip.
    expect(value.getAttribute('title')).toBe('Measured on Apple GPU on 5 Dec.');
  });

  it('keeps the Time row with … while the plan and the estimate refresh, then shows the new time', async () => {
    const { view } = makeView();
    const ready = { ...view, startAnswer: answer(2), estimateScope: scope };
    const { rerender } = render(EnhancePanel, { props: props(ready) });
    const first = row();
    expect(first).not.toBeNull();
    // A setting changed: the plan reloads, and the old answer and scope are cleared.
    await rerender({
      view: {
        ...ready,
        planState: { status: 'loading', stages: view.plan, first: false },
        startAnswer: null,
        estimateScope: null,
      },
    });
    expect(row()).toBe(first);
    expect(row()!.querySelector('.foot-output-key')?.textContent?.trim()).toBe('Time');
    expect(row()!.querySelector('.foot-cost-time')?.textContent?.trim()).toBe('…');
    expect(row()!.textContent).not.toContain('2 s');
    expect(within(row()!).queryByRole('button')).toBeNull();
    // The plan is ready and the estimate is on its way: still held.
    await rerender({
      view: { ...ready, startAnswer: null, estimateScope: scope, estimatePending: true },
    });
    expect(row()).toBe(first);
    expect(row()!.querySelector('.foot-cost-time')?.textContent?.trim()).toBe('…');
    // The new answer arrives.
    await rerender({ view: { ...ready, startAnswer: answer(8), estimatePending: false } });
    expect(row()).toBe(first);
    expect(row()!.querySelector('.foot-cost-value')?.textContent?.trim()).toBe('8 s');
    expect(row()!.querySelector('.foot-cost-word')?.textContent?.trim()).toBe('measured');
  });

  it('lets the Time row go for another photo, a first load, a plan error or no estimate', async () => {
    const { view } = makeView();
    const ready = { ...view, startAnswer: answer(2), estimateScope: scope };
    const loading = {
      ...ready,
      planState: { status: 'loading' as const, stages: view.plan, first: false },
      startAnswer: null,
      estimateScope: null,
    };
    const { rerender } = render(EnhancePanel, { props: props(ready) });
    // Another photo is open.
    await rerender({
      view: { ...loading, selectedMedia: { ...view.selectedMedia!, id: 'photo-2' } },
    });
    expect(row()).toBeNull();
    // The first load.
    await rerender({ view: ready });
    await rerender({
      view: { ...loading, planState: { status: 'loading', stages: [], first: true } },
    });
    expect(row()).toBeNull();
    // A plan error.
    await rerender({ view: ready });
    await rerender({
      view: { ...loading, planState: { status: 'error', stages: [], message: 'no plan' } },
    });
    expect(row()).toBeNull();
    // The refresh ends without an estimate.
    await rerender({ view: ready });
    await rerender({ view: loading });
    expect(row()).not.toBeNull();
    await rerender({ view: { ...ready, startAnswer: null, estimateScope: null } });
    expect(row()).toBeNull();
  });

  it('renders estimate as a benchmark link button with no dot, about, rough, ImproveEstimate, or reserved line', async () => {
    const user = userEvent.setup();
    const { view } = makeView();
    const actions = makeActions();
    render(EnhancePanel, {
      props: {
        ...props({
          ...view,
          startAnswer: {
            seconds: 110,
            low: 40,
            high: 180,
            source: 'catalog',
            measured_at: null,
            parts: [],
            device_name: 'Apple GPU',
            class_name: 'Apple M1 Pro class',
            improve: { models: 1, of: 1, seconds: 15 },
          },
          estimateScope: scope,
        }),
        actions,
      },
    });
    const footRow = row()!;
    expect(footRow.classList.contains('has-improve')).toBe(false);
    expect(footRow.style.minHeight).toBe('');
    expect(footRow.textContent).not.toContain('·');
    const val = footRow.querySelector('.foot-cost-value')!.textContent!.trim();
    expect(val).toBe('40 s to 3 min');
    expect(val).not.toContain('about');
    expect(within(footRow).queryByRole('button', { name: 'Improve estimate' })).toBeNull();
    const btn = within(footRow).getByRole('button', { name: 'estimate' });
    expect(btn.textContent?.trim()).toBe('estimate');
    expect(btn.getAttribute('title')).toContain(
      'Opens the benchmark, which measures this computer.',
    );
    await user.click(btn);
    expect(actions.openSettings).toHaveBeenCalledWith('benchmark');
  });

  it('renders measured and job times as measured, anchor and arch as estimate, with no button (R1-04)', () => {
    const sources: Array<NonNullable<EnhancePanelView['startAnswer']>> = [
      answer(240),
      { ...answer(240), source: 'job', whole_job: true },
      {
        ...answer(240),
        source: 'anchor',
        parts: [
          {
            model_id: 'localsr_quick_x4_v1',
            stage: 'upscale',
            seconds: 240,
            source: 'anchor',
            measured_at: at,
            anchor_model_id: 'localsr_best_x4_v1',
          },
        ],
      },
      { ...answer(240), source: 'arch' },
    ];
    // A time taken from another model or from the architecture was not measured (R1-04).
    const words = ['measured', 'measured', 'estimate', 'estimate'];
    for (const [index, startAnswer] of sources.entries()) {
      cleanup();
      const { view } = makeView();
      render(EnhancePanel, {
        props: props({ ...view, startAnswer, estimateScope: scope }),
      });
      const footRow = row()!;
      expect(footRow.classList.contains('has-improve')).toBe(false);
      expect(within(footRow).queryByRole('button')).toBeNull();
      expect(footRow.textContent).not.toContain('·');
      expect(footRow.querySelector('.foot-cost-value')?.textContent?.trim()).toBe('4 min');
      expect(footRow.querySelector('.foot-cost-word')?.textContent?.trim()).toBe(words[index]);
      expect(footRow.querySelector('.visually-hidden')?.textContent).toContain(words[index]);
    }
  });

  it('renders stale measurement as an estimate link and no-time as a Measure it link, and measuring… during a benchmark', async () => {
    const user = userEvent.setup();
    const { view } = makeView();
    const actions = makeActions();
    const { rerender } = render(EnhancePanel, {
      props: {
        ...props({
          ...view,
          startAnswer: {
            ...answer(240),
            parts: [
              {
                model_id: 'localsr_quick_x4_v1',
                stage: 'upscale',
                seconds: 240,
                source: 'probe',
                measured_at: at,
                stale: 'age',
              },
            ],
          },
          estimateScope: scope,
        }),
        actions,
      },
    });
    const staleBtn = within(row()!).getByRole('button', { name: 'estimate' });
    await user.click(staleBtn);
    expect(actions.openSettings).toHaveBeenCalledWith('benchmark');

    const probeSnap = structuredClone(view.snapshot);
    probeSnap.engine = {
      ...(probeSnap.engine ?? {
        protocol_version: 1,
        minimum_protocol_version: 1,
        engine_id: 'test',
        engine_version: '1',
        model_formats: [],
        video_engines: [],
        features: [],
      }),
      features: [...(probeSnap.engine?.features ?? []), 'speed_probe_v1'],
    };
    await rerender({
      view: {
        ...view,
        snapshot: probeSnap,
        startAnswer: null,
        estimateScope: scope,
      },
      actions,
    });
    expect(row()!.querySelector('.foot-cost-value')?.textContent?.trim()).toBe('No time yet');
    const measureBtn = within(row()!).getByRole('button', { name: 'Measure it' });
    await user.click(measureBtn);
    expect(actions.openSettings).toHaveBeenCalledTimes(2);

    const benchSnap = structuredClone(view.snapshot);
    benchSnap.runtime.active_job_id = 'benchmark-1';
    await rerender({
      view: { ...view, snapshot: benchSnap, startAnswer: answer(70), estimateScope: scope },
      actions,
    });
    expect(within(row()!).queryByRole('button')).toBeNull();
    expect(row()!.querySelector('.foot-cost-word')?.textContent?.trim()).toBe('measuring…');
  });
});

describe('Edit Size row (GUI check 18 Dec, item 9)', () => {
  function renderEdit(modelId: string, chosenId = modelId) {
    const { snapshot, view } = makeView({}, { task: 'edit', edit_model_id: chosenId });
    const model = snapshot.edit.models.find((m) => m.model_id === modelId)!;
    const chosen = snapshot.edit.models.find((m) => m.model_id === chosenId)!;
    const actions = makeActions();
    render(EnhancePanel, {
      props: {
        view: {
          ...view,
          editModel: chosen,
          plan: [
            {
              role: 'primary',
              kind: 'edit',
              label: 'Edit',
              editModel: model,
              installed: false,
              canDownload: true,
              needsFile: false,
              sizeBytes: model.total_size_bytes,
            },
          ],
        },
        actions,
        editPrompt: 'Warm sky',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });
    return { actions, model };
  }

  it("the Size row lists a family's sizes and its ? explains them", async () => {
    const user = userEvent.setup();
    const { actions } = renderEdit('qwen_edit_2511_q2_k');
    const modelSection = screen.getByRole('region', { name: 'Model plan' });
    const sizeTrigger = within(modelSection).getByRole('button', {
      name: 'Size, Compact · Q2_K',
    });
    expect(sizeTrigger.textContent?.replace(/\s+/g, ' ').trim()).toBe('Compact · Q2_K');
    // The note under Model leaves the size word to the Size row.
    const note = modelSection.querySelector('.edit-model-row .plan-note');
    expect(note?.textContent ?? '').not.toMatch(/Compact/);
    // Its ? says what a size is.
    expect(within(modelSection).getByRole('button', { name: 'About Size' })).toBeTruthy();
    expect(
      Array.from(modelSection.querySelectorAll('.help-tip-text')).map((node) => node.textContent),
    ).toContain(
      'Smaller sizes store the same model with less precision: less memory, slightly less fine detail. Take Recommended unless this computer has memory to spare.',
    );

    await user.click(sizeTrigger);
    const pop = screen.getByRole('group', { name: 'Size options' });
    const menu = within(pop).getByRole('menu', { name: 'Size' });
    const items = within(menu).getAllByRole('menuitemradio');
    expect(
      items.map((item) =>
        item.querySelector('.picker-name')?.textContent?.replace(/\s+/g, ' ').trim(),
      ),
    ).toEqual([
      'Small Q2_K mix',
      'Compact Q2_K',
      'Compact Q3_K_S',
      'Balanced Q4_K_M',
      'High detail Q5_K_M',
      'High detail Q6_K',
      'Full detail Q8_0',
    ]);
    expect(items[1].getAttribute('aria-checked')).toBe('true');
    expect(items.filter((item) => item.textContent?.includes('Recommended'))).toHaveLength(1);
    expect(items[1].querySelector('.picker-sub')?.textContent).toMatch(/ download/);
    // On this 16 GB Mac the larger sizes cannot be chosen.
    expect((items.at(-1) as HTMLButtonElement).disabled).toBe(true);

    await user.click(items[0]);
    expect(actions.updateSettings).toHaveBeenCalledWith({
      edit_model_id: 'qwen_edit_2511_small',
      edit_steps: 0,
    });
  });

  it('keeps the Size row while the plan still names the size chosen before (GUI check 18 Dec, item 4)', () => {
    // FLUX.2 klein was just chosen; the plan for it has not come back, so the Model row
    // still shows Qwen Compact. The Size row stays with it rather than going away for a moment.
    renderEdit('qwen_edit_2511_q2_k', 'flux2_klein_4b_q8_0');
    const modelSection = screen.getByRole('region', { name: 'Model plan' });
    expect(within(modelSection).getByRole('button', { name: 'Size, Compact · Q2_K' })).toBeTruthy();
    expect(modelSection.querySelector('.edit-model-row .plan-note')?.textContent ?? '').not.toMatch(
      /Compact/,
    );
  });

  it('no Size row for a family with one size', () => {
    renderEdit('mage_flow_edit_turbo_q6_k');
    const modelSection = screen.getByRole('region', { name: 'Model plan' });
    expect(within(modelSection).queryByRole('button', { name: /^Size, / })).toBeNull();
    expect(within(modelSection).queryByText('Size')).toBeNull();
    // Without a Size row the note keeps the size word.
    expect(modelSection.querySelector('.edit-model-row .plan-note')?.textContent).toMatch(
      /High detail/,
    );
  });

  it('the Edit model list names each family once and chooses the size it names', async () => {
    const user = userEvent.setup();
    const { actions } = renderEdit('flux2_klein_4b_q4_0');
    const modelSection = screen.getByRole('region', { name: 'Model plan' });
    await user.click(within(modelSection).getByRole('button', { name: /^Edit model/ }));
    const menu = within(screen.getByRole('group', { name: 'Edit model options' })).getByRole(
      'menu',
      { name: 'Edit model' },
    );
    const names = within(menu)
      .getAllByRole('menuitemradio')
      .map((item) => item.querySelector('.picker-name')?.textContent?.replace(/\s+/g, ' ').trim());
    expect(names.filter((name) => name?.startsWith('Qwen Image Edit 2511'))).toHaveLength(1);
    const qwen = within(menu).getByRole('menuitemradio', { name: /^Qwen Image Edit 2511/ });
    expect(qwen.querySelector('.picker-sub')?.textContent).toMatch(
      /^Compact · Q2_K · .+ download$/,
    );
    await user.click(qwen);
    expect(actions.updateSettings).toHaveBeenCalledWith({
      edit_model_id: 'qwen_edit_2511_q2_k',
      edit_steps: 0,
    });
  });
});

describe('Content menu (GUI check 18 Dec, item 1)', () => {
  const props = (view: EnhancePanelView, actions = makeActions()) => ({
    props: {
      view,
      actions,
      editPrompt: '',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    },
  });
  const names = (menu: HTMLElement) =>
    within(menu)
      .getAllByRole('menuitemradio')
      .map((item) => item.querySelector('.picker-name')?.textContent?.replace(/\s+/g, ' ').trim());
  const withAstroStandIn = (snapshot: AppSnapshot) => {
    snapshot.catalog.models = snapshot.catalog.models.filter(
      (model) => !model.content?.includes('astro'),
    );
    snapshot.catalog.models.push({
      ...structuredClone(snapshot.catalog.models[0]),
      model_id: 'astro_soon',
      name: 'Astro stand-in',
      content: ['astro'],
      availability: 'coming_soon',
    });
  };

  it("Content opens the app's menu and chooses on click", async () => {
    const user = userEvent.setup();
    const { snapshot, view } = makeView({}, { content: 'photo' });
    withAstroStandIn(snapshot);
    const actions = makeActions();
    render(EnhancePanel, props(view, actions));
    expect(screen.queryByRole('combobox', { name: 'Content' })).toBeNull();
    const trigger = screen.getByRole('button', { name: 'Content, Photo' });
    expect(trigger.classList.contains('select-trigger')).toBe(true);
    expect(trigger.querySelector('.pop-chevron')).toBeTruthy();
    // The row keeps its label and ?.
    expect(screen.getByRole('button', { name: 'About Content' })).toBeTruthy();
    await user.click(trigger);
    const menu = within(screen.getByRole('group', { name: 'Content' })).getByRole('menu', {
      name: 'Content',
    });
    expect(names(menu)).toEqual(['Photo', 'Illustration', 'Film', 'Old video', 'Astro · soon']);
    expect(within(menu).getAllByRole('menuitemradio')[0].getAttribute('aria-checked')).toBe('true');
    await user.click(within(menu).getByRole('menuitemradio', { name: /^Illustration/ }));
    expect(actions.setContent).toHaveBeenCalledWith('illustration');
    expect(screen.queryByRole('menu', { name: 'Content' })).toBeNull();
  });

  it('Astro is listed disabled with · soon', async () => {
    const user = userEvent.setup();
    const { snapshot, view } = makeView({}, { content: 'photo' });
    withAstroStandIn(snapshot);
    const actions = makeActions();
    render(EnhancePanel, props(view, actions));
    await user.click(screen.getByRole('button', { name: /^Content,/ }));
    const astro = screen.getByRole('menuitemradio', { name: /^Astro/ }) as HTMLButtonElement;
    expect(astro.disabled).toBe(true);
    expect(astro.title).toBe('Coming in an update.');
    await user.click(astro);
    expect(actions.setContent).not.toHaveBeenCalled();
  });

  it('Content is disabled at Same size with its reason', () => {
    const { view } = makeView({ restoring: true }, { content: 'photo' });
    render(EnhancePanel, props(view));
    const trigger = screen.getByRole('button', { name: /^Content,/ }) as HTMLButtonElement;
    expect(trigger.disabled).toBe(true);
    expect(trigger.title).toBe('Content chooses the upscaler. Nothing is enlarged at Same size.');
  });

  it('names the automatic pick with (Auto)', () => {
    const { view } = makeView(
      { contentAuto: true, contentAutoReason: 'it has many flat colours' },
      { content: 'illustration' },
    );
    render(EnhancePanel, props(view));
    expect(screen.getByRole('button', { name: 'Content, Illustration (Auto)' })).toBeTruthy();
  });
});

describe('Edit › Mode: Change | Expand (Labs)', () => {
  async function mountMode(
    opts: {
      labs?: boolean;
      feature?: boolean;
      expand?: boolean;
      viewPatch?: Partial<EnhancePanelView>;
      actionsPatch?: Partial<EnhancePanelActions>;
    } = {},
  ) {
    const { expandMode, expandSides } = await import('./lib/expandStore');
    expandSides.set({});
    expandMode.set(Boolean(opts.expand));
    const { view, snapshot } = makeView(opts.viewPatch ?? {}, {
      task: 'edit',
      edit_model_id: 'flux2_klein_4b_q4_0',
      expand: opts.labs ?? true,
    });
    snapshot.engine!.features.push('edit_mask', 'edit_references');
    if (opts.feature ?? true) snapshot.engine!.features.push('edit_expand');
    const actions = { ...makeActions(), ...opts.actionsPatch };
    const result = render(EnhancePanel, {
      props: {
        view,
        actions,
        editPrompt: 'Replace the background',
        recipeName: '',
        recipeEditorOpen: false,
        termsAccepted: {},
      },
    });
    return { ...result, actions, view, expandMode, expandSides };
  }
  afterEach(async () => {
    const { expandMode, expandSides } = await import('./lib/expandStore');
    expandMode.set(false);
    expandSides.set({});
  });

  it('has no Mode row with Labs › Expand off', async () => {
    await mountMode({ labs: false });
    expect(screen.queryByRole('radiogroup', { name: 'Mode' })).toBeNull();
    expect(screen.getByRole('region', { name: 'Edit prompt' })).toBeTruthy();
  });
  it('has no Mode row when the engine does not list edit_expand', async () => {
    await mountMode({ feature: false });
    expect(screen.queryByRole('radiogroup', { name: 'Mode' })).toBeNull();
  });
  it('shows Mode under Task with Change chosen, and the composer without an Expand tool', async () => {
    await mountMode();
    const group = screen.getByRole('radiogroup', { name: 'Mode' });
    const radios = within(group).getAllByRole('radio');
    expect(radios.map((radio) => radio.textContent?.trim())).toEqual(['Change', 'Expand']);
    expect(radios[0].getAttribute('aria-checked')).toBe('true');
    expect(radios[0].tabIndex).toBe(0);
    expect(radios[1].tabIndex).toBe(-1);
    expect(group.getAttribute('aria-describedby')).toBeTruthy();
    // Under Task, in the same top section.
    const task = screen.getByRole('radiogroup', { name: 'Task' });
    expect(task.closest('section')).toBe(group.closest('section'));
    expect(
      task.closest('.panel-row')!.compareDocumentPosition(group) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Edit prompt' })).toBeTruthy();
    expect(screen.queryByText('Expand…')).toBeNull();
    expect(document.querySelector('.recipe-bar')).not.toBeNull();
  });
  it('names Expand in the Mode tip and drops the old Expand paragraph from What to change', async () => {
    const user = userEvent.setup();
    await mountMode();
    await user.click(screen.getByRole('button', { name: 'About Mode' }));
    expect(screen.getByRole('tooltip').textContent).toContain(
      'Expand makes the photo larger and fills the new area.',
    );
    await user.click(screen.getByRole('button', { name: 'About What to change' }));
    expect(screen.getByRole('tooltip').textContent).not.toContain('Expand');
  });
  it('swaps What to change for the Expand section, keeps After, and hides Recipes', async () => {
    const user = userEvent.setup();
    const { expandMode } = await mountMode();
    await user.click(screen.getByRole('radio', { name: 'Expand' }));
    const { get } = await import('svelte/store');
    expect(get(expandMode)).toBe(true);
    const region = await screen.findByRole('region', { name: 'Expand' });
    expect(screen.queryByRole('region', { name: 'Edit prompt' })).toBeNull();
    expect(within(region).getByText('Labs')).toBeTruthy();
    expect(within(region).getByRole('combobox', { name: 'Shape' })).toBeTruthy();
    expect(within(region).getByLabelText('Width in pixels')).toBeTruthy();
    expect(within(region).getByLabelText('What the new area should show (optional)')).toBeTruthy();
    expect(within(region).getByText('After')).toBeTruthy();
    expect(within(region).queryByText('Paint mask…')).toBeNull();
    expect(within(region).queryByRole('button', { name: 'Examples' })).toBeNull();
    expect(document.querySelector('.recipe-bar')).toBeNull();
    // The Mode segment keeps the focus.
    expect(document.activeElement?.textContent?.trim()).toBe('Expand');
  });
  it('sets the size from the section and puts the new size on the Edit row', async () => {
    const user = userEvent.setup();
    const { expandSides } = await mountMode({ expand: true });
    const region = await screen.findByRole('region', { name: 'Expand' });
    await user.selectOptions(within(region).getByRole('combobox', { name: 'Shape' }), '16:9');
    const { get } = await import('svelte/store');
    expect(get(expandSides)['photo-1']).toEqual({ left: 149, top: 0, right: 148, bottom: 0 });
    expect(await screen.findByText('Expand to 1897 × 1067 · Labs')).toBeTruthy();
  });
  it('shows no Expand size line in Change mode, even with a size remembered', async () => {
    const { expandSides } = await mountMode();
    expandSides.set({ 'photo-1': { left: 149, top: 0, right: 148, bottom: 0 } });
    await tick();
    expect(screen.queryByText('Expand to 1897 × 1067 · Labs')).toBeNull();
  });
  it('names a painted mask in Expand mode with Clear the mask', async () => {
    const user = userEvent.setup();
    const clearEditMask = vi.fn();
    await mountMode({
      expand: true,
      viewPatch: { editMasked: true },
      actionsPatch: { clearEditMask },
    });
    expect(await screen.findByText('Expand cannot use the painted mask.')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Clear the mask' }));
    expect(clearEditMask).toHaveBeenCalled();
  });
  it('speaks German: Modus, Ändern, Erweitern', async () => {
    const { setLocalePreference, resetLocaleForTests } = await import('./lib/i18n');
    setLocalePreference('de');
    try {
      await mountMode();
      const group = screen.getByRole('radiogroup', { name: 'Modus' });
      expect(
        within(group)
          .getAllByRole('radio')
          .map((r) => r.textContent?.trim()),
      ).toEqual(['Ändern', 'Erweitern']);
    } finally {
      resetLocaleForTests();
    }
  });
  it('names the Model section’s edit row in the interface language (Bearbeiten, 编辑)', async () => {
    const { setLocalePreference, resetLocaleForTests } = await import('./lib/i18n');
    try {
      for (const [locale, word] of [
        ['de', 'Bearbeiten'],
        ['zh-CN', '编辑'],
      ] as const) {
        setLocalePreference(locale);
        const view = await mountMode();
        expect(view.container.querySelector('.edit-model-row .stage')?.textContent?.trim()).toBe(
          word,
        );
        view.unmount();
      }
    } finally {
      resetLocaleForTests();
    }
  });
});

describe('Edit task in the Intel Mac edition', () => {
  const panelProps = (view: EnhancePanelView) => ({
    props: {
      view,
      actions: makeActions(),
      editPrompt: '',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    },
  });

  it('is disabled with the edition reason, and enabled elsewhere', () => {
    const { view } = makeView();
    render(EnhancePanel, panelProps({ ...view, intelMacEdition: true }));
    const intel = screen.getByRole('radio', { name: 'Edit' }) as HTMLButtonElement;
    expect(intel.disabled).toBe(true);
    expect(intel.title).toBe('Not in the Intel Mac edition');

    cleanup();
    render(EnhancePanel, panelProps(view));
    const appleSilicon = screen.getByRole('radio', { name: 'Edit' }) as HTMLButtonElement;
    expect(appleSilicon.disabled).toBe(false);
  });

  it('is disabled in the Windows on ARM edition too, which has no editing runtime (T21)', () => {
    const { view } = makeView();
    render(EnhancePanel, panelProps({ ...view, windowsArmEdition: true }));
    const arm = screen.getByRole('radio', { name: 'Edit' }) as HTMLButtonElement;
    expect(arm.disabled).toBe(true);
    expect(arm.title).toBe('Not in the Windows on ARM edition');
  });
});

describe('Fast preview decoder switch', () => {
  const panelProps = (view: EnhancePanelView, actions = makeActions()) => ({
    props: {
      view,
      actions,
      editPrompt: '',
      recipeName: '',
      recipeEditorOpen: false,
      termsAccepted: {},
    },
  });

  it('uses a full-width switch row for models declaring fast_preview_decoder and hides it for INT8', async () => {
    const user = userEvent.setup();
    const { snapshot, view } = makeView({}, { task: 'upscale', content: 'photo' });
    const bundle = (id: string) =>
      (snapshot.catalog.photo_models ?? []).find((model) => model.model_id === id)!;
    const withPhotoModel = (id: string) => {
      const photoModel = bundle(id);
      const stages: PlanStage[] = [
        {
          role: 'primary',
          kind: 'upscale',
          label: 'Upscale',
          photoModel,
          installed: true,
          canDownload: true,
          needsFile: false,
          sizeBytes: 0,
        },
      ];
      return {
        ...view,
        chosenPhotoModel: photoModel,
        plan: stages,
        planState: { status: 'ready' as const, stages },
      };
    };
    const actions = makeActions();
    render(EnhancePanel, panelProps(withPhotoModel('kandinsky_imagesr_2_q8'), actions));
    const toggle = screen.getByRole('switch', { name: 'Fast preview decoder' });
    expect(toggle.closest('.panel-row')?.classList.contains('panel-switch-row')).toBe(true);
    await user.click(toggle);
    expect(actions.updateSettings).toHaveBeenCalledWith({
      primary_params: { fast_preview_decoder: true },
    });

    cleanup();
    render(EnhancePanel, panelProps(withPhotoModel('kandinsky_imagesr_2_int8')));
    expect(screen.getByRole('radiogroup', { name: 'Creativity' })).toBeTruthy();
    expect(screen.queryByRole('switch', { name: 'Fast preview decoder' })).toBeNull();
  });

  it('shows Requires a 10 MB download under Fast preview decoder when enabled without taef1 installed', async () => {
    const { snapshot, view } = makeView(
      {},
      { task: 'upscale', content: 'photo', primary_params: { fast_preview_decoder: true } },
    );
    const photoModel = (snapshot.catalog.photo_models ?? []).find(
      (model) => model.model_id === 'kandinsky_imagesr_2_q8',
    )!;
    const stages: PlanStage[] = [
      {
        role: 'primary',
        kind: 'upscale',
        label: 'Upscale',
        photoModel,
        installed: true,
        canDownload: true,
        needsFile: false,
        sizeBytes: 0,
      },
    ];
    const missingTaef1Snap: AppSnapshot = {
      ...snapshot,
      catalog: {
        ...snapshot.catalog,
        step_downloads: [
          ...(snapshot.catalog.step_downloads ?? []).filter((d) => d.model_id !== 'taef1'),
          {
            ...snapshot.catalog.models[0],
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
          },
        ],
      },
    };
    const { rerender } = render(
      EnhancePanel,
      panelProps({
        ...view,
        snapshot: missingTaef1Snap,
        chosenPhotoModel: photoModel,
        plan: stages,
        planState: { status: 'ready', stages },
      }),
    );
    expect(screen.getByText('Requires a 10 MB download')).toBeTruthy();

    // Once taef1 is installed, the note disappears.
    const installedTaef1Snap: AppSnapshot = {
      ...missingTaef1Snap,
      catalog: {
        ...missingTaef1Snap.catalog,
        step_downloads: missingTaef1Snap.catalog.step_downloads?.map((d) =>
          d.model_id === 'taef1' ? { ...d, installed: true } : d,
        ),
      },
    };
    await rerender(
      panelProps({
        ...view,
        snapshot: installedTaef1Snap,
        chosenPhotoModel: photoModel,
        plan: stages,
        planState: { status: 'ready', stages },
      }).props,
    );
    expect(screen.queryByText(/Requires a .* download/)).toBeNull();
  });
});
