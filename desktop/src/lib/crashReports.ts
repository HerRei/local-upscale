import { get, writable, type Writable } from 'svelte/store';
import * as defaultApi from './api';
import type { StoredCrashReport } from './api';
import { translate } from './i18n';
import { plainError } from './plainError';
import { crashTitle, redactDiagnostics, reportUrl } from './report';
import type { AppSnapshot } from './types';

export interface CrashReportsApi {
  diagnosticSummary: () => Promise<string>;
  listCrashReports: () => Promise<StoredCrashReport[]>;
  deleteCrashReport: (id: string) => Promise<void>;
  deleteAllCrashReports: () => Promise<void>;
  openBugReport: (url: string) => Promise<void>;
}

// The engine's own sentence for a memory kill (worker.rs EngineCrash::Memory). The window
// said "Out of memory" when it happened, and LocalSR itself kept running.
const ENGINE_MEMORY_REASON = 'ran out of memory';

/** The stored reports the "LocalSR quit unexpectedly" notice is about (GUI test R2 B2-07). */
export function noticeCrashes(reports: readonly StoredCrashReport[]): StoredCrashReport[] {
  return reports.filter(
    (crash) =>
      !(
        crash.report.source === 'engine' &&
        String(crash.report.message ?? '').startsWith(ENGINE_MEMORY_REASON)
      ),
  );
}

function sameKind(a: StoredCrashReport, b: StoredCrashReport): boolean {
  return a.report.source === b.report.source && a.report.message === b.report.message;
}

interface CrashReportsOptions {
  api?: CrashReportsApi;
  reportError: (title: string, error: unknown) => void;
  closeModal: () => void;
}

export function createCrashReports({
  api = defaultApi,
  reportError,
  closeModal,
}: CrashReportsOptions): {
  crashReports: Writable<StoredCrashReport[]>;
  crashNotice: Writable<boolean>;
  reportOpen: Writable<boolean>;
  reportLoading: Writable<boolean>;
  reportMessage: Writable<string>;
  reportDiagnostics: Writable<string>;
  reportIncludeDiagnostics: Writable<boolean>;
  reportHappened: Writable<string>;
  reviewedCrash: Writable<StoredCrashReport | null>;
  showReport: () => Promise<void>;
  refreshCrashReports: () => Promise<void>;
  closeReport: () => void;
  reviewCrash: () => void;
  discardCrash: () => Promise<void>;
  removeAllCrashes: () => Promise<void>;
  openReport: (appVersion: string, build?: AppSnapshot['build']) => Promise<void>;
} {
  const reportOpen = writable(false);
  const reportDiagnostics = writable('');
  const reportLoading = writable(false);
  const reportIncludeDiagnostics = writable(true);
  const reportHappened = writable('');
  const reportMessage = writable('');
  const crashReports = writable<StoredCrashReport[]>([]);
  const crashNotice = writable(false);
  const reviewedCrash = writable<StoredCrashReport | null>(null);
  let requestGeneration = 0;

  async function showReport(): Promise<void> {
    const generation = ++requestGeneration;
    closeModal();
    reviewedCrash.set(null);
    reportOpen.set(true);
    reportIncludeDiagnostics.set(true);
    reportHappened.set('');
    reportMessage.set('');
    reportDiagnostics.set('');
    reportLoading.set(true);
    try {
      const summary = await api.diagnosticSummary();
      if (generation !== requestGeneration) return;
      reportDiagnostics.set(redactDiagnostics(summary));
    } catch (error) {
      if (generation !== requestGeneration) return;
      reportDiagnostics.set('');
      reportMessage.set(plainError(error).message);
    } finally {
      if (generation === requestGeneration) {
        reportLoading.set(false);
      }
    }
  }

  async function refreshCrashReports(): Promise<void> {
    crashReports.set(await api.listCrashReports());
  }

  function closeReport(): void {
    requestGeneration += 1;
    reportOpen.set(false);
    reportLoading.set(false);
    reviewedCrash.set(null);
  }

  function reviewCrash(): void {
    const crash = noticeCrashes(get(crashReports))[0];
    if (!crash) return;
    requestGeneration += 1;
    closeModal();
    crashNotice.set(false);
    reviewedCrash.set(crash);
    reportOpen.set(true);
    reportIncludeDiagnostics.set(true);
    reportHappened.set(crashTitle(crash));
    reportDiagnostics.set(redactDiagnostics(JSON.stringify(crash.report, null, 2)));
    reportMessage.set('');
    reportLoading.set(false);
  }

  async function discardCrash(): Promise<void> {
    const crash = noticeCrashes(get(crashReports))[0];
    if (!crash) return;
    try {
      // One choice for the kind: the same crash written on several runs would otherwise
      // bring the notice back on each of the next starts.
      for (const same of get(crashReports).filter((other) => sameKind(other, crash))) {
        await api.deleteCrashReport(same.id);
      }
      await refreshCrashReports();
      crashNotice.set(false);
    } catch (error) {
      reportError(translate('report.error.couldNotDeleteOne'), error);
    }
  }

  async function removeAllCrashes(): Promise<void> {
    try {
      await api.deleteAllCrashReports();
      await refreshCrashReports();
      crashNotice.set(false);
    } catch (error) {
      reportError(translate('report.error.couldNotDeleteAll'), error);
    }
  }

  async function openReport(appVersion: string, build?: AppSnapshot['build']): Promise<void> {
    const generation = requestGeneration;
    const reviewed = get(reviewedCrash);
    try {
      const diagnostics = get(reportDiagnostics);
      let platform = '';
      try {
        const parsed = JSON.parse(diagnostics);
        const value = parsed.platform ?? parsed.os;
        platform =
          value === 'macos'
            ? 'macOS'
            : value === 'windows'
              ? 'Windows'
              : value === 'linux'
                ? 'Linux'
                : '';
      } catch {
        /* No diagnostic platform available. */
      }
      const happened = get(reportHappened);
      const title = reviewed
        ? happened.startsWith('Crash:')
          ? happened
          : crashTitle(reviewed)
        : '';
      let body = get(reportIncludeDiagnostics) ? diagnostics : '';
      let url = reportUrl(happened, appVersion, platform, body, title, build);
      if (url.length > 7000 && body) {
        await navigator.clipboard.writeText(body);
        if (generation !== requestGeneration) return;
        body = translate('report.diagnosticsCopied');
        reportMessage.set(body);
        url = reportUrl(happened, appVersion, platform, body, title, build);
      }
      await api.openBugReport(url);
      if (reviewed) {
        await api.deleteCrashReport(reviewed.id);
        await refreshCrashReports();
        if (generation === requestGeneration && get(reviewedCrash)?.id === reviewed.id) {
          reviewedCrash.set(null);
          reportOpen.set(false);
        }
      }
    } catch (error) {
      if (generation === requestGeneration) {
        reportMessage.set(plainError(error).message);
      }
    }
  }

  return {
    crashReports,
    crashNotice,
    reportOpen,
    reportLoading,
    reportMessage,
    reportDiagnostics,
    reportIncludeDiagnostics,
    reportHappened,
    reviewedCrash,
    showReport,
    refreshCrashReports,
    closeReport,
    reviewCrash,
    discardCrash,
    removeAllCrashes,
    openReport,
  };
}
