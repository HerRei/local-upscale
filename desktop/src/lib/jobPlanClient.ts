import { writable, type Readable } from 'svelte/store';
import { isTauri, planJob, type HostPlanStage, type PlanJobOptions } from './api';
import { available } from './comingSoon';
import { EDIT_LIGHTNING_FEATURE, editSpeedAddon } from './editing';
import { translate } from './i18n';
import { effectiveSettings } from './ownSettings';
import { isRestoreTask, resolvePlan, type PlanStage } from './plan';
import type { AppSnapshot, MediaItem, UiSettings } from './types';

export interface PlanRequestExtras {
  /** Strip `raw_denoise` when the planned photo(s) are not camera RAW. */
  omitRawDenoise?: boolean;
}

/**
 * Resolves the open item's effective Enhance settings for a plan request (W-25), leaving Edit
 * tasks untouched.
 */
export function effectivePlanSettings(
  snapshot: AppSnapshot,
  settings: UiSettings,
  extras?: PlanRequestExtras,
  media?: MediaItem,
): UiSettings {
  const open = media ?? snapshot.media.find((item) => item.selected) ?? snapshot.media[0];
  let resolved = settings.task === 'edit' ? settings : effectiveSettings(settings, open);
  if (
    extras?.omitRawDenoise &&
    resolved.step_stages?.some((stage) => stage.step === 'raw_denoise')
  ) {
    resolved = {
      ...resolved,
      step_stages: resolved.step_stages.filter((stage) => stage.step !== 'raw_denoise'),
    };
  }
  return resolved;
}

export type PlanState =
  | { status: 'loading'; stages: PlanStage[]; first: boolean }
  | { status: 'ready'; stages: PlanStage[] }
  | { status: 'error'; stages: []; message: string };

export type PlanFetcher = (
  snapshot: AppSnapshot,
  settings: UiSettings,
  options: PlanJobOptions,
  extras?: PlanRequestExtras,
) => Promise<PlanStage[]>;

const PLAN_TIMEOUT_MS = 5000;

export function toHostStage(stage: PlanStage): HostPlanStage {
  return {
    kind: stage.kind,
    role: stage.role,
    ...(stage.fix !== undefined ? { fix: stage.fix } : {}),
    ...(stage.remembered !== undefined ? { remembered: stage.remembered } : {}),
    ...(stage.missing !== undefined ? { missing: stage.missing } : {}),
    label: stage.label,
    ...(stage.model ? { model_id: stage.model.model_id } : {}),
    ...(stage.videoModel ? { video_model_id: stage.videoModel.model_id } : {}),
    ...(stage.interpolationModel
      ? { interpolation_model_id: stage.interpolationModel.model_id }
      : {}),
    ...(stage.audioModel ? { audio_model_id: stage.audioModel.model_id } : {}),
    ...(stage.editModel ? { edit_model_id: stage.editModel.model_id } : {}),
    ...(stage.photoModel ? { photo_model_id: stage.photoModel.model_id } : {}),
    ...(stage.downloads?.length
      ? { download_ids: stage.downloads.map((file) => file.model_id) }
      : {}),
    ...(stage.custom !== undefined ? { custom: stage.custom } : {}),
    installed: stage.installed,
    can_download: stage.canDownload,
    needs_file: stage.needsFile,
    size_bytes: stage.sizeBytes,
  };
}

export function hydrateStage(stage: HostPlanStage, snapshot: AppSnapshot): PlanStage {
  const find = <T extends { model_id: string }>(
    list: T[] | undefined,
    id: string,
    kind: string,
  ): T => {
    const found = list?.find((entry) => entry.model_id === id);
    if (!found) throw new Error(`Snapshot is missing ${kind} model "${id}"`);
    return found;
  };

  return {
    kind: stage.kind,
    role: stage.role,
    ...(stage.fix !== undefined ? { fix: stage.fix } : {}),
    ...(stage.remembered !== undefined ? { remembered: stage.remembered } : {}),
    ...(stage.missing !== undefined ? { missing: stage.missing } : {}),
    label: stage.label,
    ...(stage.model_id !== undefined
      ? { model: find(snapshot.catalog.models, stage.model_id, 'catalog') }
      : {}),
    ...(stage.video_model_id !== undefined
      ? { videoModel: find(snapshot.catalog.video_models, stage.video_model_id, 'video') }
      : {}),
    ...(stage.interpolation_model_id !== undefined
      ? {
          interpolationModel: find(
            snapshot.catalog.interpolation_models,
            stage.interpolation_model_id,
            'interpolation',
          ),
        }
      : {}),
    ...(stage.audio_model_id !== undefined
      ? { audioModel: find(snapshot.catalog.audio_models, stage.audio_model_id, 'audio') }
      : {}),
    ...(stage.edit_model_id !== undefined
      ? {
          editModel:
            stage.edit_model_id === '__custom__'
              ? (() => {
                  if (!snapshot.edit.custom_model) {
                    throw new Error('Snapshot is missing custom edit model');
                  }
                  return snapshot.edit.custom_model;
                })()
              : stage.kind === 'edit_addon'
                ? find(snapshot.edit.addons, stage.edit_model_id, 'edit add-on')
                : stage.role === 'step'
                  ? find(snapshot.edit.step_models, stage.edit_model_id, 'step')
                  : find(snapshot.edit.models, stage.edit_model_id, 'edit'),
        }
      : {}),
    ...(stage.photo_model_id !== undefined
      ? { photoModel: find(snapshot.catalog.photo_models, stage.photo_model_id, 'photo') }
      : {}),
    ...(stage.download_ids?.length
      ? {
          downloads: stage.download_ids.map(
            (id) =>
              snapshot.catalog.models.find((model) => model.model_id === id) ??
              find(snapshot.catalog.step_downloads, id, 'step download'),
          ),
        }
      : {}),
    ...(stage.custom !== undefined ? { custom: stage.custom } : {}),
    installed: stage.installed,
    canDownload: stage.can_download,
    needsFile: stage.needs_file,
    sizeBytes: stage.size_bytes,
  };
}

function resolveOptions(snapshot: AppSnapshot, settings: UiSettings, options: PlanJobOptions) {
  const videoId = options.selected_video_model_id ?? settings.selected_video_model_id;
  const selectedVideoModel = available(snapshot.catalog.video_models).find(
    (model) => model.model_id === videoId,
  );
  const editId = options.edit_model_id ?? settings.edit_model_id;
  const editModel =
    editId === '__custom__'
      ? (snapshot.edit.custom_model ?? undefined)
      : available(snapshot.edit.models).find((model) => model.model_id === editId);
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
  return {
    usingTemporalVideo,
    selectedVideoModel,
    editModel,
    editAddon,
    hasAudio: options.has_audio === null ? undefined : options.has_audio,
    maskedSteps: options.masked_steps ?? [],
    sourceSizes: options.source_sizes ?? [],
    features: snapshot.engine?.features ?? [],
    stepModels: snapshot.edit.step_models ?? [],
  };
}

export function planLocally(
  snapshot: AppSnapshot,
  settings: UiSettings,
  options: PlanJobOptions = {},
): HostPlanStage[] {
  return resolvePlan(snapshot, settings, resolveOptions(snapshot, settings, options)).map(
    toHostStage,
  );
}

/** Resolves the local plan stages for a single media item using its own settings when present. */
export function planStagesForMedia(
  snapshot: AppSnapshot,
  sharedSettings: UiSettings,
  media: MediaItem,
  options: PlanJobOptions = {},
  extras?: PlanRequestExtras,
): PlanStage[] {
  const effective = effectivePlanSettings(snapshot, sharedSettings, extras, media);
  return resolvePlan(snapshot, effective, resolveOptions(snapshot, effective, options));
}

export function planKey(
  snapshot: AppSnapshot,
  settings: UiSettings,
  options: PlanJobOptions = {},
  extras?: PlanRequestExtras,
): string {
  const effective = effectivePlanSettings(snapshot, settings, extras);
  const installedIds = (list: { model_id: string; installed: boolean }[] | undefined): string[] =>
    (list ?? []).filter((model) => model.installed).map((model) => model.model_id);
  const sortedSettings = Object.fromEntries(
    Object.keys(effective)
      .sort()
      .map((key) => [key, effective[key as keyof UiSettings]]),
  );
  return JSON.stringify({
    settings: sortedSettings,
    options: {
      using_temporal_video: options.using_temporal_video ?? null,
      selected_video_model_id: options.selected_video_model_id ?? null,
      edit_model_id: options.edit_model_id ?? null,
      has_audio: options.has_audio ?? null,
      masked_steps: options.masked_steps ?? [],
      source_sizes: options.source_sizes ?? [],
    },
    features: snapshot.engine?.features ?? [],
    installed: {
      models: installedIds(snapshot.catalog.models),
      video: installedIds(snapshot.catalog.video_models),
      interpolation: installedIds(snapshot.catalog.interpolation_models),
      audio: installedIds(snapshot.catalog.audio_models),
      photo: installedIds(snapshot.catalog.photo_models),
      stepDownloads: installedIds(snapshot.catalog.step_downloads),
      edit: installedIds(snapshot.edit.models),
      editAddons: installedIds(snapshot.edit.addons),
      stepModels: installedIds(snapshot.edit.step_models),
      quick: (snapshot.engine?.features ?? []).includes(EDIT_LIGHTNING_FEATURE),
      editCustom: snapshot.edit.custom_model
        ? [snapshot.edit.custom_model.installed, snapshot.edit.custom_model.total_size_bytes]
        : null,
    },
    devices: snapshot.capabilities.devices.map((device) => device.id),
  });
}

export async function fetchPlan(
  snapshot: AppSnapshot,
  settings: UiSettings,
  options: PlanJobOptions = {},
  extras?: PlanRequestExtras,
): Promise<PlanStage[]> {
  const effective = effectivePlanSettings(snapshot, settings, extras);
  if (!isTauri()) {
    return resolvePlan(snapshot, effective, resolveOptions(snapshot, effective, options));
  }
  const stages = await planJob(effective, options);
  return stages.map((stage) => hydrateStage(stage, snapshot));
}

export function createPlanClient(fetchStages: PlanFetcher = fetchPlan): {
  state: Readable<PlanState>;
  request(
    snapshot: AppSnapshot,
    settings: UiSettings,
    options?: PlanJobOptions,
    extras?: PlanRequestExtras,
  ): void;
  settled(): Promise<PlanState>;
  retry(): void;
} {
  let current: PlanState = { status: 'loading', stages: [], first: true };
  const store = writable<PlanState>(current);
  const setState = (next: PlanState) => {
    current = next;
    store.set(next);
  };

  interface PendingRequest {
    key: string;
    snapshot: AppSnapshot;
    settings: UiSettings;
    options: PlanJobOptions;
    extras?: PlanRequestExtras;
  }

  let newestKey: string | null = null;
  let settledKey: string | null = null;
  let settledState: PlanState | null = null;
  let lastValidStages: PlanStage[] | null = null;
  let lastRequest: PendingRequest | null = null;
  let queued: PendingRequest | null = null;
  let inflight: PendingRequest | null = null;
  let flushScheduled = false;
  let waiters: ((state: PlanState) => void)[] = [];

  const notifyWaiters = () => {
    if (queued || inflight || flushScheduled) return;
    const pending = waiters;
    waiters = [];
    for (const resolve of pending) resolve(current);
  };

  const scheduleFlush = () => {
    if (flushScheduled || inflight || !queued) return;
    flushScheduled = true;
    queueMicrotask(() => {
      flushScheduled = false;
      void flush();
    });
  };

  async function runRequest(req: PendingRequest): Promise<void> {
    inflight = req;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const stages = await Promise.race([
        req.extras !== undefined
          ? fetchStages(req.snapshot, req.settings, req.options, req.extras)
          : fetchStages(req.snapshot, req.settings, req.options),
        new Promise<never>((_, reject) => {
          timer = setTimeout(() => {
            reject(new Error(translate('startReasons.planTimeout')));
          }, PLAN_TIMEOUT_MS);
        }),
      ]);
      if (req.key === newestKey && !queued) {
        const next: PlanState = { status: 'ready', stages };
        settledKey = req.key;
        settledState = next;
        lastValidStages = stages;
        setState(next);
      }
    } catch (error) {
      if (req.key === newestKey && !queued) {
        const message = error instanceof Error ? error.message : String(error);
        const next: PlanState = { status: 'error', stages: [], message };
        settledKey = req.key;
        settledState = next;
        lastValidStages = null;
        setState(next);
      }
    } finally {
      if (timer !== undefined) clearTimeout(timer);
      inflight = null;
      if (queued) {
        void flush();
      } else {
        notifyWaiters();
      }
    }
  }

  async function flush(): Promise<void> {
    if (inflight || !queued) {
      notifyWaiters();
      return;
    }
    const next = queued;
    queued = null;
    await runRequest(next);
  }

  return {
    state: { subscribe: store.subscribe },
    request(
      snapshot: AppSnapshot,
      settings: UiSettings,
      options: PlanJobOptions = {},
      extras?: PlanRequestExtras,
    ): void {
      const effective = effectivePlanSettings(snapshot, settings, extras);
      const key = planKey(snapshot, effective, options, extras);
      const entry: PendingRequest = { key, snapshot, settings: effective, options, extras };
      lastRequest = entry;
      newestKey = key;
      if (queued && key === queued.key) return;
      if (!inflight && key === settledKey) {
        queued = null;
        if (settledState !== null && current !== settledState) {
          setState(settledState);
        }
        notifyWaiters();
        return;
      }
      if (inflight && key === inflight.key) {
        queued = null;
        return;
      }
      queued = entry;
      setState({
        status: 'loading',
        stages: lastValidStages ?? [],
        first: lastValidStages === null,
      });
      scheduleFlush();
    },
    settled(): Promise<PlanState> {
      if (!queued && !inflight && !flushScheduled) {
        return Promise.resolve(current);
      }
      return new Promise<PlanState>((resolve) => {
        waiters.push(resolve);
      });
    },
    retry(): void {
      if (!lastRequest) return;
      settledKey = null;
      settledState = null;
      newestKey = lastRequest.key;
      queued = lastRequest;
      setState({
        status: 'loading',
        stages: lastValidStages ?? [],
        first: lastValidStages === null,
      });
      if (!inflight) {
        flushScheduled = false;
        void flush();
      }
    },
  };
}
