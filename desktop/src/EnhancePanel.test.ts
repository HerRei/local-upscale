// @vitest-environment jsdom

import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { tick } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import EnhancePanel from './EnhancePanel.svelte';
import { demoSnapshot } from './lib/demo';
import type { EnhancePanelActions, EnhancePanelView } from './lib/enhancePanel';
import { NO_AREAS } from './lib/maskPaint';
import type { PlanStage } from './lib/plan';
import type { AppSnapshot, MediaItem, UiSettings } from './lib/types';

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
});
