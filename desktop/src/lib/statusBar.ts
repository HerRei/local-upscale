import type { ActionError } from './actionError';
import type { DownloadLine } from './downloadSummary';
import { formatEta, type etaView } from './eta-display';
import { translate, type Translator } from './i18n';
import type { SectionPhase } from './videoSection';
import type { PendingDownloads } from './plan';
import type { TrashErrorState } from './trashOutputs';
import type { Estimate, MediaItem, ModelDownloadStatus, RuntimeStatus, UiSettings } from './types';

export interface StatusBarView {
  runtime: RuntimeStatus;
  settings: UiSettings;
  booting: boolean;
  cancelling: boolean;
  /** One file is stopping while others stay queued. */
  stoppingOne?: boolean;
  saving: boolean;
  savingShown: boolean;
  optimisticRun: boolean;
  optimisticRunCount: number;
  startingEngine: boolean;
  showJobProgress: boolean;
  showProgressNumbers: boolean;
  selectedIsSaving: boolean;
  activeStepTitle: string;
  downloadStatus: DownloadLine | null;
  preparing: boolean;
  downloadFailureLine: {
    modelId: string;
    title: string;
    detail: string;
    tooltip: string;
    inPlan: boolean;
  } | null;
  effectiveStatusTitle: string;
  /** End-of-queue summary (`14 done · 2 cancelled · 9 min`) until selection, edit, or next start (W-26). */
  queueEndSummary?: string;
  /** Under the end summary: the failed photo of the run and why (A2-14); '' when none failed. */
  queueEndFailure?: string;
  queuedCount: number;
  activityDetail: string;
  downloadedNote: string;
  visibleStoppedNote: string;
  idleSummary: string;
  runningStatusDetail: string;
  effectiveStatusDetail: string;
  downloadDetailText: string;
  folderScanNote: string;
  resumedQueueNote: string;
  addNote: string;
  /** Short 3 s status announcement for scope drop (W-24) and panel Undo/Redo (W-09). */
  panelNote?: string;
  /** Files left out when Start ran (`1 photo is skipped: …`, W-26). */
  skippedStartNote?: string;
  skippedUnreadableNote: string;
  allBlockedNote: string;
  savedCopyNote: string;
  trashNote?: string;
  trashError?: TrashErrorState | null;
  actionError?: ActionError | null;
  trashName?: string;
  canTrashResult?: boolean;
  trashingResult?: boolean;
  trashResultDisabledReason?: string;
  hardwareNote: string;
  hardwareHint: { text: string; downloads: boolean } | null;
  queueEta: ReturnType<typeof etaView>['timing'];
  nextQueueEstimate: Estimate | null | undefined;
  shownEta: Pick<ReturnType<typeof etaView>, 'current' | 'queue' | 'next'>;
  livePreviewWarning: string;
  retryingEngine: boolean;
  resultActionsVisible: boolean;
  resultOpenerError?: unknown;
  selectedOutputName: string;
  resultActions: { reveal: string; open: string };
  canSaveResultAs: boolean;
  savingResultCopy: boolean;
  queueStuck: boolean;
  addLabel: { pair: boolean; rest?: string };
  addSingleDisabled: boolean;
  addSingleTitle: string;
  canAddMore: boolean;
  addMoreTitle: string;
  canCancelSelectedImage: boolean;
  cancellingImage: boolean;
  selectedIsRunning: boolean;
  selectedMedia: MediaItem | undefined;
  inflightJobCount: number;
  preparingCancelled: boolean;
  activeDownloads: readonly ModelDownloadStatus[];
  preparingPendingIds: readonly string[];
  cancellingDownloads: boolean;
  squareOffered: boolean;
  sectionOffer: boolean;
  sectionOn: boolean;
  sectionState: SectionPhase;
  anyPreviewOn: boolean;
  patchOn?: boolean;
  patchNeedsDownload?: boolean;
  patchDownloadSize?: string;
  offline?: boolean;
  bothPreviewsOffered: boolean;
  footPreviewDisabled: boolean;
  footPreviewTitle: string;
  squareDisabled: boolean;
  squareDisabledReason: string;
  sectionDisabled: boolean;
  sectionDisabledReason: string;
  scopeChoice: boolean;
  canStartOne: boolean;
  canPrepareOne: boolean;
  oneTitle: string;
  startBlockReason: string;
  offerEditRest: boolean;
  canStartAll: boolean;
  canPrepareAll: boolean;
  allTitle: string;
  allBlockReason: string;
  downloads: PendingDownloads;
  /** Union of downloads across all queued items when items have their own settings (W-25). */
  allDownloads?: PendingDownloads;
  allPhrase: string;
  canStartRest: boolean;
  editBatchLeft: readonly MediaItem[];
  canPrepare: boolean;
  singleHint: string;
  startVerb: string;
  startAfterOffer: boolean;
  batchLabel: boolean;
  queueSelection: readonly MediaItem[];
  startAfterDownload: string;
  canStart: boolean;
  /** Latest finished benchmark is eligible and not yet uploaded to the public leaderboard. */
  canShareBenchmark?: boolean;
  /**
   * Expand (Labs): an expansion is set on the open photo. Its sizes make the Ready line;
   * `tryAnotherSeed` is set while the last finished expand equals the settings now.
   */
  /** Edit › Mode = Expand: Start is named Expand even before a new size is set. */
  expandMode?: boolean;
  expand?: {
    width: number;
    height: number;
    newWidth: number;
    newHeight: number;
    tryAnotherSeed: number | null;
  } | null;
}

export interface StatusBarActions {
  openDownloadLibrary: (modelId: string) => void;
  revealSavedCopy: () => Promise<void>;
  openDownloadPage: () => Promise<void>;
  retryEngine: () => Promise<void>;
  revealResult: () => Promise<void>;
  openResult: () => Promise<void>;
  saveResultAs: () => Promise<void>;
  useResultAsInput: () => Promise<void>;
  trashResult?: () => Promise<void>;
  retryTrashError?: () => Promise<void>;
  revealTrashError?: () => Promise<void>;
  showTrashErrorDetails?: () => void;
  showActionErrorDetails?: () => void;
  addToQueue: (all: boolean) => Promise<void>;
  cancelSelectedImage: () => Promise<void>;
  cancelWork: () => Promise<void>;
  cancelPreparation: () => Promise<void>;
  cancelAllDownloads: () => Promise<void>;
  clickFootPreview: () => Promise<void>;
  startSection: () => Promise<void>;
  stopSection: () => Promise<void>;
  openSquarePreview: () => Promise<void>;
  openSectionPreview: () => Promise<void>;
  startScope: (batch: boolean) => Promise<void>;
  startEditRest: () => Promise<void>;
  prepareAndStart: () => Promise<void>;
  armStartAfterDownload: () => Promise<void>;
  start: () => Promise<boolean>;
  /** Expand: the next seed, same settings. */
  tryAnother?: () => Promise<boolean>;
  /** Open Settings > Benchmark directly from the bottom status bar. */
  openBenchmark?: () => void;
  /** Open Settings > Benchmark with the public leaderboard share dialog open. */
  shareBenchmark?: () => void;
  /** Clear a finished, failed, or cancelled benchmark message from the bottom status bar. */
  dismissBenchmark?: () => void;
}

export function sectionNeedsDownload(phase: SectionPhase): boolean {
  return (
    (phase.kind === 'ready' || (phase.kind === 'done' && phase.stale) || phase.kind === 'failed') &&
    Boolean(phase.download || phase.downloadNeeded)
  );
}

/** The section command takes the place of the preview toggle while the range is open. */
export function sectionActionFor(phase: SectionPhase, tr: Translator) {
  switch (phase.kind) {
    case 'ready': {
      const eta = formatEta(phase.seconds ?? 0);
      return {
        action: 'start' as const,
        label: phase.download
          ? tr('viewer.section.downloadThenPreview', { size: phase.download })
          : phase.downloadNeeded
            ? tr('statusBar.downloadThenPreviewUnknown')
            : eta
              ? tr('viewer.section.previewEta', { eta })
              : tr('statusBar.preview'),
      };
    }
    case 'running':
      return { action: 'stop' as const, label: tr('common.stop') };
    case 'done': {
      if (!phase.stale) return { action: 'close' as const, label: tr('viewer.section.closeAria') };
      if (phase.download) {
        return {
          action: 'start' as const,
          label: tr('viewer.section.downloadThenPreview', { size: phase.download }),
        };
      }
      if (phase.downloadNeeded) {
        return {
          action: 'start' as const,
          label: tr('statusBar.downloadThenPreviewUnknown'),
        };
      }
      const eta = formatEta(phase.seconds ?? 0);
      return {
        action: 'start' as const,
        label: eta
          ? tr('viewer.section.previewAgainEta', { eta })
          : tr('viewer.section.previewAgain'),
      };
    }
    case 'failed':
      if (phase.download) {
        return {
          action: 'start' as const,
          label: tr('viewer.section.downloadThenPreview', { size: phase.download }),
        };
      }
      if (phase.downloadNeeded) {
        return {
          action: 'start' as const,
          label: tr('statusBar.downloadThenPreviewUnknown'),
        };
      }
      return { action: 'start' as const, label: tr('common.tryAgain') };
    case 'empty':
      return { action: null, label: tr('statusBar.preview') };
  }
}

export interface FootPreviewButtonState {
  label: string;
  active: boolean;
  ariaPressed: boolean | undefined;
  disabled: boolean;
  title: string;
  action: 'toggle' | 'download' | 'menu' | 'startSection' | 'stopSection' | 'closeSection' | null;
  isMenu: boolean;
}

export function footPreviewButtonFor(
  view: Pick<
    StatusBarView,
    | 'sectionOn'
    | 'sectionState'
    | 'preparing'
    | 'anyPreviewOn'
    | 'patchOn'
    | 'bothPreviewsOffered'
    | 'squareOffered'
    | 'patchNeedsDownload'
    | 'patchDownloadSize'
    | 'offline'
    | 'footPreviewDisabled'
    | 'footPreviewTitle'
  >,
  tr: Translator = translate,
): FootPreviewButtonState {
  if (view.sectionOn) {
    const sec = sectionActionFor(view.sectionState, tr);
    const offlineBlocked = Boolean(
      view.offline && sec.action === 'start' && sectionNeedsDownload(view.sectionState),
    );
    return {
      label: sec.label,
      active: sec.action === 'start' || sec.action === 'stop',
      ariaPressed: undefined,
      disabled:
        sec.action === null || (sec.action === 'start' && (view.preparing || offlineBlocked)),
      title: offlineBlocked ? tr('viewer.patch.offline') : view.footPreviewTitle,
      action:
        sec.action === 'start'
          ? 'startSection'
          : sec.action === 'stop'
            ? 'stopSection'
            : sec.action === 'close'
              ? 'closeSection'
              : null,
      isMenu: false,
    };
  }
  const downloadLabel = () =>
    view.patchDownloadSize
      ? tr('statusBar.downloadThenPreview', { size: view.patchDownloadSize })
      : tr('statusBar.downloadThenPreviewUnknown');
  if (view.anyPreviewOn) {
    if (view.patchOn && view.patchNeedsDownload) {
      return {
        label: downloadLabel(),
        active: false,
        ariaPressed: undefined,
        disabled: view.footPreviewDisabled || Boolean(view.offline),
        title: view.offline ? tr('viewer.patch.offline') : view.footPreviewTitle,
        action: 'download',
        isMenu: false,
      };
    }
    return {
      label: tr('statusBar.previewOn'),
      active: true,
      ariaPressed: true,
      disabled: view.footPreviewDisabled,
      title: view.footPreviewTitle,
      action: 'toggle',
      isMenu: false,
    };
  }
  if (view.bothPreviewsOffered) {
    return {
      label: tr('statusBar.preview'),
      active: false,
      ariaPressed: undefined,
      disabled: view.footPreviewDisabled,
      title: view.footPreviewTitle,
      action: 'menu',
      isMenu: true,
    };
  }
  if (view.squareOffered && view.patchNeedsDownload) {
    return {
      label: downloadLabel(),
      active: false,
      ariaPressed: undefined,
      disabled: view.footPreviewDisabled || Boolean(view.offline),
      title:
        view.offline && !view.footPreviewDisabled
          ? tr('viewer.patch.offline')
          : view.footPreviewTitle,
      action: 'download',
      isMenu: false,
    };
  }
  return {
    label: tr('statusBar.preview'),
    active: false,
    ariaPressed: false,
    disabled: view.footPreviewDisabled,
    title: view.footPreviewTitle,
    action: 'toggle',
    isMenu: false,
  };
}

export function squareMenuItemFor(
  view: Pick<
    StatusBarView,
    | 'squareDisabled'
    | 'squareDisabledReason'
    | 'patchNeedsDownload'
    | 'patchDownloadSize'
    | 'offline'
  >,
  tr: Translator = translate,
): { label: string; disabled: boolean; title: string | undefined } {
  if (view.patchNeedsDownload) {
    const label = view.patchDownloadSize
      ? tr('statusBar.previewSquareDownload', { size: view.patchDownloadSize })
      : tr('statusBar.previewSquareDownloadUnknown');
    const disabled = view.squareDisabled || Boolean(view.offline);
    const title = view.squareDisabled
      ? view.squareDisabledReason || undefined
      : view.offline
        ? tr('viewer.patch.offline')
        : undefined;
    return { label, disabled, title };
  }
  return {
    label: tr('statusBar.previewSquare'),
    disabled: view.squareDisabled,
    title: view.squareDisabledReason || undefined,
  };
}
