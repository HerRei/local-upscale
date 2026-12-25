import { get } from 'svelte/store';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { StoredCrashReport } from './api';
import { createCrashReports, noticeCrashes, type CrashReportsApi } from './crashReports';

const sampleCrash = (overrides: Partial<StoredCrashReport['report']> = {}): StoredCrashReport => ({
  id: 'crash-1',
  report: {
    os: 'macos',
    message: 'Engine crashed at /Users/alice/Pictures/holiday.png',
    exit: 'signal: 11',
    ...overrides,
  },
});

function makeApi(overrides: Partial<CrashReportsApi> = {}): CrashReportsApi {
  return {
    diagnosticSummary: vi.fn(async () => JSON.stringify({ platform: 'linux', info: 'ok' })),
    listCrashReports: vi.fn(async () => []),
    deleteCrashReport: vi.fn(async () => undefined),
    deleteAllCrashReports: vi.fn(async () => undefined),
    openBugReport: vi.fn(async () => undefined),
    ...overrides,
  };
}

describe('createCrashReports', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('refreshes stored crash reports from the host api', async () => {
    const first = sampleCrash();
    const api = makeApi({
      listCrashReports: vi.fn(async () => [first]),
    });
    const controller = createCrashReports({
      api,
      reportError: vi.fn(),
      closeModal: vi.fn(),
    });

    expect(get(controller.crashReports)).toEqual([]);
    await controller.refreshCrashReports();
    expect(api.listCrashReports).toHaveBeenCalledTimes(1);
    expect(get(controller.crashReports)).toEqual([first]);
  });

  it('opens the report dialog, tracks loading, redacts diagnostics, and closes cleanly', async () => {
    let resolveSummary!: (value: string) => void;
    const api = makeApi({
      diagnosticSummary: vi.fn(
        () =>
          new Promise<string>((resolve) => {
            resolveSummary = resolve;
          }),
      ),
    });
    const closeModal = vi.fn();
    const controller = createCrashReports({
      api,
      reportError: vi.fn(),
      closeModal,
    });
    controller.reportHappened.set('stale note');
    controller.reportMessage.set('stale error');
    controller.reportIncludeDiagnostics.set(false);
    controller.reviewedCrash.set(sampleCrash());

    const pending = controller.showReport();
    expect(closeModal).toHaveBeenCalledTimes(1);
    expect(get(controller.reviewedCrash)).toBeNull();
    expect(get(controller.reportOpen)).toBe(true);
    expect(get(controller.reportIncludeDiagnostics)).toBe(true);
    expect(get(controller.reportHappened)).toBe('');
    expect(get(controller.reportMessage)).toBe('');
    expect(get(controller.reportDiagnostics)).toBe('');
    expect(get(controller.reportLoading)).toBe(true);

    resolveSummary(JSON.stringify({ platform: 'linux', file: '/home/alice/private.jpg' }));
    await pending;

    expect(get(controller.reportLoading)).toBe(false);
    expect(get(controller.reportDiagnostics)).not.toContain('alice');
    expect(get(controller.reportDiagnostics)).toContain('~/<path>');
    expect(get(controller.reportMessage)).toBe('');

    controller.closeReport();
    expect(get(controller.reportOpen)).toBe(false);
    expect(get(controller.reviewedCrash)).toBeNull();
  });

  it('records the error and clears loading when diagnosticSummary fails', async () => {
    const api = makeApi({
      diagnosticSummary: vi.fn(async () => {
        throw new Error('host refused diagnostics');
      }),
    });
    const controller = createCrashReports({
      api,
      reportError: vi.fn(),
      closeModal: vi.fn(),
    });

    await controller.showReport();

    expect(get(controller.reportOpen)).toBe(true);
    expect(get(controller.reportLoading)).toBe(false);
    expect(get(controller.reportDiagnostics)).toBe('');
    expect(get(controller.reportMessage)).toBe('host refused diagnostics');
  });

  it('reviews the newest stored crash with redacted summary and JSON body, and no-ops when empty', async () => {
    const crash = sampleCrash();
    const api = makeApi({
      listCrashReports: vi.fn(async () => [crash]),
    });
    const closeModal = vi.fn();
    const controller = createCrashReports({
      api,
      reportError: vi.fn(),
      closeModal,
    });

    controller.reviewCrash();
    expect(closeModal).not.toHaveBeenCalled();
    expect(get(controller.reportOpen)).toBe(false);

    await controller.refreshCrashReports();
    controller.crashNotice.set(true);
    controller.reportIncludeDiagnostics.set(false);
    controller.reportMessage.set('old');
    controller.reportLoading.set(true);

    controller.reviewCrash();

    expect(closeModal).toHaveBeenCalledTimes(1);
    expect(get(controller.crashNotice)).toBe(false);
    expect(get(controller.reviewedCrash)).toEqual(crash);
    expect(get(controller.reportOpen)).toBe(true);
    expect(get(controller.reportIncludeDiagnostics)).toBe(true);
    expect(get(controller.reportHappened)).toBe('Crash: Engine crashed at ~/<path>');
    expect(get(controller.reportDiagnostics)).not.toContain('alice');
    expect(get(controller.reportDiagnostics)).toContain('~/<path>');
    expect(get(controller.reportMessage)).toBe('');
    expect(get(controller.reportLoading)).toBe(false);
  });

  it('discards the newest crash and refreshes, or reports errors via reportError', async () => {
    const crash = sampleCrash();
    const listCrashReports = vi
      .fn<() => Promise<StoredCrashReport[]>>()
      .mockResolvedValueOnce([crash])
      .mockResolvedValueOnce([]);
    const deleteCrashReport = vi.fn(async () => undefined);
    const reportError = vi.fn();
    const controller = createCrashReports({
      api: makeApi({ listCrashReports, deleteCrashReport }),
      reportError,
      closeModal: vi.fn(),
    });

    await controller.discardCrash();
    expect(deleteCrashReport).not.toHaveBeenCalled();

    await controller.refreshCrashReports();
    controller.crashNotice.set(true);

    await controller.discardCrash();
    expect(deleteCrashReport).toHaveBeenCalledWith(crash.id);
    expect(get(controller.crashReports)).toEqual([]);
    expect(get(controller.crashNotice)).toBe(false);
    expect(reportError).not.toHaveBeenCalled();

    const lockErr = new Error('disk locked');
    const failingController = createCrashReports({
      api: makeApi({
        listCrashReports: vi.fn(async () => [crash]),
        deleteCrashReport: vi.fn(async () => {
          throw lockErr;
        }),
      }),
      reportError,
      closeModal: vi.fn(),
    });
    await failingController.refreshCrashReports();
    failingController.crashNotice.set(true);

    await failingController.discardCrash();
    expect(reportError).toHaveBeenCalledWith('Could not delete report', lockErr);
    expect(get(failingController.crashNotice)).toBe(true);
  });

  it('removes all crashes and refreshes, or reports errors via reportError', async () => {
    const deleteAllCrashReports = vi.fn(async () => undefined);
    const listCrashReports = vi
      .fn<() => Promise<StoredCrashReport[]>>()
      .mockResolvedValueOnce([sampleCrash()])
      .mockResolvedValueOnce([]);
    const reportError = vi.fn();
    const controller = createCrashReports({
      api: makeApi({ listCrashReports, deleteAllCrashReports }),
      reportError,
      closeModal: vi.fn(),
    });

    await controller.refreshCrashReports();
    controller.crashNotice.set(true);

    await controller.removeAllCrashes();
    expect(deleteAllCrashReports).toHaveBeenCalledTimes(1);
    expect(get(controller.crashReports)).toEqual([]);
    expect(get(controller.crashNotice)).toBe(false);

    const permErr = new Error('permission denied');
    const failingController = createCrashReports({
      api: makeApi({
        deleteAllCrashReports: vi.fn(async () => {
          throw permErr;
        }),
      }),
      reportError,
      closeModal: vi.fn(),
    });
    await failingController.removeAllCrashes();
    expect(reportError).toHaveBeenCalledWith('Could not delete reports', permErr);
  });

  it('opens a bug report URL with optional diagnostics and deletes a reviewed crash afterwards', async () => {
    const crash = sampleCrash({ os: 'windows', message: 'Worker exited' });
    const listCrashReports = vi
      .fn<() => Promise<StoredCrashReport[]>>()
      .mockResolvedValueOnce([crash])
      .mockResolvedValueOnce([]);
    const deleteCrashReport = vi.fn(async () => undefined);
    const openBugReport = vi.fn<(url: string) => Promise<void>>(async () => undefined);
    const controller = createCrashReports({
      api: makeApi({ listCrashReports, deleteCrashReport, openBugReport }),
      reportError: vi.fn(),
      closeModal: vi.fn(),
    });

    await controller.refreshCrashReports();
    controller.reviewCrash();
    controller.reportHappened.set('Custom note without Crash prefix');
    controller.reportIncludeDiagnostics.set(false);

    await controller.openReport('0.8.0-beta');

    expect(openBugReport).toHaveBeenCalledTimes(1);
    const url = new URL(openBugReport.mock.calls[0][0]);
    expect(url.searchParams.get('version')).toBe('0.8.0-beta');
    expect(url.searchParams.get('operating-system')).toBe('Windows');
    expect(url.searchParams.get('title')).toBe('Crash: Worker exited');
    expect(url.searchParams.get('what-happened')).toBe('Custom note without Crash prefix');
    expect(url.searchParams.has('hardware')).toBe(false);

    expect(deleteCrashReport).toHaveBeenCalledWith(crash.id);
    expect(get(controller.crashReports)).toEqual([]);
    expect(get(controller.reviewedCrash)).toBeNull();
    expect(get(controller.reportOpen)).toBe(false);
  });

  it('copies oversized diagnostics to clipboard and records errors from openBugReport', async () => {
    const openBugReport = vi.fn<(url: string) => Promise<void>>(async () => undefined);
    const api = makeApi({
      diagnosticSummary: vi.fn(async () =>
        JSON.stringify({ platform: 'linux', detail: 'detail '.repeat(1600) }),
      ),
      openBugReport,
    });
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    const controller = createCrashReports({
      api,
      reportError: vi.fn(),
      closeModal: vi.fn(),
    });

    await controller.showReport();
    await controller.openReport('0.8.0-beta');

    expect(writeText).toHaveBeenCalledTimes(1);
    expect(get(controller.reportMessage)).toBe(
      'Diagnostics were copied to your clipboard; paste them here.',
    );
    const url = new URL(openBugReport.mock.calls[0][0]);
    expect(url.searchParams.get('operating-system')).toBe('Linux');
    expect(url.searchParams.get('hardware')).toBe(
      'Diagnostics were copied to your clipboard; paste them here.',
    );

    openBugReport.mockRejectedValueOnce(new Error('browser launch failed'));
    await controller.openReport('0.8.0-beta');
    expect(get(controller.reportMessage)).toBe('browser launch failed');
  });

  it('keeps an edited Crash: title, maps macOS platform, and handles non-JSON diagnostics', async () => {
    const crash = sampleCrash({ os: 'macos', message: 'Worker exited' });
    const openBugReport = vi.fn<(url: string) => Promise<void>>(async () => undefined);
    const controller = createCrashReports({
      api: makeApi({
        listCrashReports: vi.fn(async () => [crash]),
        openBugReport,
      }),
      reportError: vi.fn(),
      closeModal: vi.fn(),
    });

    await controller.refreshCrashReports();
    controller.reviewCrash();
    controller.reportHappened.set('Crash: Custom summary');

    await controller.openReport('0.8.0-beta');
    const macUrl = new URL(openBugReport.mock.calls[0][0]);
    expect(macUrl.searchParams.get('operating-system')).toBe('macOS');
    expect(macUrl.searchParams.get('title')).toBe('Crash: Custom summary');

    controller.reportDiagnostics.set('plain text diagnostics');
    controller.reportIncludeDiagnostics.set(true);
    await controller.openReport('0.8.0-beta');
    const plainUrl = new URL(openBugReport.mock.calls[1][0]);
    expect(plainUrl.searchParams.get('operating-system')).toBe('');
    expect(plainUrl.searchParams.get('hardware')).toBe('plain text diagnostics');
  });

  it('ignores stale diagnosticSummary resolution, rejection, and finally after close, review, or newer show', async () => {
    const crash = sampleCrash({ message: 'GPU worker segfault', exit: 'signal: 11' });
    let resolveFirst!: (value: string) => void;
    let rejectSecond!: (reason?: unknown) => void;
    let resolveThird!: (value: string) => void;
    let resolveFourth!: (value: string) => void;
    const diagnosticSummary = vi
      .fn<() => Promise<string>>()
      .mockImplementationOnce(
        () =>
          new Promise<string>((resolve) => {
            resolveFirst = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<string>((_resolve, reject) => {
            rejectSecond = reject;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<string>((resolve) => {
            resolveThird = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<string>((resolve) => {
            resolveFourth = resolve;
          }),
      );

    const controller = createCrashReports({
      api: makeApi({
        diagnosticSummary,
        listCrashReports: vi.fn(async () => [crash]),
      }),
      reportError: vi.fn(),
      closeModal: vi.fn(),
    });
    await controller.refreshCrashReports();

    // 1. Delayed general diagnostics resolve after close + reviewCrash
    const firstShow = controller.showReport();
    expect(get(controller.reportLoading)).toBe(true);
    controller.closeReport();
    controller.reviewCrash();
    const crashDiagnostics = get(controller.reportDiagnostics);
    expect(crashDiagnostics).toContain('GPU worker segfault');

    resolveFirst(JSON.stringify({ platform: 'linux', info: 'stale general summary' }));
    await firstShow;

    expect(get(controller.reviewedCrash)).toEqual(crash);
    expect(get(controller.reportDiagnostics)).toBe(crashDiagnostics);
    expect(get(controller.reportDiagnostics)).not.toContain('stale general summary');
    expect(get(controller.reportMessage)).toBe('');
    expect(get(controller.reportLoading)).toBe(false);

    // 2. Delayed general diagnostics reject after close + reviewCrash
    const secondShow = controller.showReport();
    controller.closeReport();
    expect(get(controller.reportLoading)).toBe(false);
    controller.reviewCrash();

    rejectSecond(new Error('stale diagnostics failure'));
    await secondShow;

    expect(get(controller.reviewedCrash)).toEqual(crash);
    expect(get(controller.reportDiagnostics)).toBe(crashDiagnostics);
    expect(get(controller.reportMessage)).toBe('');
    expect(get(controller.reportLoading)).toBe(false);

    // 3. Stale showReport finally does not clear loading for a newer showReport
    const thirdShow = controller.showReport();
    const fourthShow = controller.showReport();
    expect(get(controller.reportLoading)).toBe(true);

    resolveThird(JSON.stringify({ platform: 'linux', info: 'older summary' }));
    await thirdShow;

    expect(get(controller.reportLoading)).toBe(true);
    expect(get(controller.reportDiagnostics)).toBe('');

    resolveFourth(JSON.stringify({ platform: 'linux', info: 'latest summary' }));
    await fourthShow;

    expect(get(controller.reportLoading)).toBe(false);
    expect(get(controller.reportDiagnostics)).toContain('latest summary');
  });

  it('deletes only the opened crash and never deletes or closes a newly selected review', async () => {
    const firstCrash: StoredCrashReport = {
      id: 'crash-1',
      report: { os: 'macos', message: 'First crash', exit: 'signal: 11' },
    };
    const secondCrash: StoredCrashReport = {
      id: 'crash-2',
      report: { os: 'macos', message: 'Second crash', exit: 'signal: 6' },
    };

    let resolveOpenFirst!: () => void;
    let resolveOpenGeneral!: () => void;
    let rejectOpenStale!: (reason?: unknown) => void;
    const openBugReport = vi
      .fn<(url: string) => Promise<void>>()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            resolveOpenFirst = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            resolveOpenGeneral = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<void>((_resolve, reject) => {
            rejectOpenStale = reject;
          }),
      );
    const deleteCrashReport = vi.fn(async () => undefined);
    const listCrashReports = vi
      .fn<() => Promise<StoredCrashReport[]>>()
      .mockResolvedValueOnce([firstCrash, secondCrash])
      .mockResolvedValue([secondCrash]);

    const controller = createCrashReports({
      api: makeApi({ openBugReport, deleteCrashReport, listCrashReports }),
      reportError: vi.fn(),
      closeModal: vi.fn(),
    });

    // 1. Switch from crash-1 to crash-2 while opening crash-1's report
    await controller.refreshCrashReports();
    controller.reviewCrash();
    expect(get(controller.reviewedCrash)).toEqual(firstCrash);

    const openFirst = controller.openReport('0.8.0-beta');
    controller.crashReports.set([secondCrash]);
    controller.reviewCrash();
    expect(get(controller.reviewedCrash)).toEqual(secondCrash);

    resolveOpenFirst();
    await openFirst;

    expect(deleteCrashReport).toHaveBeenCalledTimes(1);
    expect(deleteCrashReport).toHaveBeenCalledWith('crash-1');
    expect(deleteCrashReport).not.toHaveBeenCalledWith('crash-2');
    expect(get(controller.reviewedCrash)).toEqual(secondCrash);
    expect(get(controller.reportOpen)).toBe(true);
    expect(get(controller.reportDiagnostics)).toContain('Second crash');

    // 2. Switch from a general report to crash-2 while opening the general report
    await controller.showReport();
    const openGeneral = controller.openReport('0.8.0-beta');
    controller.closeReport();
    controller.crashReports.set([secondCrash]);
    controller.reviewCrash();

    resolveOpenGeneral();
    await openGeneral;

    expect(deleteCrashReport).toHaveBeenCalledTimes(1);
    expect(get(controller.reviewedCrash)).toEqual(secondCrash);
    expect(get(controller.reportOpen)).toBe(true);

    // 3. Stale openBugReport rejection does not overwrite the newer review's message
    controller.crashReports.set([firstCrash]);
    controller.reviewCrash();
    const openStale = controller.openReport('0.8.0-beta');
    controller.crashReports.set([secondCrash]);
    controller.reviewCrash();

    rejectOpenStale(new Error('stale browser launch error'));
    await openStale;

    expect(deleteCrashReport).toHaveBeenCalledTimes(1);
    expect(get(controller.reportMessage)).toBe('');
    expect(get(controller.reviewedCrash)).toEqual(secondCrash);
    expect(get(controller.reportOpen)).toBe(true);
  });
});

describe('the start notice (GUI test R2 B2-07)', () => {
  const engineOom = (id: string): StoredCrashReport => ({
    id,
    report: {
      os: 'linux',
      source: 'engine',
      message: 'ran out of memory, try Safe memory or a smaller tile',
      exit: 'signal: 9 (SIGKILL)',
    },
  });
  const frontend = (id: string): StoredCrashReport => ({
    id,
    report: { os: 'linux', source: 'frontend', message: 'TypeError: x is undefined' },
  });

  it('leaves out engine memory kills: the window said Out of memory when they happened', () => {
    expect(noticeCrashes([engineOom('a'), engineOom('b')])).toEqual([]);
    expect(noticeCrashes([engineOom('a'), frontend('c')]).map((crash) => crash.id)).toEqual(['c']);
  });

  it('Delete report deletes every report of that kind at once', async () => {
    let stored = [frontend('f1'), engineOom('a'), frontend('f2'), sampleCrash()];
    const api = makeApi({
      listCrashReports: vi.fn(async () => stored),
      deleteCrashReport: vi.fn(async (id: string) => {
        stored = stored.filter((crash) => crash.id !== id);
      }),
    });
    const controller = createCrashReports({ api, reportError: vi.fn(), closeModal: vi.fn() });
    await controller.refreshCrashReports();
    await controller.discardCrash();
    expect(stored.map((crash) => crash.id)).toEqual(['a', 'crash-1']);
    expect(noticeCrashes(get(controller.crashReports)).map((crash) => crash.id)).toEqual([
      'crash-1',
    ]);
  });

  it('reviews the first report the notice is about', async () => {
    const api = makeApi({ listCrashReports: vi.fn(async () => [engineOom('a'), frontend('f1')]) });
    const controller = createCrashReports({ api, reportError: vi.fn(), closeModal: vi.fn() });
    await controller.refreshCrashReports();
    controller.reviewCrash();
    expect(get(controller.reviewedCrash)?.id).toBe('f1');
  });
});
