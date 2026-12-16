import type { DownloadLine } from './downloadSummary';
import type { EngineOffer } from './engines';
import { formatBytes } from './format';
import { cpuHint } from './hardwareRoutes';
import type { PlanState } from './jobPlanClient';
import type { FfmpegPlatform } from './platform';
import type { AppSnapshot, JobRecord, MediaItem, UiSettings } from './types';
import { formatEngineStatus } from './workerEvents';

type ProbeMedia = Pick<MediaItem, 'name' | 'probe_status' | 'error'>;

const MEMORY_FAILURE =
  /\b(?:out of memory|not enough (?:free )?memory|memory limit|vram|oom|insufficient memory|allocat\w*[^.\n]*memory)\b/i;

const SIZE_OR_MEMORY_FAILURE =
  /\b(?:out of memory|not enough (?:free )?memory|memory limit|vram|oom|insufficient memory|allocat\w*[^.\n]*memory|too large|16383|output[^.\n]*too big|dimensions?[^.\n]*limit|exceeds[^.\n]*(?:size|dimension|pixel))\b/i;

export function failedJobIdForRetry({
  lastFailureJobId,
  selectedLatestJob,
  snapshot,
}: {
  lastFailureJobId: string;
  selectedLatestJob?: Pick<JobRecord, 'id' | 'status'>;
  snapshot: Pick<AppSnapshot, 'jobs'>;
}) {
  if (selectedLatestJob?.status === 'failed') return selectedLatestJob.id;
  return lastFailureJobId || snapshot.jobs.find((job) => job.status === 'failed')?.id || '';
}

export function acceleratorFailure({
  settings,
  failedJobIdForRetry,
  lastFailureRaw,
  failedJob,
}: {
  settings: Pick<UiSettings, 'task' | 'device_id'>;
  failedJobIdForRetry: string;
  lastFailureRaw: string;
  failedJob?: Pick<JobRecord, 'kind'>;
}) {
  return (
    settings.task !== 'edit' &&
    failedJob?.kind !== 'edit' &&
    settings.device_id !== 'cpu' &&
    Boolean(failedJobIdForRetry) &&
    /\b[GN]PU\b|graphics driver/.test(lastFailureRaw)
  );
}

/** Whether a failed job's message or code points to running out of memory (G-8). */
export function memoryFailure(raw: string, errorCode?: JobRecord['error_code']): boolean {
  return errorCode === 'memory_at_start' || MEMORY_FAILURE.test(raw);
}

/** Whether `Try again with Safe memory` can retry this single failed job (G-8 / K-2). */
export function safeMemoryFixOffered({
  settings,
  failedJobIdForRetry,
  lastFailureRaw,
  failedJob,
}: {
  settings: Pick<UiSettings, 'task' | 'safe_memory'>;
  failedJobIdForRetry: string;
  lastFailureRaw: string;
  failedJob?: Pick<JobRecord, 'kind' | 'error_code'>;
}): boolean {
  if (!failedJobIdForRetry) return false;
  const isEdit = failedJob ? failedJob.kind === 'edit' : settings.task === 'edit';
  if (isEdit) return false;
  if (settings.safe_memory) return false;
  return memoryFailure(lastFailureRaw, failedJob?.error_code);
}

/** Whether `Upscale at 2×` can retry this single failed photo upscale job (G-8 / K-2). */
export function upscaleAt2xFixOffered({
  settings,
  selectedMedia,
  failedJobIdForRetry,
  lastFailureRaw,
  failedJob,
}: {
  settings: Pick<UiSettings, 'task' | 'output_scale'>;
  selectedMedia?: Pick<MediaItem, 'kind'>;
  failedJobIdForRetry: string;
  lastFailureRaw: string;
  failedJob?: Pick<JobRecord, 'kind' | 'media_kind' | 'error_code' | 'label'>;
}): boolean {
  if (!failedJobIdForRetry) return false;
  const isVideo = failedJob ? failedJob.media_kind === 'video' : selectedMedia?.kind === 'video';
  if (isVideo) return false;
  const isUpscale = failedJob?.kind ? failedJob.kind === 'upscale' : settings.task === 'upscale';
  if (!isUpscale) return false;
  const labelScale = /\b([234])×/.exec(failedJob?.label ?? '')?.[1];
  const scale = labelScale ? Number(labelScale) : settings.output_scale;
  if (!(scale > 2)) return false;
  return failedJob?.error_code === 'memory_at_start' || SIZE_OR_MEMORY_FAILURE.test(lastFailureRaw);
}

export function formattedHardwareNote({ snapshot }: { snapshot: AppSnapshot }) {
  return snapshot.runtime.active_job_id && snapshot.runtime.hardware_note
    ? (formatEngineStatus(snapshot.runtime.hardware_note, snapshot) ?? '')
    : '';
}

export function hardwareNote({
  formattedHardwareNote,
  snapshot,
}: {
  formattedHardwareNote: string;
  snapshot: Pick<AppSnapshot, 'runtime'>;
}) {
  return formattedHardwareNote && formattedHardwareNote !== snapshot.runtime.status_detail
    ? formattedHardwareNote
    : '';
}

export function cudaUnavailableReason({
  snapshot,
}: {
  snapshot: { engines?: { recommendation: { cuda_unavailable_reason?: string | null } } };
}) {
  return snapshot.engines?.recommendation.cuda_unavailable_reason;
}

export function hardwareHint({
  snapshot,
  activeDownload,
  preparing,
  booting,
  lastFailure,
  downloadFailureLine,
  cudaUnavailableReason,
  engineOffer,
  settings,
  platform,
}: {
  snapshot: Pick<AppSnapshot, 'runtime' | 'capabilities' | 'gpu_download_notice' | 'build'>;
  activeDownload: string;
  preparing: boolean;
  booting: boolean;
  lastFailure: string;
  downloadFailureLine: { title: string } | null;
  cudaUnavailableReason: string | null | undefined;
  engineOffer: Pick<EngineOffer, 'backend'> | null;
  settings: Pick<UiSettings, 'task' | 'device_id'>;
  platform: FfmpegPlatform;
}) {
  return snapshot.runtime.worker === 'ready' &&
    !snapshot.runtime.active_job_id &&
    !activeDownload &&
    !preparing &&
    !booting &&
    !lastFailure &&
    !downloadFailureLine &&
    snapshot.runtime.status_title !== 'Warning'
    ? cudaUnavailableReason
      ? engineOffer || snapshot.gpu_download_notice
        ? null
        : { text: cudaUnavailableReason, downloads: false }
      : settings.device_id === 'cpu' && Boolean(settings.task) && settings.task !== 'edit'
        ? cpuHint(snapshot.capabilities, platform, snapshot.build)
        : null
    : null;
}

export function unreadyMedia({ media }: { media: readonly MediaItem[] }) {
  return media.find((media) => media.probe_status !== 'ready');
}

export function preparingNote({ media }: { media: ProbeMedia }) {
  return media.probe_status === 'failed'
    ? `“${media.name}” cannot be processed: ${media.error}`
    : `Preparing preview… Wait for “${media.name}” before starting.`;
}

export function incompatibleNote({
  settings,
  taskMedia,
  snapshot,
  queueableMedia,
}: {
  settings: Pick<UiSettings, 'task'>;
  taskMedia: readonly MediaItem[];
  snapshot: Pick<AppSnapshot, 'media'>;
  queueableMedia: readonly MediaItem[];
}) {
  return settings.task && taskMedia.length < snapshot.media.length
    ? `${queueableMedia.length} ${settings.task === 'video' ? 'video' : 'image'} item${queueableMedia.length === 1 ? '' : 's'} can be queued with this setup; select the other media type to configure it separately.`
    : '';
}

export function scopeHint({
  unreadyMedia,
  settings,
  queueableMedia,
  runnableMedia,
  incompatibleNote,
  selectedMedia,
  mediaMatchesTask,
}: {
  unreadyMedia: ProbeMedia | undefined;
  settings: Pick<UiSettings, 'task' | 'batch_mode'>;
  queueableMedia: readonly MediaItem[];
  runnableMedia: readonly MediaItem[];
  incompatibleNote: string;
  selectedMedia: ProbeMedia | undefined;
  mediaMatchesTask: boolean;
}) {
  return unreadyMedia
    ? preparingNote({ media: unreadyMedia })
    : settings.batch_mode
      ? queueableMedia.length === 0 && runnableMedia.length > 0
        ? `All ${runnableMedia.length} compatible item${runnableMedia.length === 1 ? ' is' : 's are'} already running or queued.`
        : incompatibleNote
      : selectedMedia && !mediaMatchesTask
        ? `“${selectedMedia.name}” does not match ${settings.task || 'the chosen task'}; select a compatible item.`
        : '';
}

export function mismatchNote({
  selectedMedia,
  mediaMatchesTask,
  settings,
}: {
  selectedMedia: ProbeMedia | undefined;
  mediaMatchesTask: boolean;
  settings: Pick<UiSettings, 'task'>;
}) {
  return selectedMedia && !mediaMatchesTask
    ? `“${selectedMedia.name}” does not match ${settings.task || 'the chosen task'}; select a compatible item.`
    : '';
}

export function singleHint({
  planState,
  sizeProblemQueue,
  removeProblemQueue = '',
  hasNothingToRun,
  nothingToRunReason,
  anyDownloadBlockingStart,
  snapshot,
  unreadyMedia,
  mismatchNote,
  queueableMedia,
  runnableMedia,
  canStart,
  canPrepare,
  incompatibleNote,
}: {
  planState: PlanState;
  sizeProblemQueue: string;
  removeProblemQueue?: string;
  hasNothingToRun: boolean;
  nothingToRunReason: string;
  anyDownloadBlockingStart: boolean;
  snapshot: Pick<AppSnapshot, 'media'>;
  unreadyMedia: ProbeMedia | undefined;
  mismatchNote: string;
  queueableMedia: readonly MediaItem[];
  runnableMedia: readonly MediaItem[];
  canStart: boolean;
  canPrepare: boolean;
  incompatibleNote: string;
}) {
  return planState.status === 'error'
    ? 'Could not work out the plan. Try again.'
    : sizeProblemQueue
      ? sizeProblemQueue
      : removeProblemQueue
        ? removeProblemQueue
        : hasNothingToRun
          ? nothingToRunReason
          : anyDownloadBlockingStart
            ? 'Wait for the download to finish.'
            : snapshot.media.length < 2
              ? ''
              : unreadyMedia
                ? preparingNote({ media: unreadyMedia })
                : mismatchNote ||
                  (queueableMedia.length === 0 && runnableMedia.length > 0
                    ? `All ${runnableMedia.length} compatible item${runnableMedia.length === 1 ? ' is' : 's are'} already running or queued.`
                    : canStart || canPrepare
                      ? incompatibleNote
                      : '');
}

export function oneTitle({
  planState,
  anyDownloadBlockingStart,
  sizeProblemOne,
  removeProblemOne = '',
  oneUnready,
  hasNothingToRun,
  nothingToRunReason,
  mismatchNote,
  canPrepareOne,
  downloads,
}: {
  planState: PlanState;
  anyDownloadBlockingStart: boolean;
  sizeProblemOne: string;
  removeProblemOne?: string;
  oneUnready: ProbeMedia | undefined;
  hasNothingToRun: boolean;
  nothingToRunReason: string;
  mismatchNote: string;
  canPrepareOne: boolean;
  downloads: { bytes: number };
}) {
  return planState.status === 'error'
    ? 'Could not work out the plan. Try again.'
    : anyDownloadBlockingStart
      ? 'Wait for the download to finish.'
      : sizeProblemOne
        ? sizeProblemOne
        : removeProblemOne
          ? removeProblemOne
          : oneUnready
            ? preparingNote({ media: oneUnready })
            : hasNothingToRun
              ? nothingToRunReason
              : mismatchNote ||
                (canPrepareOne ? `Downloads ${formatBytes(downloads.bytes)} first.` : '');
}

export function skippedUnreadableNote({
  snapshot,
  unreadableTaskMedia,
  queueableMedia,
}: {
  snapshot: Pick<AppSnapshot, 'media' | 'runtime'>;
  unreadableTaskMedia: readonly MediaItem[];
  queueableMedia: readonly MediaItem[];
}) {
  return snapshot.media.length > 1 &&
    !snapshot.runtime.active_job_id &&
    unreadableTaskMedia.length > 0 &&
    queueableMedia.length > 0
    ? unreadableTaskMedia.length === 1
      ? "1 file can't be read and is skipped."
      : `${unreadableTaskMedia.length} files can't be read and are skipped.`
    : '';
}

export function hasReadableTaskMedia({ taskMedia }: { taskMedia: readonly MediaItem[] }) {
  return taskMedia.some((media) => media.probe_status !== 'failed');
}

export function allTitle({
  planState,
  anyDownloadBlockingStart,
  sizeProblemAll,
  removeProblemAll = '',
  allUnready,
  queueHasNothingToRun,
  hasReadableTaskMedia,
  nothingToRunReason,
  queueableMedia,
  unreadableTaskMedia,
  canStartAll,
  canPrepareAll,
  skippedUnreadableNote,
  incompatibleNote,
  settings,
  runnableMedia,
  editPaintedCount,
  ownSettingsCount,
  batchSkippedNote = '',
}: {
  planState: PlanState;
  anyDownloadBlockingStart: boolean;
  sizeProblemAll: string;
  removeProblemAll?: string;
  allUnready: ProbeMedia | undefined;
  queueHasNothingToRun: boolean;
  hasReadableTaskMedia: boolean;
  nothingToRunReason: string;
  queueableMedia: readonly MediaItem[];
  unreadableTaskMedia: readonly MediaItem[];
  canStartAll: boolean;
  canPrepareAll: boolean;
  skippedUnreadableNote: string;
  incompatibleNote: string;
  settings: Pick<UiSettings, 'task' | 'edit_seed'>;
  runnableMedia: readonly MediaItem[];
  editPaintedCount?: number;
  /** Count of queued items keeping their own Enhance settings (W-25). */
  ownSettingsCount?: number;
  /** Note naming files Start will leave out (e.g. format size limit, W-26 L73). */
  batchSkippedNote?: string;
}) {
  const painted =
    editPaintedCount ?? queueableMedia.filter((media) => (media.step_areas?.edit ?? 0) > 0).length;
  const ownCount =
    ownSettingsCount ??
    (settings.task !== 'edit'
      ? queueableMedia.filter((media) => Boolean(media.own_settings)).length
      : 0);
  const ownNote =
    settings.task !== 'edit' && ownCount > 0 && queueableMedia.length > 0
      ? `${ownCount} of ${queueableMedia.length} have their own settings.`
      : '';
  const readyBase =
    batchSkippedNote ||
    skippedUnreadableNote ||
    incompatibleNote ||
    (settings.task === 'edit'
      ? `Edits ${queueableMedia.length} photos one after another, each with this instruction and seed ${settings.edit_seed}.${painted > 0 ? ` ${painted} of them have a painted area and change only there.` : ''}`
      : '');
  const readyTitle = [readyBase, ownNote].filter(Boolean).join(' ');
  return planState.status === 'error'
    ? 'Could not work out the plan. Try again.'
    : anyDownloadBlockingStart
      ? 'Wait for the download to finish.'
      : sizeProblemAll
        ? sizeProblemAll
        : removeProblemAll
          ? removeProblemAll
          : allUnready
            ? preparingNote({ media: allUnready })
            : queueHasNothingToRun && hasReadableTaskMedia
              ? nothingToRunReason
              : !queueableMedia.length && unreadableTaskMedia.length
                ? preparingNote({ media: unreadableTaskMedia[0] })
                : queueHasNothingToRun
                  ? nothingToRunReason
                  : canStartAll || canPrepareAll
                    ? readyTitle
                    : queueableMedia.length === 0 && runnableMedia.length > 0
                      ? `All ${runnableMedia.length} compatible item${runnableMedia.length === 1 ? ' is' : 's are'} already running or queued.`
                      : '';
}

export function allPhrase({
  startVerb,
  queueableMedia,
  settings,
}: {
  startVerb: string;
  queueableMedia: readonly MediaItem[];
  settings: Pick<UiSettings, 'task'>;
}) {
  const verb = startVerb === 'start video' ? 'upscale' : startVerb;
  void settings;
  return `${verb} all ${queueableMedia.length}`;
}

export function lockReason({ cancelling }: { cancelling: boolean }) {
  return cancelling
    ? 'Stopping your queue… Controls unlock when processing has stopped and temporary output is removed.'
    : 'Finish or cancel the run to change settings.';
}

export function headBlockReason({
  snapshot,
  movingModels,
  anyDownloadBlockingStart,
  planState,
  settings,
}: {
  snapshot: Pick<AppSnapshot, 'runtime'>;
  movingModels: boolean;
  anyDownloadBlockingStart: boolean;
  planState: PlanState;
  settings: Pick<UiSettings, 'task'>;
}) {
  return snapshot.runtime.active_job_id
    ? 'Wait for the current job to finish.'
    : movingModels
      ? 'Wait for models to finish moving.'
      : anyDownloadBlockingStart
        ? 'Wait for the download to finish.'
        : planState.status === 'error'
          ? 'Could not work out the plan. Try again.'
          : planState.status === 'loading' && planState.first
            ? 'Working out the plan…'
            : snapshot.runtime.worker === 'failed' || snapshot.runtime.worker === 'unavailable'
              ? snapshot.runtime.status_detail?.trim() || 'The processing engine could not start.'
              : !settings.task
                ? 'Choose a task before starting.'
                : '';
}

export function tailBlockReason({
  editBlockReason,
  editReferenceReason,
  videoFormatBlockReason,
  settings,
  editInstructionReady,
  modelReady,
  fixesReady,
  interpolationReady,
  stepsReady,
}: {
  editBlockReason: string;
  editReferenceReason: string;
  videoFormatBlockReason: string;
  settings: Pick<UiSettings, 'task'>;
  editInstructionReady: boolean;
  modelReady: boolean;
  fixesReady: boolean;
  interpolationReady: boolean;
  stepsReady: boolean;
}) {
  return (
    editBlockReason ||
    editReferenceReason ||
    videoFormatBlockReason ||
    (settings.task === 'edit' && !editInstructionReady
      ? 'Write what to change first.'
      : !modelReady || !fixesReady || !interpolationReady || !stepsReady
        ? 'Choose or download the required models before starting.'
        : 'The current settings are not ready to start.')
  );
}

export function startBlockReason({
  headBlockReason,
  queueSelection,
  hasNothingToRun,
  settings,
  hasReadableTaskMedia,
  selectedMedia,
  nothingToRunReason,
  unreadableTaskMedia,
  unreadyMedia,
  scopeHint,
  sizeProblemQueue,
  removeProblemQueue = '',
  tailBlockReason,
}: {
  headBlockReason: string;
  queueSelection: readonly MediaItem[];
  hasNothingToRun: boolean;
  settings: Pick<UiSettings, 'batch_mode'>;
  hasReadableTaskMedia: boolean;
  selectedMedia: ProbeMedia | undefined;
  nothingToRunReason: string;
  unreadableTaskMedia: readonly MediaItem[];
  unreadyMedia: ProbeMedia | undefined;
  scopeHint: string;
  sizeProblemQueue: string;
  removeProblemQueue?: string;
  tailBlockReason: string;
}) {
  return (
    headBlockReason ||
    (!queueSelection.length
      ? hasNothingToRun &&
        (settings.batch_mode ? hasReadableTaskMedia : selectedMedia?.probe_status !== 'failed')
        ? nothingToRunReason
        : unreadableTaskMedia.length
          ? preparingNote({ media: unreadableTaskMedia[0] })
          : 'Select a compatible item before starting.'
      : unreadyMedia
        ? scopeHint
        : sizeProblemQueue ||
          removeProblemQueue ||
          (hasNothingToRun ? nothingToRunReason : tailBlockReason))
  );
}

export function allBlockReason({
  headBlockReason,
  queueableMedia,
  queueHasNothingToRun,
  hasReadableTaskMedia,
  nothingToRunReason,
  unreadableTaskMedia,
  allUnready,
  sizeProblemAll,
  removeProblemAll = '',
  tailBlockReason,
}: {
  headBlockReason: string;
  queueableMedia: readonly MediaItem[];
  queueHasNothingToRun: boolean;
  hasReadableTaskMedia: boolean;
  nothingToRunReason: string;
  unreadableTaskMedia: readonly MediaItem[];
  allUnready: ProbeMedia | undefined;
  sizeProblemAll: string;
  removeProblemAll?: string;
  tailBlockReason: string;
}) {
  return (
    headBlockReason ||
    (!queueableMedia.length
      ? queueHasNothingToRun && hasReadableTaskMedia
        ? nothingToRunReason
        : unreadableTaskMedia.length
          ? preparingNote({ media: unreadableTaskMedia[0] })
          : queueHasNothingToRun
            ? nothingToRunReason
            : 'Select a compatible item before starting.'
      : allUnready
        ? preparingNote({ media: allUnready })
        : sizeProblemAll ||
          removeProblemAll ||
          (queueHasNothingToRun ? nothingToRunReason : tailBlockReason))
  );
}

export function allBlockedCandidate({
  scopeChoice,
  canStartAll,
  canPrepareAll,
  booting,
  activeDownload,
  preparing,
  downloadStatus,
  downloadFailureLine,
  allTitle,
  allBlockReason,
}: {
  scopeChoice: boolean;
  canStartAll: boolean;
  canPrepareAll: boolean;
  booting: boolean;
  activeDownload: string;
  preparing: boolean;
  downloadStatus: Pick<DownloadLine, 'title'> | null;
  downloadFailureLine: { title: string } | null;
  allTitle: string;
  allBlockReason: string;
}) {
  return scopeChoice &&
    !canStartAll &&
    !canPrepareAll &&
    !booting &&
    !activeDownload &&
    !preparing &&
    !downloadStatus &&
    !downloadFailureLine
    ? allTitle || allBlockReason
    : '';
}

export function allBlockedNote({
  allBlockedCandidate,
  idleSummary,
  effectiveStatusDetail,
  hasNothingToRun,
  nothingToRunReason,
}: {
  allBlockedCandidate: string;
  idleSummary: string;
  effectiveStatusDetail: string;
  hasNothingToRun: boolean;
  nothingToRunReason: string;
}) {
  return allBlockedCandidate &&
    !(idleSummary && idleSummary.includes(allBlockedCandidate)) &&
    allBlockedCandidate !== effectiveStatusDetail &&
    !(hasNothingToRun && allBlockedCandidate === nothingToRunReason)
    ? allBlockedCandidate
    : '';
}
