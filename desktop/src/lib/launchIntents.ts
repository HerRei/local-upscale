import { tick as svelteTick } from 'svelte';
import * as defaultApi from './api';
import { toLowerCaseLocale } from './i18n/format';
import type { AppSnapshot, LaunchIntent, MediaItem, Recipe, UiSettings } from './types';

export type AutoStartVerdict = 'wait' | 'missing' | 'drop' | 'ready';

interface AutoStartNotice {
  title: string;
  message: string;
}

interface AutoStartVerdictResult {
  verdict: AutoStartVerdict;
  notice?: AutoStartNotice;
}

export interface AutoStartVerdictInput {
  ids: readonly string[];
  snapshot: Pick<AppSnapshot, 'capabilities' | 'media' | 'runtime' | 'settings'>;
  task: UiSettings['task'];
  ffmpegNotice: boolean;
  modelReady: boolean;
  hdrModelCompatible: boolean;
  fixesReady: boolean;
  interpolationReady: boolean;
  stepsReady: boolean;
}

/**
 * Whether `ids` can start now: `wait` (not yet), `missing` (not all in the list), `drop` (they
 * cannot start; `notice` holds the modal text when one should be shown) or `ready`.
 */
export function autoStartVerdict({
  ids,
  snapshot,
  task,
  ffmpegNotice,
  modelReady,
  hdrModelCompatible,
  fixesReady,
  interpolationReady,
  stepsReady,
}: AutoStartVerdictInput): AutoStartVerdictResult {
  if (
    snapshot.capabilities.system_ram_total === 0 &&
    !snapshot.capabilities.devices.some((device) => device.id === snapshot.settings.device_id)
  )
    return { verdict: 'wait' };
  const media = snapshot.media.filter((item) => ids.includes(item.id));
  if (media.length !== ids.length) return { verdict: 'missing' };
  if (media.some((item) => item.probe_status === 'pending')) return { verdict: 'wait' };
  if (media.some((item) => item.probe_status === 'failed')) {
    return ffmpegNotice
      ? { verdict: 'drop' }
      : {
          verdict: 'drop',
          notice: {
            title: 'Could not inspect requested media',
            message: 'At least one file could not be read, so automatic processing was cancelled.',
          },
        };
  }
  if (new Set(media.map((item) => item.kind)).size > 1) {
    return {
      verdict: 'drop',
      notice: {
        title: 'Mixed media needs two runs',
        message:
          'Images and videos use different tasks. They remain in the media list; choose one type and start it from LocalSR.',
      },
    };
  }
  if (media.some((item) => (task === 'video') !== (item.kind === 'video'))) {
    return {
      verdict: 'drop',
      notice: {
        title: 'Task does not match the requested media',
        message:
          'The files remain in LocalSR. Choose a compatible task or recipe, then start them manually.',
      },
    };
  }
  const ready =
    media.every((item) => item.probe_status === 'ready') &&
    snapshot.runtime.worker === 'ready' &&
    !snapshot.runtime.active_job_id &&
    Boolean(task) &&
    modelReady &&
    hdrModelCompatible &&
    fixesReady &&
    interpolationReady &&
    stepsReady;
  return { verdict: ready ? 'ready' : 'wait' };
}

// Requests from request files (`LaunchIntent.launch_id`) start one by one, each with its own
// media, settings, and edit prompt so one request never runs with another's choices and only
// its own start uses the output folders it asked for.
interface PendingLaunchRequest {
  mediaIds: string[];
  launchId: string;
  settings: UiSettings;
  editPrompt: string;
}

interface LaunchIntentsState {
  autoStartTimer: ReturnType<typeof setTimeout> | undefined;
  pendingAutoStartIds: string[];
  stagedAutoStartIds: string[];
  pendingRequests: PendingLaunchRequest[];
  startingRequest: boolean;
  handlingLaunchIntents: boolean;
  queuedLaunchIntake: boolean;
}

export interface LaunchIntentsModalConfirm {
  label: string;
  run: () => Promise<void>;
  cancel?: () => void;
  primary?: boolean;
}

export interface LaunchIntentsApi {
  isTauri: () => boolean;
  takeLaunchIntents: () => Promise<LaunchIntent[]>;
  addMedia: (paths: string[], replace: boolean) => Promise<string[]>;
  addRequestMedia: (paths: string[], launchId?: string) => Promise<string[]>;
  approveUntrustedLaunchRequest: (requestId: string) => Promise<string[]>;
  dismissUntrustedLaunchRequest: (requestId: string) => Promise<void>;
  selectMedia: (id: string) => Promise<void>;
  saveSettings: (settings: UiSettings) => Promise<void>;
}

export interface LaunchIntentsContext {
  snapshot: AppSnapshot;
  settings: UiSettings;
  editPrompt: string;
  patchOn: boolean;
  workLocked: boolean;
  runnableMedia: MediaItem[];
  selectedMedia: MediaItem | undefined;
  movingModels: boolean;
  startingJob: boolean;
  ffmpegNotice: boolean;
  modelReady: boolean;
  hdrModelCompatible: boolean;
  fixesReady: boolean;
  interpolationReady: boolean;
  stepsReady: boolean;
}

interface LaunchIntentsDeps {
  api?: LaunchIntentsApi;
  tick?: () => Promise<void>;
  autoStartDelayMs?: number;
  getContext: () => LaunchIntentsContext;
  /** Used strictly for the untrusted request file approval decision dialog. */
  showModal: (title: string, message: string) => void;
  /** Routes errors and non-decision notices to Level 2 inline alerts. */
  reportError: (title: string, error: unknown, options?: { message?: string }) => void;
  setModalDetails: (details: string[]) => void;
  setModalConfirm: (confirm: LaunchIntentsModalConfirm | null) => void;
  setMainTab: (tab: 'preview' | 'compare') => void;
  setPage: (page: 'media' | 'preview' | 'enhance') => void;
  setEditPrompt: (value: string) => void;
  setHandlingLaunchIntents?: (handling: boolean) => void;
  setStartingRequest?: (starting: boolean) => void;
  refresh: () => Promise<void>;
  ensureTaskMatchesSelection: () => void;
  applyPreset: (kind: 'quick' | 'best') => void;
  applyRecipe: (recipe: Recipe) => void;
  updateSettings: (patch: Partial<UiSettings>) => void;
  start: (
    mediaIds?: string[],
    launchIds?: string[],
    editPromptOverride?: string,
    expectedSettings?: UiSettings,
  ) => Promise<boolean>;
}

interface LaunchIntentsController {
  readonly state: Readonly<LaunchIntentsState>;
  consumeLaunchIntents: () => Promise<void>;
  applyLaunchIntent: (intent: LaunchIntent) => Promise<void>;
  maybeAutoStart: () => Promise<void>;
  dispose: () => void;
}

/**
 * Coordinates incoming OS/plugin launch intents and automatic queue starts.
 * Owns the intake/auto-start state bundle and writes back into App state via callbacks.
 */
export function createLaunchIntentsController(deps: LaunchIntentsDeps): LaunchIntentsController {
  const host = deps.api ?? defaultApi;
  const waitTick = deps.tick ?? svelteTick;
  const autoStartDelayMs = deps.autoStartDelayMs ?? 300;

  const state: LaunchIntentsState = {
    autoStartTimer: undefined,
    pendingAutoStartIds: [],
    stagedAutoStartIds: [],
    pendingRequests: [],
    startingRequest: false,
    handlingLaunchIntents: false,
    queuedLaunchIntake: false,
  };

  function setHandling(next: boolean): void {
    state.handlingLaunchIntents = next;
    deps.setHandlingLaunchIntents?.(next);
  }

  function setStartingRequest(next: boolean): void {
    state.startingRequest = next;
    deps.setStartingRequest?.(next);
  }

  function continueWithoutAutoStart(): void {
    state.pendingAutoStartIds = [];
    state.stagedAutoStartIds = [];
    if (state.autoStartTimer) clearTimeout(state.autoStartTimer);
    state.autoStartTimer = undefined;
  }

  function dispose(): void {
    if (state.autoStartTimer) clearTimeout(state.autoStartTimer);
    state.autoStartTimer = undefined;
  }

  function checkAutoStart(ids: string[]): AutoStartVerdict {
    const ctx = deps.getContext();
    const { verdict, notice } = autoStartVerdict({
      ids,
      snapshot: ctx.snapshot,
      task: ctx.settings.task,
      ffmpegNotice: ctx.ffmpegNotice,
      modelReady: ctx.modelReady,
      hdrModelCompatible: ctx.hdrModelCompatible,
      fixesReady: ctx.fixesReady,
      interpolationReady: ctx.interpolationReady,
      stepsReady: ctx.stepsReady,
    });
    if (notice) deps.reportError(notice.title, '', { message: notice.message });
    return verdict;
  }

  async function consumeLaunchIntents(): Promise<void> {
    if (!host.isTauri()) return;
    if (state.handlingLaunchIntents || state.startingRequest) {
      state.queuedLaunchIntake = true;
      return;
    }
    setHandling(true);
    try {
      while (!state.startingRequest) {
        state.queuedLaunchIntake = false;
        const intents = await host.takeLaunchIntents();
        if (!intents.length) break;
        // Each request on its own: one that fails does not drop the others.
        for (const intent of intents) {
          try {
            await applyLaunchIntent(intent);
          } catch (error) {
            deps.reportError('Could not open requested media', error);
          }
        }
      }
    } catch (error) {
      deps.reportError('Could not open requested media', error);
    } finally {
      setHandling(false);
      if (state.queuedLaunchIntake && !state.startingRequest) {
        state.queuedLaunchIntake = false;
        void consumeLaunchIntents();
      } else if (state.pendingRequests.length || state.pendingAutoStartIds.length) {
        void maybeAutoStart();
      }
    }
  }

  async function applyLaunchIntent(intent: LaunchIntent): Promise<void> {
    if (intent.refused) {
      deps.reportError('Request not taken', '', { message: intent.refused });
      return;
    }
    if (intent.untrusted_run_file) {
      const requestId = intent.untrusted_request_id;
      if (!requestId || !intent.files.length) {
        deps.reportError('Request file opened', '', {
          message:
            'This request file does not carry LocalSR’s plugin token, and lists no eligible local photos. Nothing was added or started.',
        });
        return;
      }
      deps.showModal(
        'Add photos from external request file?',
        `This request file does not carry LocalSR’s plugin token. Nothing has been opened or started, and any output folder or progress file in it was ignored.\n\nOnly approve if you expect LocalSR to read all ${intent.files.length} path${intent.files.length === 1 ? '' : 's'} listed below:`,
      );
      deps.setModalDetails([...intent.files]);
      deps.setModalConfirm({
        label: intent.files.length === 1 ? 'Add photo' : 'Add photos',
        primary: true,
        cancel: () => {
          void host.dismissUntrustedLaunchRequest(requestId).catch(() => {});
        },
        run: async () => {
          try {
            const approvedIds = await host.approveUntrustedLaunchRequest(requestId);
            deps.setMainTab('preview');
            deps.setPage('preview');
            await deps.refresh();
            if (approvedIds.length) {
              try {
                // The square keeps the photo it shows.
                if (!deps.getContext().patchOn) {
                  await host.selectMedia(approvedIds[0]);
                  await deps.refresh();
                }
              } catch {
                // The photos were added; the list shows them.
              }
              if (!deps.getContext().workLocked) deps.ensureTaskMatchesSelection();
            } else {
              deps.reportError('No photos were added', '', {
                message: 'None of the paths in this request file were eligible local photo files.',
              });
            }
          } catch (error) {
            deps.reportError('Could not add photos from request file', error);
          }
        },
      });
      return;
    }
    const previousIds = new Set(deps.getContext().snapshot.media.map((media) => media.id));
    // The host names the items it added or found for the request's files: their paths in the
    // list are canonical and need not be spelled as the request spelled them.
    let addedIds: string[] = [];
    if (intent.files.length) {
      // A signed request file's files go through the host's photos-only, launch-bound path.
      addedIds = intent.from_request_file
        ? await host.addRequestMedia(intent.files, intent.launch_id ?? undefined)
        : await host.addMedia(intent.files, false);
      deps.setMainTab('preview');
      deps.setPage('preview');
      await deps.refresh();
    }
    const afterAdd = deps.getContext();
    const added = afterAdd.snapshot.media.filter((media) => !previousIds.has(media.id));
    const requested = intent.files.length
      ? afterAdd.snapshot.media.filter((media) => addedIds.includes(media.id))
      : added;
    // A photo that is only opened stays in the list while a square is open: the square keeps the
    // photo it shows. A launch that starts its files has them run, which ends the square anyway.
    if (requested.length && !(afterAdd.patchOn && !intent.auto_start)) {
      await host.selectMedia(requested[0].id);
      await deps.refresh();
    }

    // Native/file-manager launches must reconcile persisted task state even
    // when the caller did not provide a preset. Otherwise a newly opened
    // photo could leave the disabled Video card selected (and vice versa).
    if (!deps.getContext().workLocked || intent.preset || intent.recipe) {
      deps.ensureTaskMatchesSelection();
      await waitTick();
      if (intent.preset) deps.applyPreset(intent.preset);
      if (intent.recipe) {
        const matched = deps
          .getContext()
          .snapshot.recipes.find(
            (recipe) => toLowerCaseLocale(recipe.name) === toLowerCaseLocale(intent.recipe ?? ''),
          );
        if (!matched) {
          deps.reportError('Recipe not found', '', {
            message: `No saved recipe named “${intent.recipe}” exists.`,
          });
          // A request file's own start is dropped; other requests keep theirs.
          if (!intent.launch_id) continueWithoutAutoStart();
          return;
        }
        deps.applyRecipe(matched);
      }
      await host.saveSettings(deps.getContext().snapshot.settings);
    }

    if (!intent.auto_start) return;
    // A request whose files could not be added starts nothing, never what is selected now.
    const beforeAutoStart = deps.getContext();
    const candidates = intent.files.length
      ? requested
      : beforeAutoStart.settings.batch_mode
        ? beforeAutoStart.runnableMedia
        : beforeAutoStart.selectedMedia
          ? [beforeAutoStart.selectedMedia]
          : [];
    if (!candidates.length) {
      deps.reportError('Nothing to start', '', {
        message: 'The launch request did not contain compatible media.',
      });
      return;
    }
    if (new Set(candidates.map((media) => media.kind)).size > 1) {
      deps.reportError('Mixed media needs two runs', '', {
        message:
          'Images and videos use different tasks. They were added safely; choose one media type and start it from LocalSR.',
      });
      return;
    }
    if (candidates.length > 1 && !beforeAutoStart.workLocked) {
      deps.updateSettings({ batch_mode: true });
      await waitTick();
      await host.saveSettings(deps.getContext().snapshot.settings);
    }
    if (intent.launch_id) {
      const latest = deps.getContext();
      state.pendingRequests = [
        ...state.pendingRequests,
        {
          mediaIds: candidates.map((media) => media.id),
          launchId: intent.launch_id,
          settings: structuredClone(latest.snapshot.settings),
          editPrompt: latest.editPrompt,
        },
      ];
      void maybeAutoStart();
      return;
    }
    state.stagedAutoStartIds = Array.from(
      new Set([...state.stagedAutoStartIds, ...candidates.map((media) => media.id)]),
    );
    if (state.stagedAutoStartIds.length > 1 && !deps.getContext().settings.batch_mode) {
      deps.updateSettings({ batch_mode: true });
    }
    if (state.autoStartTimer) clearTimeout(state.autoStartTimer);
    // File managers may forward a multi-selection as several rapid launches.
    // Debouncing collects them into one native queue transaction.
    state.autoStartTimer = setTimeout(() => {
      state.autoStartTimer = undefined;
      state.pendingAutoStartIds = [
        ...new Set([...state.pendingAutoStartIds, ...state.stagedAutoStartIds]),
      ];
      state.stagedAutoStartIds = [];
      void maybeAutoStart();
    }, autoStartDelayMs);
  }

  async function maybeAutoStart(): Promise<void> {
    await waitTick();
    if (deps.getContext().movingModels || state.handlingLaunchIntents || state.startingRequest) {
      return;
    }
    if (state.pendingAutoStartIds.length) {
      const verdict = checkAutoStart(state.pendingAutoStartIds);
      if (verdict === 'drop') state.pendingAutoStartIds = [];
      if (verdict !== 'ready') return;
      const mediaIds = [...state.pendingAutoStartIds];
      state.pendingAutoStartIds = [];
      await deps.start(mediaIds);
      return;
    }
    if (!state.pendingRequests.length) return;
    // Lock settings and incoming launch intake for the entire restore -> verdict -> start
    // transition so no concurrent launch or UI edit can swap settings mid-start.
    const request = state.pendingRequests[0];
    const before = deps.getContext();
    const busyWithOtherWork =
      before.startingJob ||
      before.movingModels ||
      Boolean(before.snapshot.runtime.active_job_id) ||
      before.snapshot.jobs.some((job) => job.status === 'queued' || job.status === 'starting');
    if (
      JSON.stringify(before.snapshot.settings) !== JSON.stringify(request.settings) &&
      busyWithOtherWork
    ) {
      return;
    }
    setStartingRequest(true);
    let shouldReenterAutoStart = false;
    try {
      let restored = false;
      const current = deps.getContext();
      if (JSON.stringify(current.snapshot.settings) !== JSON.stringify(request.settings)) {
        deps.updateSettings(request.settings);
        restored = true;
      }
      if (request.settings.task === 'edit' && current.editPrompt !== request.editPrompt) {
        deps.setEditPrompt(request.editPrompt);
        restored = true;
      }
      if (restored) await waitTick();
      const verdict = checkAutoStart(request.mediaIds);
      if (verdict === 'wait') return;
      state.pendingRequests = state.pendingRequests.slice(1);
      shouldReenterAutoStart = true;
      if (verdict === 'ready') {
        await deps.start(
          request.mediaIds,
          [request.launchId],
          request.settings.task === 'edit' ? request.editPrompt : undefined,
          request.settings,
        );
      }
    } finally {
      setStartingRequest(false);
      if (state.queuedLaunchIntake) {
        state.queuedLaunchIntake = false;
        void consumeLaunchIntents();
      } else if (shouldReenterAutoStart) {
        void maybeAutoStart();
        void consumeLaunchIntents();
      }
    }
  }

  return {
    state,
    consumeLaunchIntents,
    applyLaunchIntent,
    maybeAutoStart,
    dispose,
  };
}
