import { backendDetail, backendTitle, stoppedKeptText } from './backendText';
import { planHardwareTag } from './hardwarePreset';
import { translate, type Translator } from './i18n';
import { jobFailureSentence, probeErrorSentence } from './plainError';
import type { PlanStage } from './plan';
import { modelDisplayName } from './modelNames';
import { interruptedReason, keptPartialLabel, plainFailureReason } from './rowRun';
import type {
  AppSnapshot,
  DeviceInfo,
  JobRecord,
  MediaItem,
  PairChoice,
  ResultSummary,
  TaskKind,
  UiSettings,
} from './types';

function escapeRegex(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function isCompleteTitle(title: string, tr: Translator = translate): boolean {
  return title === 'Complete' || title === tr('statusBar.status.complete');
}

export function isStoppedKeptTitle(title: string, tr: Translator = translate): boolean {
  if (title.startsWith('Stopped, kept ')) return true;
  const sample = tr('statusBar.status.stoppedKept', { part: '\u0000' });
  const [prefix = '', suffix = ''] = sample.split('\u0000');
  if (!prefix && !suffix) return false;
  return (
    title.startsWith(prefix) &&
    title.endsWith(suffix) &&
    title.length >= prefix.length + suffix.length
  );
}

export function isCouldNotFinishTitle(title: string, tr: Translator = translate): boolean {
  return title === 'Could not finish' || title === tr('statusBar.status.couldNotFinish');
}

export function isCancelledTitle(title: string, tr: Translator = translate): boolean {
  return title === 'Cancelled' || title === tr('queue.row.cancelled');
}

export function isWarningTitle(title: string, tr: Translator = translate): boolean {
  return title === 'Warning' || title === tr('statusBar.status.warning');
}

export function isReadyTitle(title: string, tr: Translator = translate): boolean {
  return title === 'Ready' || title === tr('statusBar.status.ready');
}

export function isBenchmarkRunningTitle(title: string, tr: Translator = translate): boolean {
  return (
    title === 'Benchmark preparing' ||
    title === 'Benchmark running' ||
    title === tr('statusBar.status.benchmarkPreparing') ||
    title === tr('statusBar.status.benchmarkRunning')
  );
}

export function isBenchmarkCompleteTitle(title: string, tr: Translator = translate): boolean {
  return title === 'Benchmark complete' || title === tr('statusBar.status.benchmarkComplete');
}

export function isBenchmarkFailedTitle(title: string, tr: Translator = translate): boolean {
  return title === 'Benchmark failed' || title === tr('statusBar.status.benchmarkFailed');
}

export function isBenchmarkOutcomeTitle(title: string, tr: Translator = translate): boolean {
  return (
    title === 'Benchmark complete' ||
    title === 'Benchmark failed' ||
    title === 'Benchmark cancelled' ||
    title === tr('statusBar.status.benchmarkComplete') ||
    title === tr('statusBar.status.benchmarkFailed') ||
    title === tr('statusBar.status.benchmarkCancelled')
  );
}

export function isBatchFailureText(title: string, tr: Translator = translate): boolean {
  if (/^\d+ of \d+ could not be saved$/.test(title)) return true;
  const template = tr('statusBar.status.batchFailedTitle', { failed: 11111, total: 22222 });
  const pattern = escapeRegex(template).replace('11111', '\\d+').replace('22222', '\\d+');
  return new RegExp(`^${pattern}$`).test(title);
}

/** Translate known English status titles emitted by the host runtime. */
export function translateRuntimeTitle(title: string, tr: Translator = translate): string {
  switch (title) {
    case 'Ready':
      return tr('statusBar.status.ready');
    case 'Complete':
      return tr('statusBar.status.complete');
    case 'Could not finish':
      return tr('statusBar.status.couldNotFinish');
    case 'Cancelled':
      return tr('queue.row.cancelled');
    case 'Cancelling':
      return tr('native.tray.action.cancelling');
    case 'Interrupted':
      return tr('queue.row.interrupted');
    case 'Warning':
      return tr('statusBar.status.warning');
    case 'Model ready':
      return tr('statusBar.status.modelReady');
    case 'Download paused':
      return tr('statusBar.status.downloadPaused');
    case 'Download stopped':
      return tr('statusBar.status.downloadStopped');
    case 'Starting engine':
      return tr('statusBar.status.startingEngine');
    case 'Checking engine':
      return tr('statusBar.status.checkingEngine');
    case 'Interface preview':
      return tr('statusBar.status.interfacePreview');
    case 'Enhancing video':
      return tr('statusBar.status.enhancingVideo');
    case 'Enhancing':
      return tr('native.tray.action.enhancing');
    case 'Processing':
      return tr('statusBar.processing');
    case 'Engine incompatible':
      return tr('statusBar.status.engineIncompatible');
    case 'Benchmark preparing':
      return tr('statusBar.status.benchmarkPreparing');
    case 'Benchmark running':
      return tr('statusBar.status.benchmarkRunning');
    case 'Benchmark complete':
      return tr('statusBar.status.benchmarkComplete');
    case 'Benchmark failed':
      return tr('statusBar.status.benchmarkFailed');
    case 'Benchmark cancelled':
      return tr('statusBar.status.benchmarkCancelled');
  }
  const stoppedMatch = /^Stopped, kept (.+)$/.exec(title);
  if (stoppedMatch) {
    return stoppedKeptText(stoppedMatch[1], tr);
  }
  const batchMatch = /^(\d+) of (\d+) could not be saved$/.exec(title);
  if (batchMatch) {
    return tr('statusBar.status.batchFailedTitle', {
      failed: Number(batchMatch[1]),
      total: Number(batchMatch[2]),
    });
  }
  return backendTitle(title, tr);
}

/** Translate known English status details emitted by the host runtime. */
export function translateRuntimeDetail(detail: string, tr: Translator = translate): string {
  if (detail === 'The isolated inference engine is ready.') {
    return tr('statusBar.status.engineReadyDetail');
  }
  if (detail === 'The output was written successfully.' || detail === 'Saved.') {
    return tr('statusBar.status.saved');
  }
  if (detail === 'Cancelled.') {
    return tr('statusBar.status.cancelledDetail');
  }
  return backendDetail(detail, tr);
}

export function resultKindMatchesTask(kind: string | undefined, task: TaskKind | ''): boolean {
  if (!kind || !task) return true;
  if (task === 'edit') return kind === 'edit';
  if (task === 'video') return kind === 'video';
  return kind === 'upscale' || kind === 'restore';
}

export function selectedLatestJob({
  selectedMedia,
  snapshot,
  excludeJobIds,
}: {
  selectedMedia: Pick<MediaItem, 'id'> | undefined;
  snapshot: Pick<AppSnapshot, 'jobs'>;
  excludeJobIds?: ReadonlySet<string>;
}) {
  return selectedMedia
    ? snapshot.jobs
        .filter(
          (job) =>
            job.media_id === selectedMedia?.id && (!excludeJobIds || !excludeJobIds.has(job.id)),
        )
        .reduce<JobRecord | undefined>(
          (latest, job) => (!latest || job.created_at > latest.created_at ? job : latest),
          undefined,
        )
    : undefined;
}

export function completedMediaId({
  lastCompletedMediaId,
  snapshot,
}: {
  lastCompletedMediaId: string;
  snapshot: Pick<AppSnapshot, 'runtime' | 'jobs'>;
}) {
  return (
    lastCompletedMediaId ||
    (snapshot.runtime.last_output_path
      ? (snapshot.jobs.find((job) => job.output_path === snapshot.runtime.last_output_path)
          ?.media_id ?? '')
      : '')
  );
}

export function completeBelongsElsewhere(
  {
    snapshot,
    selectedOutputPath,
    selectedMedia,
    completedMediaId,
  }: {
    snapshot: Pick<AppSnapshot, 'runtime'>;
    selectedOutputPath: string;
    selectedMedia: Pick<MediaItem, 'id'> | undefined;
    completedMediaId: string;
  },
  tr: Translator = translate,
) {
  return (
    (isCompleteTitle(snapshot.runtime.status_title, tr) ||
      isStoppedKeptTitle(snapshot.runtime.status_title, tr)) &&
    !selectedOutputPath &&
    (!selectedMedia || selectedMedia.id !== completedMediaId)
  );
}

export function idleHardwareTag(
  {
    settings,
    editingDevice,
    plan,
    snapshot,
    activeDevice,
  }: {
    settings: Pick<UiSettings, 'task' | 'device_id' | 'neural_engine'>;
    editingDevice: DeviceInfo | undefined;
    plan: readonly PlanStage[];
    snapshot: Pick<AppSnapshot, 'capabilities'>;
    activeDevice: DeviceInfo | undefined;
  },
  tr: Translator = translate,
) {
  return settings.task === 'edit' && !editingDevice
    ? tr('statusBar.status.noSupportedGpu')
    : planHardwareTag(
        plan,
        settings,
        snapshot.capabilities,
        settings.task === 'edit' ? editingDevice : activeDevice,
        tr,
      ) || tr('statusBar.status.detectingHardware');
}

export function failedMediaId({
  lastFailureMediaId,
  lastFailureJobId,
  snapshot,
}: {
  lastFailureMediaId: string;
  lastFailureJobId: string;
  snapshot: Pick<AppSnapshot, 'jobs'>;
}) {
  return (
    lastFailureMediaId ||
    (lastFailureJobId
      ? snapshot.jobs.find((job) => job.id === lastFailureJobId)?.media_id
      : undefined) ||
    snapshot.jobs
      .filter((job) => job.status === 'failed')
      .reduce<JobRecord | undefined>(
        (latest, job) => (!latest || job.created_at > latest.created_at ? job : latest),
        undefined,
      )?.media_id ||
    ''
  );
}

export function jobOutcomeKind({
  job,
  snapshot,
}: {
  job: JobRecord | undefined;
  snapshot: Pick<AppSnapshot, 'edit' | 'catalog'>;
}): string | undefined {
  if (!job) return undefined;
  if (job.media_kind === 'video') return 'video';
  if (job.work_key?.includes('"edit_job_request"')) return 'edit';
  if (job.work_key?.includes('"job_request"')) return 'upscale';
  if (job.model_id && snapshot.edit.models.some((model) => model.model_id === job.model_id))
    return 'edit';
  if (job.model_id && snapshot.catalog.models.some((model) => model.model_id === job.model_id))
    return 'upscale';
  return undefined;
}

export function shownOutcomeKind({
  selectedMedia,
  videoResult,
  showingRow,
}: {
  selectedMedia: Pick<MediaItem, 'kind'> | undefined;
  videoResult: Pick<ResultSummary, 'kind'> | undefined;
  showingRow: Pick<ResultSummary, 'kind'> | undefined;
}) {
  return selectedMedia?.kind === 'video' ? videoResult?.kind : showingRow?.kind;
}

export function outcomeFromOtherTask({
  selectedMedia,
  selectedPinned,
  settings,
  shownOutcomeKind,
}: {
  selectedMedia: Pick<MediaItem, 'kind'> | undefined;
  selectedPinned: boolean;
  settings: Pick<UiSettings, 'task'>;
  shownOutcomeKind: string | undefined;
}) {
  return Boolean(
    selectedMedia?.kind === 'image' &&
    !selectedPinned &&
    settings.task &&
    shownOutcomeKind &&
    !resultKindMatchesTask(shownOutcomeKind, settings.task),
  );
}

export function failureBelongsElsewhere({
  outcomeFromOtherTask,
  failedMediaId,
  selectedMedia,
  selectedLatestJob,
}: {
  outcomeFromOtherTask: boolean;
  failedMediaId: string;
  selectedMedia: Pick<MediaItem, 'id'> | undefined;
  selectedLatestJob: JobRecord | undefined;
}) {
  return (
    outcomeFromOtherTask ||
    Boolean(failedMediaId && (!selectedMedia || selectedMedia.id !== failedMediaId)) ||
    Boolean(selectedLatestJob && selectedLatestJob.status !== 'failed')
  );
}

export function batchFailureTitle(
  { snapshot }: { snapshot: Pick<AppSnapshot, 'runtime'> },
  tr: Translator = translate,
) {
  return isBatchFailureText(snapshot.runtime.status_title, tr);
}

export function selectedPinned({
  selectedMedia,
  videoChoice,
  pairChoices,
}: {
  selectedMedia: Pick<MediaItem, 'id' | 'kind'> | undefined;
  videoChoice: Pick<PairChoice, 'pinned'>;
  pairChoices: Readonly<Record<string, Pick<PairChoice, 'pinned'>>>;
}) {
  return Boolean(
    selectedMedia?.kind === 'video'
      ? videoChoice.pinned
      : selectedMedia && pairChoices[selectedMedia.id]?.pinned,
  );
}

export function selectedCancelled({
  snapshot,
  selectedLatestJob,
  selectedPinned,
  outcomeFromOtherTask,
}: {
  snapshot: Pick<AppSnapshot, 'runtime'>;
  selectedLatestJob: JobRecord | undefined;
  selectedPinned: boolean;
  outcomeFromOtherTask: boolean;
}) {
  return Boolean(
    !snapshot.runtime.active_job_id &&
    selectedLatestJob?.status === 'cancelled' &&
    !selectedPinned &&
    !outcomeFromOtherTask,
  );
}

export function latestJobFailed({
  snapshot,
  selectedLatestJob,
  pairChoices,
}: {
  snapshot: Pick<AppSnapshot, 'runtime'>;
  selectedLatestJob: JobRecord | undefined;
  pairChoices: Readonly<Record<string, Pick<PairChoice, 'pinned'>>>;
}) {
  return Boolean(
    !snapshot.runtime.active_job_id &&
    selectedLatestJob?.status === 'failed' &&
    !pairChoices[selectedLatestJob.media_id]?.pinned,
  );
}

export function selectedFailed(
  {
    latestJobFailed,
    outcomeFromOtherTask,
    snapshot,
    batchFailureTitle,
  }: {
    latestJobFailed: boolean;
    outcomeFromOtherTask: boolean;
    snapshot: Pick<AppSnapshot, 'runtime'>;
    batchFailureTitle: boolean;
  },
  tr: Translator = translate,
) {
  return Boolean(
    latestJobFailed &&
    !outcomeFromOtherTask &&
    (isCouldNotFinishTitle(snapshot.runtime.status_title, tr) || batchFailureTitle),
  );
}

export function selectedInterrupted(
  {
    snapshot,
    selectedLatestJob,
    selectedPinned,
    outcomeFromOtherTask,
  }: {
    snapshot: Pick<AppSnapshot, 'runtime'>;
    selectedLatestJob: JobRecord | undefined;
    selectedPinned: boolean;
    outcomeFromOtherTask: boolean;
  },
  tr: Translator = translate,
) {
  return Boolean(
    !snapshot.runtime.active_job_id &&
    selectedLatestJob?.status === 'interrupted' &&
    !selectedPinned &&
    !outcomeFromOtherTask &&
    snapshot.runtime.worker === 'ready' &&
    !isWarningTitle(snapshot.runtime.status_title, tr),
  );
}

export function statusOutcomeElsewhere(
  {
    completeBelongsElsewhere,
    snapshot,
    failureBelongsElsewhere,
    selectedCancelled,
  }: {
    completeBelongsElsewhere: boolean;
    snapshot: Pick<AppSnapshot, 'runtime'>;
    failureBelongsElsewhere: boolean;
    selectedCancelled: boolean;
  },
  tr: Translator = translate,
) {
  return (
    completeBelongsElsewhere ||
    (isCouldNotFinishTitle(snapshot.runtime.status_title, tr) && failureBelongsElsewhere) ||
    (isCancelledTitle(snapshot.runtime.status_title, tr) && !selectedCancelled)
  );
}

export function selectedKeptTitle(
  {
    selectedOutputPath,
    outcomeFromOtherTask,
    videoResult,
    showingRow,
    selectedLatestJob,
  }: {
    selectedOutputPath: string;
    outcomeFromOtherTask: boolean;
    videoResult: Pick<ResultSummary, 'notes'> | undefined;
    showingRow: Pick<ResultSummary, 'notes'> | undefined;
    selectedLatestJob: JobRecord | undefined;
  },
  tr: Translator = translate,
) {
  return selectedOutputPath && !outcomeFromOtherTask
    ? keptPartialLabel(videoResult?.notes, tr) ||
        keptPartialLabel(showingRow?.notes, tr) ||
        keptPartialLabel(selectedLatestJob?.error, tr)
    : '';
}

export function outcomeTitleOnRuntime(
  { snapshot }: { snapshot: Pick<AppSnapshot, 'runtime'> },
  tr: Translator = translate,
) {
  return (
    isCompleteTitle(snapshot.runtime.status_title, tr) ||
    isStoppedKeptTitle(snapshot.runtime.status_title, tr) ||
    isCouldNotFinishTitle(snapshot.runtime.status_title, tr) ||
    isCancelledTitle(snapshot.runtime.status_title, tr)
  );
}

export function effectiveStatusTitle(
  {
    selectedCancelled,
    selectedInterrupted,
    selectedFailed,
    batchFailureTitle,
    snapshot,
    outcomeFromOtherTask,
    outcomeTitleOnRuntime,
    selectedKeptTitle,
    statusOutcomeElsewhere,
    selectedOutputPath,
  }: {
    selectedCancelled: boolean;
    selectedInterrupted: boolean;
    selectedFailed: boolean;
    batchFailureTitle: boolean;
    snapshot: Pick<AppSnapshot, 'runtime'>;
    outcomeFromOtherTask: boolean;
    outcomeTitleOnRuntime: boolean;
    selectedKeptTitle: string;
    statusOutcomeElsewhere: boolean;
    selectedOutputPath: string;
  },
  tr: Translator = translate,
) {
  return selectedCancelled
    ? tr('queue.row.cancelled')
    : selectedInterrupted
      ? tr('queue.row.interrupted')
      : selectedFailed
        ? batchFailureTitle
          ? translateRuntimeTitle(snapshot.runtime.status_title, tr)
          : tr('statusBar.status.couldNotFinish')
        : outcomeFromOtherTask
          ? outcomeTitleOnRuntime || batchFailureTitle
            ? tr('statusBar.status.ready')
            : translateRuntimeTitle(snapshot.runtime.status_title, tr)
          : batchFailureTitle
            ? translateRuntimeTitle(snapshot.runtime.status_title, tr)
            : selectedKeptTitle &&
                (statusOutcomeElsewhere ||
                  (snapshot.runtime.last_output_path &&
                    selectedOutputPath !== snapshot.runtime.last_output_path) ||
                  isCompleteTitle(snapshot.runtime.status_title, tr))
              ? selectedKeptTitle
              : statusOutcomeElsewhere
                ? selectedOutputPath
                  ? tr('statusBar.status.complete')
                  : tr('statusBar.status.ready')
                : translateRuntimeTitle(snapshot.runtime.status_title, tr);
}

export function effectiveStatusDetail(
  {
    selectedCancelled,
    selectedLatestJob,
    selectedInterrupted,
    selectedFailed,
    snapshot,
    outcomeFromOtherTask,
    outcomeTitleOnRuntime,
    batchFailureTitle,
    selectedOutputPath,
    runningStatusDetail,
    statusOutcomeElsewhere,
    showingRow,
    videoResult,
    effectiveStatusTitle,
  }: {
    selectedCancelled: boolean;
    selectedLatestJob: JobRecord | undefined;
    selectedInterrupted: boolean;
    selectedFailed: boolean;
    snapshot: Pick<AppSnapshot, 'runtime'>;
    outcomeFromOtherTask: boolean;
    outcomeTitleOnRuntime: boolean;
    batchFailureTitle: boolean;
    selectedOutputPath: string;
    runningStatusDetail: string;
    statusOutcomeElsewhere: boolean;
    showingRow: Pick<ResultSummary, 'notes'> | undefined;
    videoResult: Pick<ResultSummary, 'notes'> | undefined;
    effectiveStatusTitle: string;
  },
  tr: Translator = translate,
) {
  const detail = selectedCancelled
    ? backendDetail(selectedLatestJob?.error || '', tr) || tr('statusBar.status.cancelledDetail')
    : selectedInterrupted
      ? interruptedReason(selectedLatestJob?.error, tr)
      : selectedFailed
        ? (selectedLatestJob &&
            jobFailureSentence(
              selectedLatestJob.error_code,
              { name: selectedLatestJob.media_name },
              tr,
            )) ||
          plainFailureReason(selectedLatestJob?.error || snapshot.runtime.status_detail) ||
          tr('errors.plain.jobFinish')
        : outcomeFromOtherTask
          ? outcomeTitleOnRuntime ||
            batchFailureTitle ||
            (selectedOutputPath &&
              snapshot.runtime.last_output_path &&
              selectedOutputPath !== snapshot.runtime.last_output_path)
            ? snapshot.runtime.worker === 'ready'
              ? tr('statusBar.status.engineReadyDetail')
              : ''
            : translateRuntimeDetail(runningStatusDetail, tr)
          : batchFailureTitle
            ? plainFailureReason(snapshot.runtime.status_detail) ||
              tr('statusBar.status.batchSomeNotSaved')
            : statusOutcomeElsewhere
              ? selectedOutputPath
                ? backendDetail(showingRow?.notes || videoResult?.notes || '', tr) ||
                  tr('statusBar.status.saved')
                : snapshot.runtime.worker === 'ready'
                  ? tr('statusBar.status.engineReadyDetail')
                  : ''
              : selectedOutputPath &&
                  snapshot.runtime.last_output_path &&
                  selectedOutputPath !== snapshot.runtime.last_output_path &&
                  (isCompleteTitle(effectiveStatusTitle, tr) ||
                    isStoppedKeptTitle(effectiveStatusTitle, tr))
                ? backendDetail(showingRow?.notes || videoResult?.notes || '', tr) ||
                  tr('statusBar.status.saved')
                : isCouldNotFinishTitle(effectiveStatusTitle, tr)
                  ? plainFailureReason(runningStatusDetail)
                  : translateRuntimeDetail(runningStatusDetail, tr);
  return detail.replace(
    'FITS WCS coordinates were omitted because distortion lookup tables cannot be saved.',
    tr('statusBar.status.fitsWcsLookupOmitted'),
  );
}

export function idleSummary(
  {
    selectedMedia,
    effectiveStatusTitle,
    selectedOutputPath,
    activeDownload,
    preparing,
    booting,
    sizeProblem,
    canStart,
    canPrepare,
    outputDimensions,
    idleHardwareTag,
  }: {
    selectedMedia:
      | (Pick<MediaItem, 'probe_status' | 'probe_error_code' | 'error' | 'width' | 'height'> & {
          name?: string;
        })
      | undefined;
    effectiveStatusTitle: string;
    selectedOutputPath: string;
    activeDownload: string;
    preparing: boolean;
    booting: boolean;
    sizeProblem: string;
    canStart: boolean;
    canPrepare: boolean;
    outputDimensions: string;
    idleHardwareTag: string;
  },
  tr: Translator = translate,
) {
  const idleTitles = [
    'Ready',
    'Model ready',
    'Download paused',
    'Download stopped',
    'Cancelled',
    tr('statusBar.status.ready'),
    tr('statusBar.status.modelReady'),
    tr('statusBar.status.downloadPaused'),
    tr('statusBar.status.downloadStopped'),
    tr('queue.row.cancelled'),
  ];
  return selectedMedia &&
    (idleTitles.includes(effectiveStatusTitle) ||
      (isCompleteTitle(effectiveStatusTitle, tr) && !selectedOutputPath)) &&
    !activeDownload &&
    !preparing &&
    !booting
    ? selectedMedia.probe_status === 'failed' &&
      probeErrorSentence({ ...selectedMedia, name: selectedMedia.name ?? '' }, tr)
      ? probeErrorSentence({ ...selectedMedia, name: selectedMedia.name ?? '' }, tr)
      : sizeProblem
        ? selectedMedia.width > 0 && selectedMedia.height > 0
          ? tr('statusBar.status.invalidSizeDims', {
              width: selectedMedia.width,
              height: selectedMedia.height,
              problem: sizeProblem,
            })
          : tr('statusBar.status.invalidSizePlain', { problem: sizeProblem })
        : canStart || canPrepare
          ? `${selectedMedia.width} × ${selectedMedia.height} → ${outputDimensions} · ${idleHardwareTag}`
          : ''
    : '';
}

/**
 * The model of the step that runs, in a job of several steps: FBCNN Color while JPEG artifacts
 * are cleaned up, not the upscaler that comes after it (A2-08). '' when the job's own model
 * runs, for a job of one step, and for a model the catalog does not name. The face pass runs
 * inside the upscaler, which stays named.
 */
export function runningStepModelName(
  snapshot: Pick<AppSnapshot, 'catalog' | 'edit' | 'runtime'>,
  activeJob: Pick<JobRecord, 'model_id'> | undefined,
  tr: Translator = translate,
): string {
  const steps = snapshot.runtime.job_steps ?? [];
  if (!activeJob || steps.length < 2) return '';
  const running = steps
    .filter((step) => step.state === 'running' && step.kind !== 'face_restore')
    .at(-1)?.model_id;
  if (!running || running === activeJob.model_id) return '';
  const name = modelDisplayName(snapshot, running, true, tr);
  return name === tr('modelNames.fallback') ? '' : name;
}
