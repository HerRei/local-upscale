import { afterEach, describe, expect, it, vi } from 'vitest';
import { demoSnapshot } from './demo';
import {
  autoStartVerdict,
  createLaunchIntentsController,
  type AutoStartVerdictInput,
  type LaunchIntentsApi,
  type LaunchIntentsContext,
  type LaunchIntentsModalConfirm,
} from './launchIntents';
import type { AppSnapshot, LaunchIntent, MediaItem, Recipe, UiSettings } from './types';

function makeMedia(overrides: Partial<MediaItem> = {}): MediaItem {
  return {
    id: 'm1',
    path: '/tmp/photo.png',
    name: 'photo.png',
    kind: 'image',
    width: 100,
    height: 100,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    has_audio: false,
    selected: true,
    probe_status: 'ready',
    error: '',
    ...overrides,
  };
}

function makeInput(overrides: Partial<AutoStartVerdictInput> = {}): AutoStartVerdictInput {
  const base = demoSnapshot();
  const snapshot = {
    ...base,
    capabilities: {
      ...base.capabilities,
      system_ram_total: 16_000_000_000,
    },
    runtime: {
      ...base.runtime,
      worker: 'ready' as const,
      active_job_id: '',
    },
    media: [makeMedia()],
  };
  return {
    ids: ['m1'],
    snapshot,
    task: 'upscale',
    ffmpegNotice: false,
    modelReady: true,
    hdrModelCompatible: true,
    fixesReady: true,
    interpolationReady: true,
    stepsReady: true,
    ...overrides,
  };
}

describe('autoStartVerdict', () => {
  it('returns ready when capabilities, media, worker, task, and readiness flags all pass', () => {
    expect(autoStartVerdict(makeInput())).toEqual({ verdict: 'ready' });
  });

  it('waits when system RAM is 0 and the configured device is not listed yet', () => {
    const input = makeInput();
    input.snapshot = {
      ...input.snapshot,
      capabilities: { ...input.snapshot.capabilities, system_ram_total: 0, devices: [] },
      settings: { ...input.snapshot.settings, device_id: 'gpu0' },
    };
    expect(autoStartVerdict(input)).toEqual({ verdict: 'wait' });
  });

  it('waits for hardware detection even when the saved Automatic device is CPU', () => {
    const input = makeInput();
    input.snapshot = {
      ...input.snapshot,
      capabilities: {
        ...input.snapshot.capabilities,
        system_ram_total: 0,
        devices: [{ ...input.snapshot.capabilities.devices[0], name: 'CPU · detecting hardware' }],
      },
      settings: { ...input.snapshot.settings, device_id: 'cpu', automatic_device: true },
    };
    expect(autoStartVerdict(input)).toEqual({ verdict: 'wait' });
    input.snapshot.capabilities.system_ram_total = 16_000_000_000;
    input.snapshot.capabilities.devices[0].name = 'CPU';
    expect(autoStartVerdict(input)).toEqual({ verdict: 'ready' });
  });

  it('returns missing when not every requested id is in the media list', () => {
    expect(autoStartVerdict(makeInput({ ids: ['m1', 'm2'] }))).toEqual({ verdict: 'missing' });
  });

  it('waits while any requested media item is still pending probe', () => {
    const input = makeInput();
    input.snapshot = {
      ...input.snapshot,
      media: [makeMedia({ id: 'm1', probe_status: 'pending' })],
    };
    expect(autoStartVerdict(input)).toEqual({ verdict: 'wait' });
  });

  it('drops with a modal notice on failed probe when ffmpegNotice is absent, and silently when present', () => {
    const failedInput = makeInput();
    failedInput.snapshot = {
      ...failedInput.snapshot,
      media: [makeMedia({ id: 'm1', probe_status: 'failed' })],
    };

    expect(autoStartVerdict(failedInput)).toEqual({
      verdict: 'drop',
      notice: {
        title: 'Could not inspect requested media',
        message: 'At least one file could not be read, so automatic processing was cancelled.',
      },
    });

    expect(autoStartVerdict({ ...failedInput, ffmpegNotice: true })).toEqual({
      verdict: 'drop',
    });
  });

  it('drops with a modal notice when requested media mixes images and videos', () => {
    const input = makeInput({ ids: ['img1', 'vid1'] });
    input.snapshot = {
      ...input.snapshot,
      media: [
        makeMedia({ id: 'img1', kind: 'image' }),
        makeMedia({ id: 'vid1', kind: 'video', name: 'clip.mp4', path: '/tmp/clip.mp4' }),
      ],
    };
    expect(autoStartVerdict(input)).toEqual({
      verdict: 'drop',
      notice: {
        title: 'Mixed media needs two runs',
        message:
          'Images and videos use different tasks. They remain in the media list; choose one type and start it from LocalSR.',
      },
    });
  });

  it('drops with a modal notice when the task kind does not match the media kind', () => {
    expect(autoStartVerdict(makeInput({ task: 'video' }))).toEqual({
      verdict: 'drop',
      notice: {
        title: 'Task does not match the requested media',
        message:
          'The files remain in LocalSR. Choose a compatible task or recipe, then start them manually.',
      },
    });
  });

  it('waits whenever any readiness gate fails', () => {
    expect(autoStartVerdict(makeInput({ task: '' }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ modelReady: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ hdrModelCompatible: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ fixesReady: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ interpolationReady: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ stepsReady: false }))).toEqual({ verdict: 'wait' });

    const activeJob = makeInput();
    activeJob.snapshot = {
      ...activeJob.snapshot,
      runtime: { ...activeJob.snapshot.runtime, active_job_id: 'job-1' },
    };
    expect(autoStartVerdict(activeJob)).toEqual({ verdict: 'wait' });

    const startingWorker = makeInput();
    startingWorker.snapshot = {
      ...startingWorker.snapshot,
      runtime: { ...startingWorker.snapshot.runtime, worker: 'starting' },
    };
    expect(autoStartVerdict(startingWorker)).toEqual({ verdict: 'wait' });
  });
});

function makeRecipe(overrides: Partial<Recipe> = {}): Recipe {
  return {
    id: 'rec-1',
    name: 'Film Grain',
    task: 'upscale',
    model_id: 'realesrgan-x4plus',
    output_scale: 4,
    tile_size: 512,
    halo: 32,
    precision: 'fp16',
    safe_memory: false,
    ...overrides,
  };
}

function createHarness(overrides: Partial<LaunchIntentsContext> = {}) {
  const base = demoSnapshot();
  const snapshot: AppSnapshot = {
    ...base,
    settings: { ...base.settings, task: 'upscale' },
    capabilities: { ...base.capabilities, system_ram_total: 16_000_000_000 },
    runtime: { ...base.runtime, worker: 'ready', active_job_id: '' },
    media: [],
    jobs: [],
    recipes: [makeRecipe()],
  };
  let mainTab: 'preview' | 'compare' = 'compare';
  let page: 'media' | 'preview' | 'enhance' = 'media';
  let modalDetails: string[] = [];
  let modalConfirm: LaunchIntentsModalConfirm | null = null;
  let handlingLaunchIntents = false;
  let startingRequest = false;
  const modals: Array<{ title: string; message: string }> = [];
  const errors: Array<{ title: string; message: string }> = [];

  const ctxState: LaunchIntentsContext = {
    snapshot,
    settings: structuredClone(snapshot.settings),
    editPrompt: '',
    patchOn: false,
    workLocked: false,
    runnableMedia: [],
    selectedMedia: undefined,
    movingModels: false,
    startingJob: false,
    ffmpegNotice: false,
    modelReady: true,
    hdrModelCompatible: true,
    fixesReady: true,
    interpolationReady: true,
    stepsReady: true,
    ...overrides,
  };

  const host: {
    [K in keyof LaunchIntentsApi]: ReturnType<typeof vi.fn<LaunchIntentsApi[K]>>;
  } = {
    isTauri: vi.fn(() => true),
    takeLaunchIntents: vi.fn(async () => [] as LaunchIntent[]),
    addMedia: vi.fn(async (paths: string[]) => {
      const ids: string[] = [];
      for (const path of paths) {
        const filename = path.split('/').at(-1)!;
        const id = filename.replace(/\.(png|mp4)$/, '');
        if (!ctxState.snapshot.media.some((item) => item.id === id)) {
          ctxState.snapshot.media.push(
            makeMedia({
              id,
              path,
              name: filename,
              kind: filename.endsWith('.mp4') ? 'video' : 'image',
              selected: ctxState.snapshot.media.length === 0,
            }),
          );
        }
        ids.push(id);
      }
      return { ids };
    }),
    addRequestMedia: vi.fn(async (paths: string[]) => (await host.addMedia(paths, false)).ids),
    approveUntrustedLaunchRequest: vi.fn(async () => ['approved-1']),
    dismissUntrustedLaunchRequest: vi.fn(async () => {}),
    selectMedia: vi.fn(async (id: string) => {
      for (const item of ctxState.snapshot.media) {
        item.selected = item.id === id;
      }
      ctxState.selectedMedia = ctxState.snapshot.media.find((item) => item.id === id);
    }),
    saveSettings: vi.fn(async (next: UiSettings) => {
      ctxState.snapshot.settings = structuredClone(next);
      ctxState.settings = ctxState.snapshot.settings;
    }),
  };

  const refresh = vi.fn(async () => {
    ctxState.selectedMedia = ctxState.snapshot.media.find((item) => item.selected);
    ctxState.runnableMedia = [...ctxState.snapshot.media];
  });
  const ensureTaskMatchesSelection = vi.fn();
  const applyPreset = vi.fn((kind: 'quick' | 'best') => {
    ctxState.snapshot.settings = { ...ctxState.snapshot.settings, quality: kind };
    ctxState.settings = ctxState.snapshot.settings;
  });
  const applyRecipe = vi.fn((recipe: Recipe) => {
    ctxState.snapshot.settings = {
      ...ctxState.snapshot.settings,
      task: recipe.task,
      selected_model_id: recipe.model_id,
    };
    ctxState.settings = ctxState.snapshot.settings;
  });
  const updateSettings = vi.fn((patch: Partial<UiSettings>) => {
    ctxState.snapshot.settings = { ...ctxState.snapshot.settings, ...patch };
    ctxState.settings = ctxState.snapshot.settings;
  });
  const showModal = vi.fn((title: string, message: string) => {
    modals.push({ title, message });
    modalDetails = [];
    modalConfirm = null;
  });
  const reportError = vi.fn((title: string, raw: unknown, options?: { message?: string }) => {
    const msg = options?.message ?? (raw instanceof Error ? raw.message : String(raw));
    errors.push({ title, message: msg });
  });
  const start = vi.fn(async () => true);

  const controller = createLaunchIntentsController({
    api: host,
    tick: async () => {},
    getContext: () => ({ ...ctxState }),
    showModal,
    reportError,
    setModalDetails: (details) => {
      modalDetails = details;
    },
    setModalConfirm: (confirm) => {
      modalConfirm = confirm;
    },
    setMainTab: (tab) => {
      mainTab = tab;
    },
    setPage: (nextPage) => {
      page = nextPage;
    },
    setEditPrompt: (value) => {
      ctxState.editPrompt = value;
    },
    setHandlingLaunchIntents: (value) => {
      handlingLaunchIntents = value;
    },
    setStartingRequest: (value) => {
      startingRequest = value;
    },
    refresh,
    ensureTaskMatchesSelection,
    applyPreset,
    applyRecipe,
    updateSettings,
    start,
  });

  return {
    controller,
    host,
    ctxState,
    modals,
    errors,
    refresh,
    ensureTaskMatchesSelection,
    applyPreset,
    applyRecipe,
    updateSettings,
    showModal,
    reportError,
    start,
    getMainTab: () => mainTab,
    getPage: () => page,
    getEditPrompt: () => ctxState.editPrompt,
    getModalDetails: () => modalDetails,
    getModalConfirm: () => modalConfirm,
    getHandling: () => handlingLaunchIntents,
    getStartingRequest: () => startingRequest,
  };
}

describe('createLaunchIntentsController', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('refused intent reports Request not taken inline and adds or starts nothing', async () => {
    const h = createHarness();
    await h.controller.applyLaunchIntent({
      files: ['/tmp/photo.png'],
      preset: null,
      recipe: null,
      auto_start: true,
      refused: 'Output folder /etc is a system folder.',
    });

    expect(h.modals).toEqual([]);
    expect(h.errors).toEqual([
      { title: 'Request not taken', message: 'Output folder /etc is a system folder.' },
    ]);
    expect(h.host.addMedia).not.toHaveBeenCalled();
    expect(h.host.addRequestMedia).not.toHaveBeenCalled();
    expect(h.start).not.toHaveBeenCalled();
  });

  it('untrusted request file with no eligible photos explains without probing or approving', async () => {
    const h = createHarness();
    await h.controller.applyLaunchIntent({
      files: [],
      preset: null,
      recipe: null,
      auto_start: false,
      untrusted_run_file: true,
      untrusted_request_id: null,
      from_request_file: true,
    });

    expect(h.modals).toEqual([]);
    expect(h.errors).toEqual([
      {
        title: 'Request file opened',
        message:
          'This request file does not carry LocalSR’s plugin token, and lists no eligible local photos. Nothing was added or started.',
      },
    ]);
    expect(h.host.approveUntrustedLaunchRequest).not.toHaveBeenCalled();
    expect(h.host.addMedia).not.toHaveBeenCalled();
    expect(h.host.addRequestMedia).not.toHaveBeenCalled();
  });

  it('untrusted request file prompts for consent, dismisses on cancel, and approves on confirm', async () => {
    const h = createHarness();
    const files = ['/tmp/a.png', '/tmp/b.png'];
    await h.controller.applyLaunchIntent({
      files,
      preset: null,
      recipe: null,
      auto_start: false,
      untrusted_run_file: true,
      untrusted_request_id: 'req-42',
      from_request_file: true,
    });

    expect(h.modals).toHaveLength(1);
    expect(h.modals[0].title).toBe('Add photos from external request file?');
    expect(h.modals[0].message).toContain('all 2 paths');
    expect(h.getModalDetails()).toEqual(files);
    const confirm = h.getModalConfirm();
    expect(confirm?.label).toBe('Add photos');
    expect(confirm?.primary).toBe(true);
    expect(h.host.approveUntrustedLaunchRequest).not.toHaveBeenCalled();

    confirm?.cancel?.();
    expect(h.host.dismissUntrustedLaunchRequest).toHaveBeenCalledWith('req-42');

    await confirm?.run();
    expect(h.host.approveUntrustedLaunchRequest).toHaveBeenCalledWith('req-42');
    expect(h.getMainTab()).toBe('preview');
    expect(h.getPage()).toBe('preview');
    expect(h.host.selectMedia).toHaveBeenCalledWith('approved-1');
    expect(h.ensureTaskMatchesSelection).toHaveBeenCalledTimes(1);
    expect(h.start).not.toHaveBeenCalled();
  });

  it('untrusted request confirm respects patchOn, empty approvals, and approval errors', async () => {
    const h = createHarness({ patchOn: true });
    await h.controller.applyLaunchIntent({
      files: ['/tmp/only.png'],
      preset: null,
      recipe: null,
      auto_start: false,
      untrusted_run_file: true,
      untrusted_request_id: 'req-1',
      from_request_file: true,
    });
    const confirm = h.getModalConfirm();
    expect(confirm?.label).toBe('Add photo');

    await confirm?.run();
    expect(h.host.selectMedia).not.toHaveBeenCalled();

    h.host.approveUntrustedLaunchRequest.mockResolvedValueOnce([]);
    await confirm?.run();
    expect(h.errors.at(-1)).toEqual({
      title: 'No photos were added',
      message: 'None of the paths in this request file were eligible local photo files.',
    });

    h.host.approveUntrustedLaunchRequest.mockRejectedValueOnce(new Error('disk full'));
    await confirm?.run();
    expect(h.errors.at(-1)).toEqual({
      title: 'Could not add photos from request file',
      message: 'disk full',
    });
  });

  it('regular open-only launch adds via addMedia, opens preview, selects unless patchOn, and saves settings', async () => {
    const h = createHarness();
    await h.controller.applyLaunchIntent({
      files: ['/tmp/photo.png'],
      preset: null,
      recipe: null,
      auto_start: false,
    });

    expect(h.host.addMedia).toHaveBeenCalledWith(['/tmp/photo.png'], false);
    expect(h.host.addRequestMedia).not.toHaveBeenCalled();
    expect(h.getMainTab()).toBe('preview');
    expect(h.getPage()).toBe('preview');
    expect(h.host.selectMedia).toHaveBeenCalledWith('photo');
    expect(h.ensureTaskMatchesSelection).toHaveBeenCalledTimes(1);
    expect(h.host.saveSettings).toHaveBeenCalledTimes(1);
    expect(h.start).not.toHaveBeenCalled();

    // Open-only while patch square is open keeps the square's photo selected.
    h.ctxState.patchOn = true;
    h.host.selectMedia.mockClear();
    await h.controller.applyLaunchIntent({
      files: ['/tmp/second.png'],
      preset: null,
      recipe: null,
      auto_start: false,
    });
    expect(h.host.selectMedia).not.toHaveBeenCalled();
  });

  it('signed request file uses addRequestMedia and runs launch_id requests with per-request settings and editPrompt', async () => {
    const h = createHarness();
    h.ctxState.snapshot.recipes.push(
      makeRecipe({ id: 'rec-edit', name: 'Remove Dust', task: 'edit', model_id: 'edit-1' }),
    );
    h.ctxState.editPrompt = 'clean scratches';

    await h.controller.applyLaunchIntent({
      files: ['/tmp/first.png'],
      preset: 'quick',
      recipe: null,
      auto_start: true,
      from_request_file: true,
      launch_id: 'L1',
    });
    await vi.waitFor(() => expect(h.start).toHaveBeenCalledTimes(1));

    expect(h.host.addRequestMedia).toHaveBeenCalledWith(['/tmp/first.png'], 'L1');
    expect(h.start).toHaveBeenCalledWith(
      ['first'],
      ['L1'],
      undefined,
      expect.objectContaining({ quality: 'quick' }),
    );

    // Edit recipe request passes its captured editPrompt override.
    h.ctxState.editPrompt = 'remove dust spots';
    await h.controller.applyLaunchIntent({
      files: ['/tmp/second.png'],
      preset: null,
      recipe: 'remove dust',
      auto_start: true,
      from_request_file: true,
      launch_id: 'L2',
    });
    await vi.waitFor(() => expect(h.start).toHaveBeenCalledTimes(2));

    expect(h.applyRecipe).toHaveBeenCalledWith(expect.objectContaining({ id: 'rec-edit' }));
    expect(h.start).toHaveBeenLastCalledWith(
      ['second'],
      ['L2'],
      'remove dust spots',
      expect.objectContaining({ task: 'edit' }),
    );
  });

  it('missing recipe shows modal, clears regular staged auto-start, and preserves queued launch_id requests', async () => {
    vi.useFakeTimers();
    const h = createHarness();

    // Stage a regular auto-start, then receive a regular intent with a missing recipe.
    await h.controller.applyLaunchIntent({
      files: ['/tmp/first.png'],
      preset: null,
      recipe: null,
      auto_start: true,
    });
    expect(h.controller.state.stagedAutoStartIds).toEqual(['first']);

    await h.controller.applyLaunchIntent({
      files: ['/tmp/second.png'],
      preset: null,
      recipe: 'Nonexistent',
      auto_start: true,
    });

    expect(h.errors.at(-1)).toEqual({
      title: 'Recipe not found',
      message: 'No saved recipe named “Nonexistent” exists.',
    });
    expect(h.controller.state.stagedAutoStartIds).toEqual([]);
    expect(h.controller.state.pendingAutoStartIds).toEqual([]);
    await vi.advanceTimersByTimeAsync(500);
    expect(h.start).not.toHaveBeenCalled();

    // A launch_id request with a missing recipe drops only itself, keeping regular staged ids intact.
    await h.controller.applyLaunchIntent({
      files: ['/tmp/third.png'],
      preset: null,
      recipe: null,
      auto_start: true,
    });
    await h.controller.applyLaunchIntent({
      files: ['/tmp/fourth.png'],
      preset: null,
      recipe: 'MissingForLaunch',
      auto_start: true,
      launch_id: 'L-miss',
    });
    expect(h.controller.state.stagedAutoStartIds).toEqual(['third']);
    h.controller.dispose();
  });

  it('debounced regular auto-start coalesces rapid launches, handles empty/mixed media, and cleans up on dispose', async () => {
    vi.useFakeTimers();
    const h = createHarness();

    await h.controller.applyLaunchIntent({
      files: ['/tmp/one.png'],
      preset: null,
      recipe: null,
      auto_start: true,
    });
    await h.controller.applyLaunchIntent({
      files: ['/tmp/two.png'],
      preset: null,
      recipe: null,
      auto_start: true,
    });

    expect(h.updateSettings).toHaveBeenCalledWith({ batch_mode: true });
    expect(h.start).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(300);
    expect(h.start).toHaveBeenCalledTimes(1);
    expect(h.start).toHaveBeenCalledWith(['one', 'two']);

    // Empty candidates -> Nothing to start.
    h.host.addMedia.mockResolvedValueOnce({ ids: [] });
    await h.controller.applyLaunchIntent({
      files: ['/tmp/missing.png'],
      preset: null,
      recipe: null,
      auto_start: true,
    });
    expect(h.errors.at(-1)).toEqual({
      title: 'Nothing to start',
      message: 'The launch request did not contain compatible media.',
    });

    // Mixed image + video in one intent -> Mixed media needs two runs.
    await h.controller.applyLaunchIntent({
      files: ['/tmp/pic.png', '/tmp/clip.mp4'],
      preset: null,
      recipe: null,
      auto_start: true,
    });
    expect(h.errors.at(-1)?.title).toBe('Mixed media needs two runs');

    // Dispose cancels a pending timer before it fires.
    h.start.mockClear();
    await h.controller.applyLaunchIntent({
      files: ['/tmp/late.png'],
      preset: null,
      recipe: null,
      auto_start: true,
    });
    h.controller.dispose();
    await vi.advanceTimersByTimeAsync(500);
    expect(h.start).not.toHaveBeenCalled();
  });

  it('consumeLaunchIntents isolates failures, skips non-Tauri, and drains queued intake after startingRequest', async () => {
    const h = createHarness();
    h.host.isTauri.mockReturnValueOnce(false);
    await h.controller.consumeLaunchIntents();
    expect(h.host.takeLaunchIntents).not.toHaveBeenCalled();

    // Error on first intent does not drop the second intent in the same batch.
    h.host.addMedia.mockRejectedValueOnce(new Error('unsupported file'));
    h.host.takeLaunchIntents
      .mockResolvedValueOnce([
        { files: ['/tmp/bad.xyz'], preset: null, recipe: null, auto_start: true, launch_id: 'L1' },
        { files: ['/tmp/good.png'], preset: null, recipe: null, auto_start: true, launch_id: 'L2' },
      ])
      .mockResolvedValueOnce([]);

    await h.controller.consumeLaunchIntents();
    expect(h.errors[0]).toEqual({
      title: 'Could not open requested media',
      message: 'unsupported file',
    });
    await vi.waitFor(() => expect(h.start).toHaveBeenCalledTimes(1));
    expect(h.start).toHaveBeenCalledWith(['good'], ['L2'], undefined, expect.anything());
    await vi.waitFor(() => {
      expect(h.getHandling()).toBe(false);
      expect(h.getStartingRequest()).toBe(false);
    });

    // Intake arriving during startingRequest is queued and drained even when the first request waits.
    h.host.addRequestMedia.mockImplementationOnce(async () => {
      h.ctxState.snapshot.media.push(makeMedia({ id: 'slow', probe_status: 'pending' }));
      return ['slow'];
    });
    let reentered = false;
    h.updateSettings.mockImplementationOnce((patch) => {
      h.ctxState.snapshot.settings = { ...h.ctxState.snapshot.settings, ...patch };
      h.ctxState.settings = h.ctxState.snapshot.settings;
      if (!reentered) {
        reentered = true;
        void h.controller.consumeLaunchIntents();
      }
    });
    h.host.takeLaunchIntents
      .mockResolvedValueOnce([
        {
          files: ['/tmp/slow.png'],
          preset: 'best',
          recipe: null,
          auto_start: true,
          from_request_file: true,
          launch_id: 'L-wait',
        },
      ])
      .mockResolvedValueOnce([
        {
          files: ['/tmp/next.png'],
          preset: null,
          recipe: null,
          auto_start: false,
          from_request_file: true,
        },
      ])
      .mockResolvedValue([]);

    // Force differing settings so updateSettings runs during maybeAutoStart restore.
    h.ctxState.snapshot.settings = { ...h.ctxState.snapshot.settings, quality: 'quick' };
    await h.controller.consumeLaunchIntents();
    // Mutate snapshot quality before maybeAutoStart runs so restore path fires.
    h.ctxState.snapshot.settings = { ...h.ctxState.snapshot.settings, quality: 'quick' };
    await h.controller.maybeAutoStart();
    await vi.waitFor(() =>
      expect(h.host.addRequestMedia).toHaveBeenCalledWith(['/tmp/next.png'], undefined),
    );
  });
});
