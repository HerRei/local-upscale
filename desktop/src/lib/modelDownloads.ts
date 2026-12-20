import { tick } from 'svelte';
import { get, writable } from 'svelte/store';
import * as api from './api';
import type { DownloadFailure } from './downloadProgress';
import { DownloadRun } from './downloadSummary';
import { translate } from './i18n';
import { findDownloadModel, modelDisplayName, modelDownloadSize } from './modelNames';
import { errorMessageText } from './plainError';
import { withKeptBytes, type StageTarget } from './plan';
import type { AppSnapshot, ModelDownloadStatus, WorkerEnvelope } from './types';

interface PreparationState {
  preparing: boolean;
  preparingCancelled: boolean;
  preparingThen: string;
  preparingTotalBytes: number;
  preparingPendingIds: string[];
}

export interface RememberedFailureScope {
  /** The photo that was open when the failure happened ('' when none was open). */
  mediaId: string;
  /** True when the download was started directly from the Model library. */
  fromLibrary: boolean;
}

/**
 * Download failures that belong to the open photo and are still relevant (W-18 #4).
 * Plan/preview/check failures show only while that photo is open and the model is still needed;
 * library failures show while that photo is open until cleared or completed.
 */
export function visibleDownloadFailures(input: {
  ids: readonly string[];
  failures: Record<string, DownloadFailure>;
  scopes: Record<string, RememberedFailureScope>;
  selectedMediaId: string;
  neededModelIds: ReadonlySet<string>;
}): DownloadFailure[] {
  const result: DownloadFailure[] = [];
  for (const id of input.ids) {
    const failure = input.failures[id];
    if (!failure) continue;
    const scope = input.scopes[id];
    if (scope) {
      if (scope.mediaId !== input.selectedMediaId) continue;
      if (!scope.fromLibrary && !input.neededModelIds.has(id)) continue;
    }
    result.push(failure);
  }
  return result;
}

interface ModelDownloadsOptions {
  getSnapshot: () => AppSnapshot;
  getSelectedMediaId?: () => string;
  getNeededModelIds?: () => ReadonlySet<string>;
  getDownloadMap: () => ReadonlyMap<string, ModelDownloadStatus>;
  getActiveDownloads: () => ModelDownloadStatus[];
  getActiveDownload: () => string;
  hasAcceptedTerms: (modelId: string) => boolean;
  getPreparation: () => Pick<
    PreparationState,
    'preparing' | 'preparingCancelled' | 'preparingPendingIds'
  >;
  setPreparation: (patch: Partial<PreparationState>) => void;
  clearStartAfterDownload: (modelId?: string) => void;
  refresh: () => Promise<void>;
  reportError: (title: string, error: unknown, options?: { message?: string }) => void;
  attempt: (title: string, run: () => Promise<unknown>) => Promise<void>;
}

const FAILURE_REASONS = new Set<DownloadFailure['reason']>([
  'offline',
  'server',
  'damaged',
  'disk_full',
  'folder',
  'other',
]);

function parseFailureReason(raw: unknown): DownloadFailure['reason'] {
  if (raw === 'connection') return 'offline';
  return typeof raw === 'string' && FAILURE_REASONS.has(raw as DownloadFailure['reason'])
    ? (raw as DownloadFailure['reason'])
    : 'other';
}

export function createModelDownloads({
  getSnapshot,
  getSelectedMediaId = () => '',
  getNeededModelIds,
  getDownloadMap,
  getActiveDownloads,
  getActiveDownload,
  hasAcceptedTerms,
  getPreparation,
  setPreparation,
  clearStartAfterDownload,
  refresh,
  reportError,
  attempt,
}: ModelDownloadsOptions) {
  const downloadErrors = writable<Record<string, string>>({});
  const downloadFailures = writable<Record<string, DownloadFailure>>({});
  const rememberedFailureIds = writable<string[]>([]);
  const rememberedFailureScopes = writable<Record<string, RememberedFailureScope>>({});
  const cancellingDownloads = writable(false);
  /** What an interrupted or cancelled download kept per model id, until it completes. */
  const keptDownloadBytes = writable<Record<string, number>>({});
  const downloadAcceptedTerms = writable<Record<string, boolean>>({});
  const cancelledDownloads = new Set<string>();
  const libraryDownloads = new Set<string>();
  const inflightDownloads = new Map<string, Promise<void>>();
  const downloadWaiters = new Map<string, Array<() => void>>();
  const downloadRun = new DownloadRun();
  let preparingIds: string[] = [];

  function rememberAcceptedTerms(modelId: string, accepted: boolean): void {
    downloadAcceptedTerms.update((terms) => {
      terms[modelId] = accepted;
      return terms;
    });
  }

  function clearDownloadError(modelId: string): void {
    const errors = get(downloadErrors);
    if (modelId in errors) {
      const nextErrors = { ...errors };
      delete nextErrors[modelId];
      downloadErrors.set(nextErrors);
    }
    const failures = get(downloadFailures);
    if (modelId in failures) {
      const nextFailures = { ...failures };
      delete nextFailures[modelId];
      downloadFailures.set(nextFailures);
    }
  }

  function dismissDownloadError(modelId: string): void {
    clearDownloadError(modelId);
    const ids = get(rememberedFailureIds);
    if (ids.includes(modelId)) rememberedFailureIds.set(ids.filter((id) => id !== modelId));
    rememberedFailureScopes.update((scopes) => {
      if (!(modelId in scopes)) return scopes;
      const next = { ...scopes };
      delete next[modelId];
      return next;
    });
  }

  function clearRememberedFailures(): void {
    rememberedFailureIds.set([]);
    rememberedFailureScopes.set({});
  }

  function rememberFailure(modelId: string, fromLibrary = false): void {
    const ids = get(rememberedFailureIds);
    if (!ids.includes(modelId)) rememberedFailureIds.set([...ids, modelId]);
    const mediaId = getSelectedMediaId();
    const notPlanScoped =
      fromLibrary ||
      libraryDownloads.has(modelId) ||
      (getNeededModelIds !== undefined && !getNeededModelIds().has(modelId));
    rememberedFailureScopes.update((scopes) => ({
      ...scopes,
      [modelId]: {
        mediaId,
        fromLibrary: notPlanScoped,
      },
    }));
  }

  function recordDownloadFailure(modelId: string, error: unknown, fromLibrary = false): void {
    const message = errorMessageText(error);
    const failures = get(downloadFailures);
    if (!(modelId in failures)) {
      const snapshot = getSnapshot();
      downloadFailures.set({
        ...failures,
        [modelId]: {
          modelId,
          name: modelDisplayName(snapshot, modelId),
          reason: 'other',
          done: 0,
          total: modelDownloadSize(snapshot, modelId),
          message,
        },
      });
    }
    rememberFailure(modelId, fromLibrary);
  }

  function settleDownloadWaiters(modelId: string): void {
    const waiters = downloadWaiters.get(modelId);
    if (!waiters) return;
    downloadWaiters.delete(modelId);
    for (const wake of waiters) wake();
  }

  function waitForExternalDownload(modelId: string): Promise<void> {
    if (!getDownloadMap().has(modelId)) return Promise.resolve();
    return new Promise<void>((resolve) => {
      const list = downloadWaiters.get(modelId) ?? [];
      list.push(resolve);
      downloadWaiters.set(modelId, list);
    });
  }

  function hasInflightDownload(modelId: string): boolean {
    return inflightDownloads.has(modelId);
  }

  function beginBenchmarkDownload(modelId: string): Promise<void> {
    const request = api.downloadModel(modelId, false);
    inflightDownloads.set(modelId, request);
    return request;
  }

  function forgetInflightDownload(modelId: string, request: Promise<void> | undefined): void {
    if (request && inflightDownloads.get(modelId) === request) inflightDownloads.delete(modelId);
  }

  function finishPreparingModel(modelId: string): void {
    setPreparation({
      preparingPendingIds: getPreparation().preparingPendingIds.filter((id) => id !== modelId),
    });
  }

  async function downloadModels(
    models: (StageTarget | undefined)[],
    thenText: string,
  ): Promise<boolean> {
    const uniqueTargets = new Map<string, StageTarget>();
    for (const model of models) {
      if (model && !model.installed && model.automated_download_allowed) {
        uniqueTargets.set(model.model_id, model);
      }
    }
    const targets = [...uniqueTargets.values()];
    if (!targets.length) return true;
    preparingIds = targets.map((model) => model.model_id);
    setPreparation({
      preparing: true,
      preparingCancelled: false,
      preparingThen: thenText,
      preparingTotalBytes: targets.reduce((sum, model) => {
        const size = 'size_bytes' in model ? model.size_bytes : model.total_size_bytes;
        return sum + (size || 0);
      }, 0),
      preparingPendingIds: [...preparingIds],
    });
    clearRememberedFailures();
    let results: PromiseSettledResult<void>[] = [];
    try {
      results = await Promise.allSettled(
        targets.map(async (model) => {
          const existing = inflightDownloads.get(model.model_id);
          if (existing) {
            try {
              await existing;
              return;
            } finally {
              finishPreparingModel(model.model_id);
            }
          }
          if (getDownloadMap().has(model.model_id)) {
            try {
              await waitForExternalDownload(model.model_id);
              const error = get(downloadErrors)[model.model_id];
              if (error) throw new Error(error);
              return;
            } finally {
              finishPreparingModel(model.model_id);
            }
          }
          dismissDownloadError(model.model_id);
          cancelledDownloads.delete(model.model_id);
          let requestPromise: Promise<void> | undefined;
          try {
            const accepted = hasAcceptedTerms(model.model_id);
            rememberAcceptedTerms(model.model_id, accepted);
            requestPromise = (async () => {
              await api.downloadModel(model.model_id, accepted);
              await refresh();
              await tick();
            })();
            inflightDownloads.set(model.model_id, requestPromise);
            await requestPromise;
          } catch (error) {
            const message = errorMessageText(error);
            const modelCancelled = cancelledDownloads.delete(model.model_id);
            const wasCancelled =
              getPreparation().preparingCancelled ||
              modelCancelled ||
              message.includes('download cancelled');
            if (!wasCancelled) {
              downloadErrors.update((errors) => ({ ...errors, [model.model_id]: message }));
              recordDownloadFailure(model.model_id, error);
            }
            throw error;
          } finally {
            forgetInflightDownload(model.model_id, requestPromise);
            finishPreparingModel(model.model_id);
          }
        }),
      );
    } finally {
      preparingIds = [];
      setPreparation({
        preparing: false,
        preparingThen: '',
        preparingTotalBytes: 0,
        preparingPendingIds: [],
      });
    }
    const ok =
      !getPreparation().preparingCancelled &&
      results.every((result) => result.status === 'fulfilled');
    await refresh();
    return ok;
  }

  /** Stop the downloads Start began; nothing starts afterwards. */
  async function cancelPreparation(): Promise<void> {
    setPreparation({ preparingCancelled: true });
    const remaining = new Set(
      preparingIds.length ? preparingIds : getActiveDownloads().map((item) => item.model_id),
    );
    for (const id of remaining) {
      inflightDownloads.delete(id);
      cancelledDownloads.add(id);
    }
    // The host registers a download a moment after Start asks for it.
    for (
      let attempt = 0;
      attempt < 30 && getPreparation().preparing && remaining.size > 0;
      attempt += 1
    ) {
      await Promise.all(
        [...remaining].map(async (modelId) => {
          if (
            !getPreparation().preparingPendingIds.includes(modelId) &&
            !getDownloadMap().has(modelId)
          ) {
            remaining.delete(modelId);
            return;
          }
          try {
            await api.cancelDownload(modelId);
            remaining.delete(modelId);
          } catch {
            // Not registered yet; try again shortly.
          }
        }),
      );
      if (remaining.size === 0 || !getPreparation().preparing) return;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }

  async function cancelDownloadById(modelId: string): Promise<void> {
    clearStartAfterDownload(modelId);
    inflightDownloads.delete(modelId);
    cancelledDownloads.add(modelId);
    await attempt(translate('download.summary.cancelErrorTitle'), () =>
      api.cancelDownload(modelId),
    );
  }

  async function cancelAllDownloads(): Promise<void> {
    const ids = getActiveDownloads().map((item) => item.model_id);
    if (!ids.length) return;
    clearStartAfterDownload();
    cancellingDownloads.set(true);
    for (const id of ids) {
      inflightDownloads.delete(id);
      cancelledDownloads.add(id);
    }
    await Promise.allSettled(ids.map((id) => api.cancelDownload(id)));
    cancellingDownloads.set(false);
  }

  async function runDownload(
    target: StageTarget | undefined,
    accepted?: boolean,
    options?: { fromLibrary?: boolean },
  ): Promise<void> {
    if (!target) return;
    const fromLibrary = Boolean(options?.fromLibrary);
    const existing = inflightDownloads.get(target.model_id);
    if (existing) {
      try {
        await existing;
      } catch {
        /* handled by the request that started it */
      }
      return;
    }
    if (getDownloadMap().has(target.model_id)) {
      await waitForExternalDownload(target.model_id);
      return;
    }
    accepted ??= hasAcceptedTerms(target.model_id);
    if (target.terms_acceptance_required && !accepted) {
      reportError(translate('download.summary.reviewTermsTitle'), '', {
        message: translate('download.summary.reviewTermsBody'),
      });
      return;
    }
    if (target.automated_download_allowed) {
      rememberAcceptedTerms(target.model_id, accepted);
    }
    dismissDownloadError(target.model_id);
    if (!getActiveDownload()) {
      clearRememberedFailures();
    }
    cancelledDownloads.delete(target.model_id);
    if (fromLibrary) libraryDownloads.add(target.model_id);
    else libraryDownloads.delete(target.model_id);
    let requestPromise: Promise<void> | undefined;
    try {
      if (!target.automated_download_allowed) {
        const sourcePath = await api.chooseCustomModel();
        if (!sourcePath) return;
        await api.importCatalogModel(target.model_id, sourcePath, accepted);
        await refresh();
      } else {
        requestPromise = (async () => {
          await api.downloadModel(target.model_id, accepted);
          await refresh();
          await tick();
        })();
        inflightDownloads.set(target.model_id, requestPromise);
        await requestPromise;
      }
    } catch (error) {
      const message = errorMessageText(error);
      const wasCancelled =
        cancelledDownloads.delete(target.model_id) || message.includes('download cancelled');
      if (wasCancelled) {
        await refresh();
        return;
      }
      downloadErrors.update((errors) => ({ ...errors, [target.model_id]: message }));
      if (!target.automated_download_allowed) {
        reportError(translate('download.summary.importFailedTitle'), error);
        return;
      }
      recordDownloadFailure(target.model_id, error, fromLibrary);
    } finally {
      libraryDownloads.delete(target.model_id);
      forgetInflightDownload(target.model_id, requestPromise);
    }
  }

  async function retryDownload(modelId: string): Promise<void> {
    const target = findDownloadModel(getSnapshot(), modelId);
    if (!target || !target.automated_download_allowed) return;
    await runDownload(target, get(downloadAcceptedTerms)[modelId] ?? hasAcceptedTerms(modelId));
  }

  function handleWorkerDownload(message: WorkerEnvelope, hadActiveDownloads: boolean): void {
    if (
      message.type === 'download-queued' ||
      message.type === 'download-started' ||
      message.type === 'download-completed' ||
      message.type === 'download-cancelled'
    ) {
      const id = String(message.data.model_id ?? '');
      if (message.type === 'download-queued' || message.type === 'download-started') {
        if (!hadActiveDownloads) {
          clearRememberedFailures();
        } else if (id) {
          rememberedFailureIds.update((ids) => ids.filter((item) => item !== id));
        }
        if (id) cancelledDownloads.delete(id);
      } else if (message.type === 'download-completed' && id) {
        libraryDownloads.delete(id);
        downloadRun.completed(id);
        settleDownloadWaiters(id);
      } else if (message.type === 'download-cancelled' && id) {
        libraryDownloads.delete(id);
        cancelledDownloads.delete(id);
        clearStartAfterDownload(id);
        downloadRun.dropped(id);
        settleDownloadWaiters(id);
      }
      if (id && (message.type === 'download-completed' || message.type === 'download-cancelled')) {
        keptDownloadBytes.update((bytes) =>
          withKeptBytes(bytes, id, message.data.downloaded_bytes),
        );
      }
      if (id) clearDownloadError(id);
    } else if (message.type === 'download-failed') {
      const id = String(message.data.model_id ?? '');
      if (id) settleDownloadWaiters(id);
      if (id && !cancelledDownloads.has(id)) {
        downloadRun.dropped(id);
        keptDownloadBytes.update((bytes) =>
          withKeptBytes(bytes, id, message.data.downloaded_bytes),
        );
        const errorMessage = String(
          message.data.error_message ?? translate('download.summary.failedFallback'),
        );
        const snapshot = getSnapshot();
        downloadErrors.update((errors) => ({ ...errors, [id]: errorMessage }));
        downloadFailures.update((failures) => ({
          ...failures,
          [id]: {
            modelId: id,
            name: modelDisplayName(snapshot, id),
            reason: parseFailureReason(message.data.reason),
            done: Number(message.data.downloaded_bytes ?? 0) || 0,
            total: Number(message.data.total_bytes ?? 0) || modelDownloadSize(snapshot, id),
            message: errorMessage,
          },
        }));
        rememberFailure(id, libraryDownloads.has(id));
        libraryDownloads.delete(id);
      }
    }
  }

  return {
    downloadErrors,
    downloadFailures,
    rememberedFailureIds,
    rememberedFailureScopes,
    cancellingDownloads,
    keptDownloadBytes,
    downloadAcceptedTerms,
    downloadWaiters: downloadWaiters as ReadonlyMap<string, Array<() => void>>,
    downloadRun,
    clearRememberedFailures,
    settleDownloadWaiters,
    dismissDownloadError,
    downloadModels,
    cancelPreparation,
    runDownload,
    retryDownload,
    cancelDownloadById,
    cancelAllDownloads,
    handleWorkerDownload,
    hasInflightDownload,
    beginBenchmarkDownload,
    forgetInflightDownload,
  };
}
