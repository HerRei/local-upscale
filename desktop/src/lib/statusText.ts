import { planHardwareTag } from './hardwarePreset';
import { probeErrorSentence } from './plainError';
import type { PlanStage } from './plan';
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

export function completeBelongsElsewhere({
  snapshot,
  selectedOutputPath,
  selectedMedia,
  completedMediaId,
}: {
  snapshot: Pick<AppSnapshot, 'runtime'>;
  selectedOutputPath: string;
  selectedMedia: Pick<MediaItem, 'id'> | undefined;
  completedMediaId: string;
}) {
  return (
    (snapshot.runtime.status_title === 'Complete' ||
      snapshot.runtime.status_title.startsWith('Stopped, kept ')) &&
    !selectedOutputPath &&
    (!selectedMedia || selectedMedia.id !== completedMediaId)
  );
}

export function idleHardwareTag({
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
}) {
  return settings.task === 'edit' && !editingDevice
    ? 'no supported GPU'
    : planHardwareTag(
        plan,
        settings,
        snapshot.capabilities,
        settings.task === 'edit' ? editingDevice : activeDevice,
      ) || 'detecting hardware';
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

export function batchFailureTitle({ snapshot }: { snapshot: Pick<AppSnapshot, 'runtime'> }) {
  return /^\d+ of \d+ could not be saved$/.test(snapshot.runtime.status_title);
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

export function selectedFailed({
  latestJobFailed,
  outcomeFromOtherTask,
  snapshot,
  batchFailureTitle,
}: {
  latestJobFailed: boolean;
  outcomeFromOtherTask: boolean;
  snapshot: Pick<AppSnapshot, 'runtime'>;
  batchFailureTitle: boolean;
}) {
  return Boolean(
    latestJobFailed &&
    !outcomeFromOtherTask &&
    (snapshot.runtime.status_title === 'Could not finish' || batchFailureTitle),
  );
}

export function selectedInterrupted({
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
    selectedLatestJob?.status === 'interrupted' &&
    !selectedPinned &&
    !outcomeFromOtherTask &&
    snapshot.runtime.worker === 'ready' &&
    snapshot.runtime.status_title !== 'Warning',
  );
}

export function statusOutcomeElsewhere({
  completeBelongsElsewhere,
  snapshot,
  failureBelongsElsewhere,
  selectedCancelled,
}: {
  completeBelongsElsewhere: boolean;
  snapshot: Pick<AppSnapshot, 'runtime'>;
  failureBelongsElsewhere: boolean;
  selectedCancelled: boolean;
}) {
  return (
    completeBelongsElsewhere ||
    (snapshot.runtime.status_title === 'Could not finish' && failureBelongsElsewhere) ||
    (snapshot.runtime.status_title === 'Cancelled' && !selectedCancelled)
  );
}

export function selectedKeptTitle({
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
}) {
  return selectedOutputPath && !outcomeFromOtherTask
    ? keptPartialLabel(videoResult?.notes) ||
        keptPartialLabel(showingRow?.notes) ||
        keptPartialLabel(selectedLatestJob?.error)
    : '';
}

export function outcomeTitleOnRuntime({ snapshot }: { snapshot: Pick<AppSnapshot, 'runtime'> }) {
  return (
    snapshot.runtime.status_title === 'Complete' ||
    snapshot.runtime.status_title.startsWith('Stopped, kept ') ||
    snapshot.runtime.status_title === 'Could not finish' ||
    snapshot.runtime.status_title === 'Cancelled'
  );
}

export function effectiveStatusTitle({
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
}) {
  return selectedCancelled
    ? 'Cancelled'
    : selectedInterrupted
      ? 'Interrupted'
      : selectedFailed
        ? batchFailureTitle
          ? snapshot.runtime.status_title
          : 'Could not finish'
        : outcomeFromOtherTask
          ? outcomeTitleOnRuntime || batchFailureTitle
            ? 'Ready'
            : snapshot.runtime.status_title
          : batchFailureTitle
            ? snapshot.runtime.status_title
            : selectedKeptTitle &&
                (statusOutcomeElsewhere ||
                  (snapshot.runtime.last_output_path &&
                    selectedOutputPath !== snapshot.runtime.last_output_path) ||
                  snapshot.runtime.status_title === 'Complete')
              ? selectedKeptTitle
              : statusOutcomeElsewhere
                ? selectedOutputPath
                  ? 'Complete'
                  : 'Ready'
                : snapshot.runtime.status_title;
}

export function effectiveStatusDetail({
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
}) {
  return selectedCancelled
    ? selectedLatestJob?.error || 'Cancelled.'
    : selectedInterrupted
      ? interruptedReason(selectedLatestJob?.error)
      : selectedFailed
        ? plainFailureReason(selectedLatestJob?.error || snapshot.runtime.status_detail) ||
          'Could not finish the job.'
        : outcomeFromOtherTask
          ? outcomeTitleOnRuntime ||
            batchFailureTitle ||
            (selectedOutputPath &&
              snapshot.runtime.last_output_path &&
              selectedOutputPath !== snapshot.runtime.last_output_path)
            ? snapshot.runtime.worker === 'ready'
              ? 'The isolated inference engine is ready.'
              : ''
            : runningStatusDetail
          : batchFailureTitle
            ? plainFailureReason(snapshot.runtime.status_detail) ||
              'One or more items could not be saved.'
            : statusOutcomeElsewhere
              ? selectedOutputPath
                ? showingRow?.notes || videoResult?.notes || 'Saved.'
                : snapshot.runtime.worker === 'ready'
                  ? 'The isolated inference engine is ready.'
                  : ''
              : selectedOutputPath &&
                  snapshot.runtime.last_output_path &&
                  selectedOutputPath !== snapshot.runtime.last_output_path &&
                  (effectiveStatusTitle === 'Complete' ||
                    effectiveStatusTitle.startsWith('Stopped, kept '))
                ? showingRow?.notes || videoResult?.notes || 'Saved.'
                : effectiveStatusTitle === 'Could not finish'
                  ? plainFailureReason(runningStatusDetail)
                  : runningStatusDetail === 'The output was written successfully.'
                    ? 'Saved.'
                    : runningStatusDetail;
}

export function idleSummary({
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
}) {
  return selectedMedia &&
    (['Ready', 'Model ready', 'Download paused', 'Download stopped', 'Cancelled'].includes(
      effectiveStatusTitle,
    ) ||
      (effectiveStatusTitle === 'Complete' && !selectedOutputPath)) &&
    !activeDownload &&
    !preparing &&
    !booting
    ? selectedMedia.probe_status === 'failed' &&
      probeErrorSentence({ ...selectedMedia, name: selectedMedia.name ?? '' })
      ? probeErrorSentence({ ...selectedMedia, name: selectedMedia.name ?? '' })
      : sizeProblem
        ? selectedMedia.width > 0 && selectedMedia.height > 0
          ? `${selectedMedia.width} × ${selectedMedia.height} → Invalid size · ${sizeProblem}`
          : `Invalid size · ${sizeProblem}`
        : canStart || canPrepare
          ? `${selectedMedia.width} × ${selectedMedia.height} → ${outputDimensions} · ${idleHardwareTag}`
          : ''
    : '';
}
