import { backendDetail, backendTitle } from './backendText';
import { paintedSteps } from './fixRows';
import { formatNumber, translate, type Translator } from './i18n';
import { effectiveSettings } from './ownSettings';
import { activeStepStages } from './plan';
import { plainError } from './plainError';
import { stepLabel, type StepNameSettings } from './jobSteps';
import { queueModelState } from './queue-timing';
import { deriveStartFlags } from './startInput';
import type { StepDefinition } from './steps';
import { timeText } from './timeText';
import type { CatalogVideoModel, JobRecord, JobStep, MediaItem, UiSettings } from './types';
import { hidesVideoSteps } from './videoEngines';

export const photoRuns = (
  media: MediaItem,
  paintOnly: boolean,
  currentSettings: Pick<UiSettings, 'task' | 'step_stages'>,
  temporalVideo: boolean,
  steps?: readonly StepDefinition[],
): boolean =>
  !paintOnly ||
  activeStepStages(currentSettings, temporalVideo, steps, paintedSteps(media)).length > 0;

export interface MediaRunOptions {
  /** Whether frame interpolation is supported by the active engine. */
  interpolationSupported?: boolean;
  /** Available catalog video models, used to resolve `keeps_steps` on temporal engines. */
  videoModels?: readonly Pick<CatalogVideoModel, 'model_id' | 'keeps_steps'>[];
  /** Custom step registry (tests). */
  steps?: readonly StepDefinition[];
}

/**
 * Whether `media` is eligible to run under its own effective settings (`effectiveSettings(shared, media)`),
 * evaluating paint-only and temporal-video exclusions per row rather than from the selected item.
 */
export function mediaRuns(
  media: MediaItem,
  sharedSettings: UiSettings,
  options?: MediaRunOptions,
): boolean {
  const itemSettings = effectiveSettings(sharedSettings, media);
  const { usingTemporalVideo, noRestoreModel, audioDisabled } = deriveStartFlags(
    itemSettings,
    media.has_audio !== false,
  );
  const videoModel = options?.videoModels?.find(
    (model) => model.model_id === itemSettings.selected_video_model_id,
  );
  const temporalHidesSteps = hidesVideoSteps(usingTemporalVideo, videoModel);
  const preservingHdr =
    itemSettings.task === 'video' &&
    itemSettings.video_hdr_mode === 'preserve' &&
    !temporalHidesSteps &&
    Boolean(media.hdr_format);
  const hasVideoOnlyWork =
    itemSettings.task === 'video' &&
    ((Boolean(itemSettings.deflicker) && !preservingHdr) ||
      ((itemSettings.video_interpolation ?? 'off') !== 'off' &&
        (options?.interpolationSupported ?? true)) ||
      (Boolean(itemSettings.video_clean_audio) && !audioDisabled));
  const paintOnly =
    noRestoreModel &&
    !hasVideoOnlyWork &&
    activeStepStages(itemSettings, temporalHidesSteps, options?.steps, []).length === 0 &&
    activeStepStages(itemSettings, temporalHidesSteps, options?.steps).length > 0;
  return photoRuns(media, paintOnly, itemSettings, temporalHidesSteps, options?.steps);
}

/** How long after the user last used the list it keeps its scroll position. */
export const FOLLOW_IDLE_MS = 10_000;

/** A finished picture counts as part of the current run when its job was queued within this
 *  many milliseconds of a job that still waits or runs (a batch is queued in one go). */
const SAME_RUN_MS = 600_000;

const INFLIGHT = ['queued', 'starting', 'running', 'cancelling'];

/** From this progress on the work is done and the file is being written. */
export const SAVING_FROM = 99.5;
export const isSaving = (progress: number): boolean => progress >= SAVING_FROM;

/** One line of the state under a file's name: a file with several unfinished jobs has one each. */
export interface RowLine {
  text: string;
  title: string;
  waiting?: boolean;
}

/** A file shows at most this many lines; the jobs beyond them fold into one (EQ-3). */
export const MAX_ROW_LINES = 4;

export interface RowRun {
  kind: 'idle' | 'queued' | 'running' | 'done';
  /** The lines of a row with a waiting job or several jobs; `text` is the first of them. Empty
   *  for a row with nothing to say or only a finished job. */
  lines: RowLine[];
  /** The running job's own progress, 0 to 100; null while it is not known yet. */
  progress: number | null;
  /** The short status the row shows; empty when the row has none to add. */
  text: string;
  /** What the status said before it was shortened: model, queue length. */
  title: string;
}

const idle: RowRun = { kind: 'idle', lines: [], progress: null, text: '', title: '' };

/** The place of each waiting job among all waiting jobs, in queue order. Uses the host's
 *  `queue_position` when present; otherwise falls back to creation time and reverse snapshot
 *  order (the host lists the newest job first). */
export function waitingOrder(jobs: JobRecord[]): Map<string, { i: number; n: number }> {
  const waiting = jobs
    .map((job, index) => ({ job, index }))
    .filter(({ job }) => job.status === 'queued')
    .sort((a, b) => {
      if (a.job.queue_position !== undefined && b.job.queue_position !== undefined) {
        return a.job.queue_position - b.job.queue_position || b.index - a.index;
      }
      return a.job.created_at - b.job.created_at || b.index - a.index;
    });
  return new Map(waiting.map(({ job }, k) => [job.id, { i: k + 1, n: waiting.length }]));
}

/** Host failure text for a chained upscale skipped because its edit failed (C10 / W-13). */
export const CHAINED_EDIT_FAILED = 'Not started: the edit failed.';

const RETRYABLE_QUEUE_ERROR_CODES = new Set(['source_changed', 'path_not_allowed', 'cannot_run']);

/** Whether a failed queue row offers an inline `Try again` action (R2-7: only the three retryable codes). */
export function isRetryableQueueFailure(
  job: Pick<JobRecord, 'error_code' | 'chained_from' | 'error'> | undefined,
): boolean {
  if (!job?.error_code) return false;
  if (job.chained_from && job.error === CHAINED_EDIT_FAILED) return false;
  return RETRYABLE_QUEUE_ERROR_CODES.has(job.error_code);
}

/** Short row label for a chained upscale job (`Upscale 2× · after the edit`). */
export function chainedUpscaleLabel(job: JobRecord, tr: Translator = translate): string {
  return tr('queue.row.chainedUpscale', {
    label: job.label || tr('statusBar.action.upscale'),
  });
}

/** What a job is called inside a row: `Edit "label"` always for an edit; a chained upscale always
 *  names its edit; an upscale or a restore only when its file has another job, so a plain queue
 *  reads as it always did. */
function kindMarker(job: JobRecord, several: boolean, tr: Translator): string {
  if (job.kind === 'edit')
    return job.label
      ? tr('queue.row.editQuoted', { label: job.label })
      : tr('statusBar.action.edit');
  if (job.chained_from) return chainedUpscaleLabel(job, tr);
  if (!several) return '';
  if (job.kind === 'restore') return job.label || tr('statusBar.action.restore');
  if (job.kind === 'upscale') return job.label || tr('statusBar.action.upscale');
  return '';
}

export function formatTook(seconds: number | undefined, tr: Translator = translate): string {
  if (!seconds || !Number.isFinite(seconds) || seconds <= 0) return '';
  const total = Math.max(1, Math.round(seconds));
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  return total >= 60
    ? tr('benchmark.share.durationMinutesSeconds', {
        minutes: fmtInt(Math.floor(total / 60)),
        seconds: fmtInt(total % 60),
      })
    : tr('benchmark.share.durationSeconds', { seconds: fmtInt(total) });
}

/** Extract the short "Stopped, kept …" summary stored on a kept-partial job, or empty. */
export function keptPartialLabel(error: string | undefined, tr: Translator = translate): string {
  if (!error || !error.startsWith('Stopped, kept ')) return '';
  const dot = error.indexOf('. ');
  return backendTitle(dot >= 0 ? error.slice(0, dot) : error, tr);
}

export interface ActiveJobLive {
  /** Live step percent (`runtime.progress`) of the active job, 0 to 100. */
  progress?: number;
  /** Live steps (`runtime.job_steps`) of the active job. */
  steps?: readonly JobStep[];
  /** Settings used to format the active step name in the row tooltip. */
  stepNameSettings?: StepNameSettings;
  /** Whether progress numbers (%) may be shown (>= 1 s elapsed). Defaults to true. */
  showProgressNumbers?: boolean;
  /** Job IDs whose `Saving…` threshold (300 ms from write start) has elapsed. */
  savingJobIds?: ReadonlySet<string>;
}

function activeStepIndex(steps: readonly JobStep[]): number {
  const runningIndex = steps.findIndex((step) => step.state === 'running');
  if (runningIndex >= 0) return runningIndex;
  for (let index = steps.length - 1; index >= 0; index -= 1) {
    const state = steps[index].state;
    if (state === 'done' || state === 'skipped') return index;
  }
  return -1;
}

/** Whether the current run involves more than one job (single job keeps % in the bar only). */
function isMultiJobRun(jobs: JobRecord[], activeJobId: string): boolean {
  const inflight = jobs.filter((job) => INFLIGHT.includes(job.status));
  if (inflight.length > 1) return true;
  const active = inflight.find((job) => job.id === activeJobId) ?? inflight[0];
  if (!active || !Number.isFinite(active.created_at)) return false;
  return jobs.some(
    (job) =>
      job.id !== active.id &&
      job.media_id !== active.media_id &&
      (job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled') &&
      Number.isFinite(job.created_at) &&
      Math.abs(job.created_at - active.created_at) <= SAME_RUN_MS,
  );
}

/** The state of one picture's row in the Inputs list, from the snapshot's jobs and live active state. */
export function rowRun(
  jobs: JobRecord[],
  mediaId: string,
  activeJobId: string,
  live?: ActiveJobLive,
  tr: Translator = translate,
): RowRun {
  const own = jobs.filter((job) => job.media_id === mediaId);
  return rowRunFor(
    own,
    mediaId,
    activeJobId,
    waitingOrder(jobs),
    (createdAt) =>
      jobs.some(
        (job) =>
          INFLIGHT.includes(job.status) && Math.abs(job.created_at - createdAt) <= SAME_RUN_MS,
      ),
    live,
    isMultiJobRun(jobs, activeJobId),
    tr,
  );
}

function localizedJobStatus(status: string, tr: Translator): string {
  switch (status) {
    case 'queued':
      return tr('queue.timing.status.queued');
    case 'starting':
      return tr('queue.timing.status.starting');
    case 'running':
      return tr('queue.row.running');
    case 'cancelling':
      return tr('native.tray.action.cancelling');
    default:
      return status.charAt(0).toUpperCase() + status.slice(1);
  }
}

function rowRunFor(
  own: JobRecord[],
  mediaId: string,
  activeJobId: string,
  order: Map<string, { i: number; n: number }>,
  hasRecentWork: (createdAt: number) => boolean,
  live?: ActiveJobLive,
  showRowPercent = true,
  tr: Translator = translate,
): RowRun {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const inflight = own.filter((job) => INFLIGHT.includes(job.status));
  if (inflight.length) {
    const first = own[0];
    const isVideo = first?.media_kind === 'video';
    const baseTitle = isVideo
      ? localizedJobStatus(
          (inflight.find((job) => job.id === activeJobId) ?? inflight[0]).status,
          tr,
        )
      : (() => {
          const detail = queueModelState(own, mediaId, activeJobId, tr);
          return detail === tr('queue.timing.queued') ? tr('queue.timing.status.queued') : detail;
        })();
    const running =
      inflight.find((job) => job.id === activeJobId) ??
      inflight.find((job) => job.status !== 'queued');
    // A file with several unfinished jobs, or an edit, says which job each line is.
    const several = inflight.length > 1;
    const waiting = inflight
      .filter((job) => job !== running && job.status === 'queued')
      .sort((a, b) => (order.get(a.id)?.i ?? 0) - (order.get(b.id)?.i ?? 0));
    const waitingLine = (job: JobRecord): RowLine => {
      const place = order.get(job.id);
      const marker = kindMarker(job, several, tr);
      const head = place
        ? tr('queue.row.waitingOf', { index: fmtInt(place.i), total: fmtInt(place.n) })
        : tr('modelLibrary.download.waiting');
      return {
        text: marker ? `${head} · ${marker}` : head,
        title: [
          job.kind === 'edit'
            ? tr('queue.row.waitingEditTitle', { head, label: job.label ?? '' })
            : job.chained_from
              ? `${head} · ${chainedUpscaleLabel(job, tr)}`
              : baseTitle,
          job.estimate ? timeText(job.estimate, { form: 'line' }).title : '',
        ]
          .filter(Boolean)
          .join(' · '),
        waiting: true,
      };
    };
    const withLines = (row: Omit<RowRun, 'lines'>): RowRun => {
      const all: RowLine[] = [
        ...(row.kind === 'queued' ? [] : [{ text: row.text, title: row.title }]),
      ];
      for (const job of waiting) all.push(waitingLine(job));
      if (all.length <= MAX_ROW_LINES) return { ...row, lines: all };
      const folded = all.slice(0, MAX_ROW_LINES);
      const rest = waiting.slice(folded.length - (row.kind === 'queued' ? 0 : 1));
      folded.push({
        text: tr('queue.row.moreWaiting', { count: fmtInt(rest.length) }),
        title: rest.map((job) => job.label || job.media_name).join(', '),
        waiting: true,
      });
      return { ...row, lines: folded };
    };
    if (!running) {
      const row = withLines({ kind: 'queued', progress: null, text: '', title: baseTitle });
      return { ...row, text: row.lines[0]?.text ?? tr('modelLibrary.download.waiting') };
    }
    const isActive = Boolean(activeJobId && running.id === activeJobId);
    const steps = isActive ? (live?.steps ?? []) : [];
    const stepIndex = steps.length >= 2 ? activeStepIndex(steps) : -1;
    const liveTitle = stepIndex >= 0 ? stepLabel(steps, live?.stepNameSettings, isVideo) : '';
    const title = liveTitle || baseTitle;
    const jobSaving =
      live?.savingJobIds !== undefined ? live.savingJobIds.has(running.id) : undefined;
    if (jobSaving === true)
      return withLines({
        kind: 'running',
        progress: 100,
        text: tr('common.savingEllipsis'),
        title,
      });
    if (running.status === 'cancelling')
      return withLines({
        kind: 'running',
        progress: null,
        text: tr('statusBar.stopping'),
        title,
      });
    const rawProgress = isActive && live?.progress !== undefined ? live.progress : running.progress;
    const known =
      (running.status === 'running' || (isActive && live?.progress !== undefined)) &&
      rawProgress > 0;
    const progress = known ? Math.min(100, Math.max(0, rawProgress)) : null;
    if (jobSaving === undefined && progress !== null && isSaving(progress))
      return withLines({
        kind: 'running',
        progress: 100,
        text: tr('common.savingEllipsis'),
        title,
      });
    const allowPercent = showRowPercent && (live?.showProgressNumbers ?? true);
    const pctNum = allowPercent && progress !== null ? fmtInt(Math.round(progress)) : '';
    const pctText = pctNum ? `${pctNum}%` : '';
    if (stepIndex >= 0) {
      const prefix = tr('queue.row.stepOf', {
        step: fmtInt(stepIndex + 1),
        total: fmtInt(steps.length),
      });
      return withLines({
        kind: 'running',
        progress,
        text: pctText ? `${prefix} · ${pctText}` : prefix,
        title,
      });
    }
    if (running.kind === 'edit') {
      const words = running.label ? `"${running.label}"` : '';
      const text = [tr('statusBar.action.edit'), pctText, words].filter(Boolean).join(' · ');
      return withLines({ kind: 'running', progress, text, title });
    }
    if (running.chained_from) {
      const text = [chainedUpscaleLabel(running, tr), pctText].filter(Boolean).join(' · ');
      return withLines({ kind: 'running', progress, text, title });
    }
    return withLines({
      kind: 'running',
      progress,
      text: pctNum ? tr('queue.row.runningPercent', { percent: pctNum }) : tr('queue.row.running'),
      title,
    });
  }
  let latest: JobRecord | undefined;
  for (const job of own) if (!latest || job.created_at > latest.created_at) latest = job;
  if (latest?.status !== 'completed') return idle;
  const batchActive = hasRecentWork(latest.created_at);
  if (!batchActive) return idle;
  const took = formatTook(latest.elapsed_seconds, tr);
  const kept = keptPartialLabel(latest.error, tr);
  if (kept) {
    return {
      kind: 'done',
      lines: [],
      progress: null,
      text: kept,
      title: took ? `${kept} · ${took}` : '',
    };
  }
  return {
    kind: 'done',
    lines: [],
    progress: null,
    text: took ? tr('queue.row.doneTook', { duration: took }) : tr('settings.footer.done'),
    title: '',
  };
}

export interface QueueRowState {
  run: RowRun;
  worked: boolean;
  failed: JobRecord | undefined;
  chainedFailed?: JobRecord | undefined;
  interrupted: JobRecord | undefined;
  cancelled: JobRecord | undefined;
}

export const EMPTY_QUEUE_ROW: QueueRowState = {
  run: idle,
  worked: false,
  failed: undefined,
  chainedFailed: undefined,
  interrupted: undefined,
  cancelled: undefined,
};

/** What the host stores on a job whose engine the system killed for memory (`EngineCrash`). */
export const ENGINE_MEMORY_REASON = 'ran out of memory, try Safe memory or a smaller tile';

export function interruptedReason(error?: string, tr: Translator = translate): string {
  if (!error || error === 'The desktop host stopped before the job finished.') {
    return tr('queue.row.interruptedClosed');
  }
  return backendDetail(error, tr);
}

/** The row's badge for an interrupted job: a job the engine ran out of memory on says so. */
export function interruptedLabel(error?: string, tr: Translator = translate): string {
  return error?.trim() === ENGINE_MEMORY_REASON
    ? tr('queue.row.outOfMemory')
    : tr('queue.row.interrupted');
}

/**
 * Plain text for a failed job (status text, tooltips); empty when there is no reason. The wording
 * lives in `plainError`.
 */
export function plainFailureReason(error?: string): string {
  if (!(error ?? '').trim()) return '';
  return plainError(error).message;
}

/** Calculate each row once, sharing the index of jobs and the current batch's times. */
export function queueRowStates(
  jobs: JobRecord[],
  activeJobId: string,
  engineJobIds: string[],
  live?: ActiveJobLive,
  tr: Translator = translate,
  /**
   * Section previews (a few seconds of a video, run from the viewer): a stopped or failed one
   * has its own state in the Section bar and does not mark the whole video's row.
   */
  previewJobIds: ReadonlySet<string> = new Set(),
): Map<string, QueueRowState> {
  const groups = new Map<string, JobRecord[]>();
  const times: number[] = [];
  const engineIds = new Set(engineJobIds);
  for (const job of jobs) {
    const own = groups.get(job.media_id);
    if (own) own.push(job);
    else groups.set(job.media_id, [job]);
    if (INFLIGHT.includes(job.status) && Number.isFinite(job.created_at))
      times.push(job.created_at);
  }
  times.sort((a, b) => a - b);
  const order = waitingOrder(jobs);
  const hasRecentWork = (createdAt: number): boolean => {
    if (!Number.isFinite(createdAt)) return false;
    let left = 0;
    let right = times.length;
    while (left < right) {
      const middle = Math.floor((left + right) / 2);
      if (times[middle] < createdAt) left = middle + 1;
      else right = middle;
    }
    return (
      (left < times.length && Math.abs(times[left] - createdAt) <= SAME_RUN_MS) ||
      (left > 0 && Math.abs(times[left - 1] - createdAt) <= SAME_RUN_MS)
    );
  };
  const rows = new Map<string, QueueRowState>();
  const multiJob = isMultiJobRun(jobs, activeJobId);
  for (const [id, own] of groups) {
    let latest: JobRecord | undefined;
    for (const job of own) {
      if (previewJobIds.has(job.id)) continue;
      if (!latest || job.created_at > latest.created_at) latest = job;
    }
    let failed = latest?.status === 'failed' ? latest : undefined;
    let chainedFailed: JobRecord | undefined;
    if (failed?.chained_from) {
      const parent = own.find((job) => job.id === failed!.chained_from && job.status === 'failed');
      if (parent) {
        chainedFailed = failed;
        failed = parent;
      }
    } else if (failed) {
      chainedFailed = own.find((job) => job.chained_from === failed!.id && job.status === 'failed');
    }
    rows.set(id, {
      run: rowRunFor(own, id, activeJobId, order, hasRecentWork, live, multiJob, tr),
      worked: own.some(
        (job) =>
          ['starting', 'running', 'cancelling'].includes(job.status) ||
          (engineIds.has(job.id) && INFLIGHT.includes(job.status)),
      ),
      failed,
      chainedFailed,
      interrupted: latest?.status === 'interrupted' ? latest : undefined,
      cancelled: latest?.status === 'cancelled' ? latest : undefined,
    });
  }
  return rows;
}

/**
 * The row of the active job's picture with its live progress and step. Live state changes only
 * that row, so the other rows can come from `queueRowStates` without it and stay as they are
 * while a job runs.
 */
export function liveQueueRow(
  jobs: JobRecord[],
  rows: Map<string, QueueRowState>,
  activeJobId: string,
  live: ActiveJobLive,
  tr: Translator = translate,
): { mediaId: string; state: QueueRowState } | undefined {
  if (!activeJobId) return undefined;
  const mediaId = jobs.find((job) => job.id === activeJobId)?.media_id;
  if (mediaId === undefined) return undefined;
  const base = rows.get(mediaId) ?? EMPTY_QUEUE_ROW;
  return { mediaId, state: { ...base, run: rowRun(jobs, mediaId, activeJobId, live, tr) } };
}

const sameRun = (left: RowRun, right: RowRun): boolean =>
  left.kind === right.kind &&
  left.progress === right.progress &&
  left.text === right.text &&
  left.title === right.title &&
  left.lines.length === right.lines.length &&
  left.lines.every(
    (line, index) =>
      line.text === right.lines[index].text && line.title === right.lines[index].title,
  );

/**
 * `next`, with each row that reads the same as in `previous` replaced by the previous object,
 * so a list that compares rows by identity redraws only the rows that changed.
 */
export function keepSameRows(
  previous: Map<string, QueueRowState> | undefined,
  next: Map<string, QueueRowState>,
): Map<string, QueueRowState> {
  if (!previous) return next;
  for (const [id, row] of next) {
    const before = previous.get(id);
    if (
      before &&
      before.worked === row.worked &&
      before.failed === row.failed &&
      before.chainedFailed === row.chainedFailed &&
      before.interrupted === row.interrupted &&
      before.cancelled === row.cancelled &&
      sameRun(before.run, row.run)
    ) {
      next.set(id, before);
    }
  }
  return next;
}

/** The list follows the work only while the user has left it alone. */
export const followAllowed = (lastUserAt: number, now: number): boolean =>
  now - lastUserAt >= FOLLOW_IDLE_MS;

/** The engine has started processing this picture or already holds it in a batch. */
export function beingWorkedOn(jobs: JobRecord[], mediaId: string, engineJobIds: string[]): boolean {
  return jobs.some(
    (job) =>
      job.media_id === mediaId &&
      (['starting', 'running', 'cancelling'].includes(job.status) ||
        (engineJobIds.includes(job.id) && INFLIGHT.includes(job.status))),
  );
}
