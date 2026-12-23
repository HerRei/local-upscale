import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from './api';
import { demoSnapshot } from './demo';
import { downloadFailureText } from './downloadProgress';
import { resetLocaleForTests, setLocalePreference, translate } from './i18n';
import { createModelDownloads, visibleDownloadFailures } from './modelDownloads';
import type { AppSnapshot, ModelDownloadStatus, WorkerEnvelope } from './types';
import { applyWorkerEnvelope } from './workerEvents';

vi.mock('./api', () => ({
  downloadModel: vi.fn(),
  cancelDownload: vi.fn(),
}));

function deferred() {
  let resolve!: () => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<void>((onResolve, onReject) => {
    resolve = onResolve;
    reject = onReject;
  });
  return { promise, resolve, reject };
}

function fixture() {
  const demo = demoSnapshot();
  const first = {
    ...demo.catalog.models[0],
    model_id: 'first',
    display_name: 'First Model',
    size_bytes: 1_000,
    automated_download_allowed: true,
    terms_acceptance_required: false,
  };
  const second = { ...first, model_id: 'second', display_name: 'Second Model' };
  let snapshot: AppSnapshot = { ...demo, catalog: { ...demo.catalog, models: [first, second] } };
  let active: ModelDownloadStatus[] = [];
  let preparation = {
    preparing: false,
    preparingCancelled: false,
    preparingThen: '',
    preparingTotalBytes: 0,
    preparingPendingIds: [] as string[],
  };
  const terms: Record<string, boolean> = {};
  const refresh = vi.fn(async () => {});
  const reportError = vi.fn();
  const clearStartAfterDownload = vi.fn();
  const controller = createModelDownloads({
    getSnapshot: () => snapshot,
    getDownloadMap: () => new Map(active.map((item) => [item.model_id, item])),
    getActiveDownloads: () => active,
    getActiveDownload: () => active[0]?.model_id ?? '',
    hasAcceptedTerms: (id) => Boolean(terms[id]),
    getPreparation: () => preparation,
    setPreparation: (patch) => (preparation = { ...preparation, ...patch }),
    clearStartAfterDownload,
    refresh,
    reportError,
    attempt: async (_title, run) => {
      await run();
    },
  });
  function worker(type: string, modelId: string, data: WorkerEnvelope['data'] = {}) {
    const message = { type, data: { model_id: modelId, ...data } };
    const hadActiveDownloads = active.length > 0;
    snapshot = applyWorkerEnvelope(snapshot, message);
    controller.handleWorkerDownload(message, hadActiveDownloads);
    active = snapshot.runtime.downloads ?? [];
    controller.downloadRun.observe(active, 1);
  }
  return { controller, first, second, worker, terms, reportError, clearStartAfterDownload };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(api.downloadModel).mockResolvedValue(undefined);
  vi.mocked(api.cancelDownload).mockResolvedValue(undefined);
});

afterEach(resetLocaleForTests);

describe('model downloads controller', () => {
  it('starts different models concurrently and joins duplicate requests', async () => {
    const { controller, first, second } = fixture();
    const a = deferred();
    const b = deferred();
    vi.mocked(api.downloadModel).mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise);

    const one = controller.runDownload(first);
    const joined = controller.runDownload(first);
    const two = controller.runDownload(second);
    expect(api.downloadModel).toHaveBeenCalledTimes(2);
    expect(api.downloadModel).toHaveBeenNthCalledWith(1, first.model_id, false);
    expect(api.downloadModel).toHaveBeenNthCalledWith(2, second.model_id, false);

    b.resolve();
    await two;
    expect(controller.hasInflightDownload(first.model_id)).toBe(true);
    a.resolve();
    await Promise.all([one, joined]);
    expect(controller.hasInflightDownload(first.model_id)).toBe(false);
  });

  it('records request failures and can dismiss their remembered entries independently', async () => {
    const { controller, first, second, worker } = fixture();
    worker('download-started', first.model_id);
    worker('download-started', second.model_id);
    // The first failure can arrive via a worker event while another request is running.
    worker('download-failed', first.model_id, { reason: 'offline', error_message: 'Offline' });
    worker('download-completed', second.model_id);
    vi.mocked(api.downloadModel).mockRejectedValueOnce(new Error('Request failed'));
    await controller.runDownload(second);

    expect(get(controller.downloadErrors)).toEqual({ first: 'Offline', second: 'Request failed' });
    expect(get(controller.downloadFailures).second).toEqual({
      modelId: second.model_id,
      name: 'Second Model',
      reason: 'other',
      done: 0,
      total: 1_000,
      message: 'Request failed',
    });
    expect(get(controller.rememberedFailureIds)).toEqual([second.model_id]);
    controller.dismissDownloadError(second.model_id);
    expect(get(controller.downloadErrors)).toEqual({ first: 'Offline' });
    expect(Object.keys(get(controller.downloadFailures))).toEqual([first.model_id]);
    expect(get(controller.rememberedFailureIds)).toEqual([]);
  });

  it('waits on an external download for Start and reports its failure without sending a request', async () => {
    const { controller, first, worker } = fixture();
    worker('download-started', first.model_id);

    const preparing = controller.downloadModels([first, first], 'Start');
    expect(api.downloadModel).not.toHaveBeenCalled();
    worker('download-failed', first.model_id, { reason: 'server', error_message: 'Try later' });

    await expect(preparing).resolves.toBe(false);
    expect(get(controller.downloadFailures).first.reason).toBe('server');
    expect(get(controller.rememberedFailureIds)).toEqual([first.model_id]);
  });

  it('suppresses an error from a cancelled request and retries with retained consent', async () => {
    const { controller, first, worker, clearStartAfterDownload } = fixture();
    const request = deferred();
    vi.mocked(api.downloadModel).mockReturnValueOnce(request.promise);

    const running = controller.runDownload(first, true);
    await controller.cancelDownloadById(first.model_id);
    worker('download-failed', first.model_id, { error_message: 'Download was interrupted' });
    request.reject(new Error('Download was interrupted'));
    await running;

    expect(api.cancelDownload).toHaveBeenCalledWith(first.model_id);
    expect(clearStartAfterDownload).toHaveBeenCalledWith(first.model_id);
    expect(get(controller.downloadErrors)).toEqual({});
    expect(get(controller.downloadFailures)).toEqual({});
    await controller.retryDownload(first.model_id);
    expect(api.downloadModel).toHaveBeenNthCalledWith(2, first.model_id, true);
  });

  it('cancels every active download even if one cancellation is refused', async () => {
    const { controller, first, second, worker, clearStartAfterDownload } = fixture();
    worker('download-started', first.model_id);
    worker('download-queued', second.model_id);
    const request = deferred();
    vi.mocked(api.cancelDownload)
      .mockRejectedValueOnce(new Error('Already finished'))
      .mockReturnValueOnce(request.promise);

    const cancelling = controller.cancelAllDownloads();
    expect(get(controller.cancellingDownloads)).toBe(true);
    expect(clearStartAfterDownload).toHaveBeenCalledWith();
    expect(api.cancelDownload).toHaveBeenNthCalledWith(1, first.model_id);
    expect(api.cancelDownload).toHaveBeenNthCalledWith(2, second.model_id);
    request.resolve();
    await cancelling;
    expect(get(controller.cancellingDownloads)).toBe(false);
  });

  it('requires terms for a Library download and remembers the terms Start sent per model', async () => {
    const { controller, first, second, terms, reportError } = fixture();
    first.terms_acceptance_required = true;

    await controller.runDownload(first);
    expect(api.downloadModel).not.toHaveBeenCalled();
    expect(reportError).toHaveBeenCalledWith('Review the model terms', '', {
      message: 'Confirm the model-specific licence before downloading.',
    });

    terms.first = true;
    await expect(controller.downloadModels([first, second], 'Start')).resolves.toBe(true);
    expect(get(controller.downloadAcceptedTerms)).toEqual({ first: true, second: false });
    expect(api.downloadModel).toHaveBeenNthCalledWith(1, first.model_id, true);
    expect(api.downloadModel).toHaveBeenNthCalledWith(2, second.model_id, false);
  });

  it('tracks worker progress and keeps partial bytes until a download completes', () => {
    const { controller, first, second, worker } = fixture();
    worker('download-started', first.model_id, { total_bytes: 1_000 });
    worker('download-started', second.model_id, { total_bytes: 1_000 });
    worker('download-progress', first.model_id, {
      progress: 45,
      downloaded_bytes: 450,
      total_bytes: 1_000,
    });
    expect(
      controller.downloadRun.line(
        1,
        (id) => id,
        () => 1_000,
      )?.percent,
    ).toBe(22.5);
    expect(get(controller.keptDownloadBytes)).toEqual({});

    worker('download-failed', first.model_id, {
      downloaded_bytes: '450',
      reason: 'offline',
      error_message: 'Network failed',
    });
    expect(get(controller.keptDownloadBytes)).toEqual({ first: 450 });
    expect(get(controller.downloadFailures).first).toMatchObject({
      reason: 'offline',
      done: 450,
      total: 1_000,
      message: 'Network failed',
    });
    expect(get(controller.downloadErrors)).toEqual({ first: 'Network failed' });

    worker('download-started', first.model_id);
    expect(get(controller.rememberedFailureIds)).toEqual([]);
    expect(get(controller.downloadFailures)).toEqual({});
    worker('download-cancelled', first.model_id, { downloaded_bytes: 700 });
    expect(get(controller.keptDownloadBytes)).toEqual({ first: 700 });
    worker('download-completed', first.model_id);
    expect(get(controller.keptDownloadBytes)).toEqual({});
  });

  it('scopes download failures to the photo and whether the model is still needed', () => {
    const failures = {
      m1: {
        modelId: 'm1',
        name: 'Model 1',
        reason: 'offline' as const,
        done: 0,
        total: 100,
        message: 'offline',
      },
      m2: {
        modelId: 'm2',
        name: 'Model 2',
        reason: 'server' as const,
        done: 0,
        total: 100,
        message: 'server',
      },
    };
    const scopes = {
      m1: { mediaId: 'photo-a', fromLibrary: false },
      m2: { mediaId: 'photo-a', fromLibrary: true },
    };

    // Shown on photo-a while m1 is needed.
    expect(
      visibleDownloadFailures({
        ids: ['m1', 'm2'],
        failures,
        scopes,
        selectedMediaId: 'photo-a',
        neededModelIds: new Set(['m1']),
      }).map((entry) => entry.modelId),
    ).toEqual(['m1', 'm2']);

    // Hidden on photo-b.
    expect(
      visibleDownloadFailures({
        ids: ['m1', 'm2'],
        failures,
        scopes,
        selectedMediaId: 'photo-b',
        neededModelIds: new Set(['m1']),
      }),
    ).toEqual([]);

    // Plan failure m1 hides on photo-a once m1 is no longer needed; library failure m2 remains on photo-a.
    expect(
      visibleDownloadFailures({
        ids: ['m1', 'm2'],
        failures,
        scopes,
        selectedMediaId: 'photo-a',
        neededModelIds: new Set(),
      }).map((entry) => entry.modelId),
    ).toEqual(['m2']);
  });

  it('maps host connection failures to offline and shows interrupted copy in English and German', () => {
    const { controller, first, worker } = fixture();
    const hostEvent = {
      error_message:
        'First Model: download did not complete after connection retries: network error: error sending request',
      reason: 'connection',
      downloaded_bytes: 400_000_000,
      total_bytes: 1_000_000_000,
    };

    worker('download-failed', first.model_id, hostEvent);
    const failure = get(controller.downloadFailures).first;
    expect(failure.reason).toBe('offline');

    const enStatus = downloadFailureText(failure, true);
    expect(enStatus.title).toBe(translate('download.failure.interruptedTitle'));
    expect(enStatus.detail).toContain('kept');
    expect(enStatus.detail).not.toMatch(/download did not complete/i);

    setLocalePreference('de');
    const deStatus = downloadFailureText(failure, true);
    const deLibrary = downloadFailureText(failure, false);
    expect(deStatus.title).toBe(translate('download.failure.interruptedTitle'));
    expect(deStatus.detail).toContain('erhalten');
    expect(deStatus.detail).not.toMatch(/download did not complete/i);
    expect(deLibrary.title).toBe(translate('download.failure.interruptedTitle'));
    expect(deLibrary.detail).toContain('behalten');
  });
});
