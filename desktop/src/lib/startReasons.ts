import { backendDetail } from './backendText';
import type { DownloadLine } from './downloadSummary';
import type { EngineOffer } from './engines';
import { formatBytes } from './format';
import { cpuHint } from './hardwareRoutes';
import { translate, type Translator } from './i18n';
import type { PlanState } from './jobPlanClient';
import { probeErrorSentence } from './plainError';
import type { FfmpegPlatform } from './platform';
import type { AppSnapshot, JobRecord, MediaItem, UiSettings } from './types';
import { formatEngineStatus } from './workerEvents';

type ProbeMedia = Pick<MediaItem, 'name' | 'probe_status' | 'error' | 'probe_error_code'>;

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

export function formattedHardwareNote(
  { snapshot }: { snapshot: AppSnapshot },
  tr: Translator = translate,
) {
  return snapshot.runtime.active_job_id && snapshot.runtime.hardware_note
    ? (formatEngineStatus(snapshot.runtime.hardware_note, snapshot, tr) ?? '')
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

function activeEngineBackend(engines: AppSnapshot['engines']): string {
  if (!engines) return '';
  if (engines.active_backend) return engines.active_backend;
  return engines.installed.find((item) => item.active)?.backend ?? '';
}

export function hardwareHint(
  {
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
    snapshot: Pick<
      AppSnapshot,
      'runtime' | 'capabilities' | 'gpu_download_notice' | 'build' | 'engines'
    >;
    activeDownload: string;
    preparing: boolean;
    booting: boolean;
    lastFailure: string;
    downloadFailureLine: { title: string } | null;
    cudaUnavailableReason: string | null | undefined;
    engineOffer: Pick<EngineOffer, 'backend'> | null;
    settings: Pick<UiSettings, 'task' | 'device_id'>;
    platform: FfmpegPlatform;
  },
  tr: Translator = translate,
) {
  const cudaEngineActive = activeEngineBackend(snapshot.engines) === 'cuda';
  return snapshot.runtime.worker === 'ready' &&
    !snapshot.runtime.active_job_id &&
    !activeDownload &&
    !preparing &&
    !booting &&
    !lastFailure &&
    !downloadFailureLine &&
    snapshot.runtime.status_title !== 'Warning' &&
    snapshot.runtime.status_title !== tr('statusBar.status.warning')
    ? cudaUnavailableReason
      ? !cudaEngineActive || engineOffer || snapshot.gpu_download_notice
        ? null
        : { text: backendDetail(cudaUnavailableReason, tr), downloads: false }
      : settings.device_id === 'cpu' && Boolean(settings.task) && settings.task !== 'edit'
        ? cpuHint(snapshot.capabilities, platform, snapshot.build, tr)
        : null
    : null;
}

export function unreadyMedia({ media }: { media: readonly MediaItem[] }) {
  return media.find((media) => media.probe_status !== 'ready');
}

/**
 * Why Start waits for a file. A failure the host gave a code says the viewer's plain sentence,
 * so one problem has one text (GUI round 2, #26); other failures keep the name and the error.
 */
export function preparingNote({ media }: { media: ProbeMedia }, tr: Translator = translate) {
  if (media.probe_status !== 'failed')
    return tr('startReasons.preparingWait', { name: media.name });
  return media.probe_error_code === 'no_video' || media.probe_error_code === 'video_as_image'
    ? probeErrorSentence(media, tr)
    : tr('startReasons.preparingFailed', { name: media.name, error: media.error });
}

export function incompatibleNote(
  {
    settings,
    taskMedia,
    snapshot,
    queueableMedia,
  }: {
    settings: Pick<UiSettings, 'task'>;
    taskMedia: readonly MediaItem[];
    snapshot: Pick<AppSnapshot, 'media'>;
    queueableMedia: readonly MediaItem[];
  },
  tr: Translator = translate,
) {
  return settings.task && taskMedia.length < snapshot.media.length
    ? tr(
        settings.task === 'video'
          ? 'startReasons.incompatibleVideos'
          : 'startReasons.incompatibleImages',
        { count: queueableMedia.length },
      )
    : '';
}

export function scopeHint(
  {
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
  },
  tr: Translator = translate,
) {
  return unreadyMedia
    ? preparingNote({ media: unreadyMedia }, tr)
    : settings.batch_mode
      ? queueableMedia.length === 0 && runnableMedia.length > 0
        ? tr('startReasons.allAlreadyQueued', { count: runnableMedia.length })
        : incompatibleNote
      : selectedMedia && !mediaMatchesTask
        ? tr('startReasons.mismatch', {
            name: selectedMedia.name,
            task: settings.task || tr('startReasons.theChosenTask'),
          })
        : '';
}

export function mismatchNote(
  {
    selectedMedia,
    mediaMatchesTask,
    settings,
  }: {
    selectedMedia: ProbeMedia | undefined;
    mediaMatchesTask: boolean;
    settings: Pick<UiSettings, 'task'>;
  },
  tr: Translator = translate,
) {
  return selectedMedia && !mediaMatchesTask
    ? tr('startReasons.mismatch', {
        name: selectedMedia.name,
        task: settings.task || tr('startReasons.theChosenTask'),
      })
    : '';
}

export function singleHint(
  {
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
  },
  tr: Translator = translate,
) {
  return planState.status === 'error'
    ? tr('startReasons.planError')
    : sizeProblemQueue
      ? sizeProblemQueue
      : removeProblemQueue
        ? removeProblemQueue
        : hasNothingToRun
          ? nothingToRunReason
          : anyDownloadBlockingStart
            ? tr('startReasons.waitDownload')
            : snapshot.media.length < 2
              ? ''
              : unreadyMedia
                ? preparingNote({ media: unreadyMedia }, tr)
                : mismatchNote ||
                  (queueableMedia.length === 0 && runnableMedia.length > 0
                    ? tr('startReasons.allAlreadyQueued', { count: runnableMedia.length })
                    : canStart || canPrepare
                      ? incompatibleNote
                      : '');
}

export function oneTitle(
  {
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
  },
  tr: Translator = translate,
) {
  return planState.status === 'error'
    ? tr('startReasons.planError')
    : anyDownloadBlockingStart
      ? tr('startReasons.waitDownload')
      : sizeProblemOne
        ? sizeProblemOne
        : removeProblemOne
          ? removeProblemOne
          : oneUnready
            ? preparingNote({ media: oneUnready }, tr)
            : hasNothingToRun
              ? nothingToRunReason
              : mismatchNote ||
                (canPrepareOne
                  ? tr('startReasons.downloadsFirst', { size: formatBytes(downloads.bytes) })
                  : '');
}

export function skippedUnreadableNote(
  {
    snapshot,
    unreadableTaskMedia,
    queueableMedia,
  }: {
    snapshot: Pick<AppSnapshot, 'media' | 'runtime'>;
    unreadableTaskMedia: readonly MediaItem[];
    queueableMedia: readonly MediaItem[];
  },
  tr: Translator = translate,
) {
  return snapshot.media.length > 1 &&
    !snapshot.runtime.active_job_id &&
    unreadableTaskMedia.length > 0 &&
    queueableMedia.length > 0
    ? tr('startReasons.skippedUnreadable', { count: unreadableTaskMedia.length })
    : '';
}

export function hasReadableTaskMedia({ taskMedia }: { taskMedia: readonly MediaItem[] }) {
  return taskMedia.some((media) => media.probe_status !== 'failed');
}

export function allTitle(
  {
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
  },
  tr: Translator = translate,
) {
  const painted =
    editPaintedCount ?? queueableMedia.filter((media) => (media.step_areas?.edit ?? 0) > 0).length;
  const ownCount =
    ownSettingsCount ??
    (settings.task !== 'edit'
      ? queueableMedia.filter((media) => Boolean(media.own_settings)).length
      : 0);
  const ownNote =
    settings.task !== 'edit' && ownCount > 0 && queueableMedia.length > 0
      ? tr('startReasons.ownSettingsCount', { own: ownCount, total: queueableMedia.length })
      : '';
  const editPaintedNote =
    painted > 0 ? tr('startReasons.editBatchPainted', { count: painted }) : '';
  const editBatchTitle =
    settings.task === 'edit'
      ? [
          tr('startReasons.editBatchTitle', {
            count: queueableMedia.length,
            seed: settings.edit_seed,
          }),
          editPaintedNote,
        ]
          .filter(Boolean)
          .join(' ')
      : '';
  const readyBase = batchSkippedNote || skippedUnreadableNote || incompatibleNote || editBatchTitle;
  const readyTitle = [readyBase, ownNote].filter(Boolean).join(' ');
  return planState.status === 'error'
    ? tr('startReasons.planError')
    : anyDownloadBlockingStart
      ? tr('startReasons.waitDownload')
      : sizeProblemAll
        ? sizeProblemAll
        : removeProblemAll
          ? removeProblemAll
          : allUnready
            ? preparingNote({ media: allUnready }, tr)
            : queueHasNothingToRun && hasReadableTaskMedia
              ? nothingToRunReason
              : !queueableMedia.length && unreadableTaskMedia.length
                ? preparingNote({ media: unreadableTaskMedia[0] }, tr)
                : queueHasNothingToRun
                  ? nothingToRunReason
                  : canStartAll || canPrepareAll
                    ? readyTitle
                    : queueableMedia.length === 0 && runnableMedia.length > 0
                      ? tr('startReasons.allAlreadyQueued', { count: runnableMedia.length })
                      : '';
}

export function allPhrase(
  {
    startVerb,
    queueableMedia,
    skippedIds,
    settings,
  }: {
    startVerb: string;
    queueableMedia: readonly MediaItem[];
    skippedIds?: ReadonlySet<string>;
    settings: Pick<UiSettings, 'task'>;
  },
  tr: Translator = translate,
) {
  const count = skippedIds?.size
    ? queueableMedia.filter((media) => !skippedIds.has(media.id)).length
    : queueableMedia.length;
  const verb = startVerb === 'start video' ? 'upscale' : startVerb;
  void settings;
  if (verb === 'edit' || verb === tr('startReasons.verbEdit')) {
    return count <= 0 ? tr('startReasons.verbEdit') : tr('startReasons.allPhraseEdit', { count });
  }
  if (verb === 'restore' || verb === tr('startReasons.verbRestore')) {
    return count <= 0
      ? tr('startReasons.verbRestore')
      : tr('startReasons.allPhraseRestore', { count });
  }
  if (verb === 'upscale' || verb === tr('startReasons.verbUpscale')) {
    return count <= 0
      ? tr('startReasons.verbUpscale')
      : tr('startReasons.allPhraseUpscale', { count });
  }
  return count <= 0 ? verb : `${verb} all ${count}`;
}

export function lockReason({ cancelling }: { cancelling: boolean }, tr: Translator = translate) {
  return cancelling ? tr('startReasons.lockStopping') : tr('shell.enhance.lockedTitle');
}

export function headBlockReason(
  {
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
  },
  tr: Translator = translate,
) {
  return snapshot.runtime.active_job_id
    ? tr('startReasons.waitCurrentJob')
    : movingModels
      ? tr('startReasons.waitMovingModels')
      : anyDownloadBlockingStart
        ? tr('startReasons.waitDownload')
        : planState.status === 'error'
          ? tr('startReasons.planError')
          : planState.status === 'loading' && planState.first
            ? tr('enhance.panel.plan.workingOut')
            : snapshot.runtime.worker === 'failed' || snapshot.runtime.worker === 'unavailable'
              ? backendDetail(snapshot.runtime.status_detail?.trim() || '', tr) ||
                tr('startReasons.engineCouldNotStart')
              : !settings.task
                ? tr('startReasons.chooseTask')
                : '';
}

export function tailBlockReason(
  {
    editBlockReason,
    editReferenceReason,
    videoFormatBlockReason,
    settings,
    editInstructionReady,
    expanding = false,
    modelReady,
    fixesReady,
    interpolationReady,
    stepsReady,
    modelReason = '',
    hdrReason = '',
    audioReady = true,
  }: {
    editBlockReason: string;
    editReferenceReason: string;
    videoFormatBlockReason: string;
    settings: Pick<UiSettings, 'task'>;
    editInstructionReady: boolean;
    /** Edit › Mode = Expand: what is missing is the new size, not a prompt. */
    expanding?: boolean;
    modelReady: boolean;
    fixesReady: boolean;
    interpolationReady: boolean;
    stepsReady: boolean;
    /** Why the chosen, installed model cannot run here (device, memory, Labs off), if it can't. */
    modelReason?: string;
    /** Why the chosen model cannot keep HDR, while Keep HDR is on for an HDR video. */
    hdrReason?: string;
    /** Whether the Clean up audio model is installed (or not needed). */
    audioReady?: boolean;
  },
  tr: Translator = translate,
) {
  return (
    editBlockReason ||
    editReferenceReason ||
    videoFormatBlockReason ||
    (settings.task === 'edit' && !editInstructionReady
      ? expanding
        ? tr('startReasons.expandSetSizeFirst')
        : tr('startReasons.writePromptFirst')
      : !modelReady && modelReason
        ? modelReason
        : !modelReady || !fixesReady || !interpolationReady || !stepsReady
          ? tr('startReasons.chooseModels')
          : hdrReason ||
            (audioReady ? tr('startReasons.notReady') : tr('startReasons.downloadAudioModel')))
  );
}

export function startBlockReason(
  {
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
  },
  tr: Translator = translate,
) {
  return (
    headBlockReason ||
    (!queueSelection.length
      ? hasNothingToRun &&
        (settings.batch_mode ? hasReadableTaskMedia : selectedMedia?.probe_status !== 'failed')
        ? nothingToRunReason
        : unreadableTaskMedia.length
          ? preparingNote({ media: unreadableTaskMedia[0] }, tr)
          : tr('startReasons.selectCompatible')
      : unreadyMedia
        ? scopeHint
        : sizeProblemQueue ||
          removeProblemQueue ||
          (hasNothingToRun ? nothingToRunReason : tailBlockReason))
  );
}

export function allBlockReason(
  {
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
  },
  tr: Translator = translate,
) {
  return (
    headBlockReason ||
    (!queueableMedia.length
      ? queueHasNothingToRun && hasReadableTaskMedia
        ? nothingToRunReason
        : unreadableTaskMedia.length
          ? preparingNote({ media: unreadableTaskMedia[0] }, tr)
          : queueHasNothingToRun
            ? nothingToRunReason
            : tr('startReasons.selectCompatible')
      : allUnready
        ? preparingNote({ media: allUnready }, tr)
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
