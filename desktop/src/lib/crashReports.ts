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
    const crash = get(crashReports)[0];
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
    const crash = get(crashReports)[0];
    if (!crash) return;
    try {
      await api.deleteCrashReport(crash.id);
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
