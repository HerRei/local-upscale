import type { ActionError } from './actionError';
import type { DownloadLine } from './downloadSummary';
import { formatEta, type etaView } from './eta-display';
import type { Translator } from './i18n';
import type { SectionPhase } from './videoSection';
import type { PendingDownloads } from './plan';
import type { TrashErrorState } from './trashOutputs';
import type { Estimate, MediaItem, ModelDownloadStatus, RuntimeStatus, UiSettings } from './types';

export interface StatusBarView {
  runtime: RuntimeStatus;
  settings: UiSettings;
  booting: boolean;
  cancelling: boolean;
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
          : eta
            ? tr('viewer.section.previewEta', { eta })
            : tr('statusBar.preview'),
      };
    }
    case 'running':
      return { action: 'stop' as const, label: tr('common.stop') };
    case 'done': {
      if (!phase.stale) return { action: 'close' as const, label: tr('viewer.section.closeAria') };
      const eta = formatEta(phase.seconds ?? 0);
      return {
        action: 'start' as const,
        label: eta
          ? tr('viewer.section.previewAgainEta', { eta })
          : tr('viewer.section.previewAgain'),
      };
    }
    case 'failed':
      return { action: 'start' as const, label: tr('common.tryAgain') };
    case 'empty':
      return { action: null, label: tr('statusBar.preview') };
  }
}
