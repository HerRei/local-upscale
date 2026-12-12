import { stepLabel, type StepNameSettings } from './jobSteps';
import { queueModelState } from './queue-timing';
import type { JobRecord, JobStep } from './types';

/** How long after the user last used the list it keeps its scroll position. */
export const FOLLOW_IDLE_MS = 10_000;

/** A finished picture counts as part of the current run when its job was queued within this
 *  many milliseconds of a job that still waits or runs (a batch is queued in one go). */
const SAME_RUN_MS = 600_000;

const INFLIGHT = ['queued', 'starting', 'running', 'cancelling'];

/** From this progress on the work is done and the file is being written. */
export const SAVING_FROM = 99.5;
export const isSaving = (progress: number): boolean => progress >= SAVING_FROM;

export interface RowRun {
  kind: 'idle' | 'queued' | 'running' | 'done';
  /** The running job's own progress, 0 to 100; null while it is not known yet. */
  progress: number | null;
  /** The short status the row shows; empty when the row has none to add. */
  text: string;
  /** What the status said before it was shortened: model, queue length. */
  title: string;
}

const idle: RowRun = { kind: 'idle', progress: null, text: '', title: '' };

export function formatTook(seconds: number | undefined): string {
  if (!seconds || !Number.isFinite(seconds) || seconds <= 0) return '';
  const total = Math.max(1, Math.round(seconds));
  return total >= 60 ? `${Math.floor(total / 60)} min ${total % 60} s` : `${total} s`;
}

/** Extract the short "Stopped, kept …" summary stored on a kept-partial job, or empty. */
export function keptPartialLabel(error: string | undefined): string {
  if (!error || !error.startsWith('Stopped, kept ')) return '';
  const dot = error.indexOf('. ');
  return dot >= 0 ? error.slice(0, dot) : error;
}

export interface ActiveJobLive {
  /** Live step percent (`runtime.progress`) of the active job, 0 to 100. */
  progress?: number;
  /** Live steps (`runtime.job_steps`) of the active job. */
  steps?: readonly JobStep[];
  /** Settings used to format the active step name in the row tooltip. */
  stepNameSettings?: StepNameSettings;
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

/** The state of one picture's row in the Inputs list, from the snapshot's jobs and live active state. */
export function rowRun(
  jobs: JobRecord[],
  mediaId: string,
  activeJobId: string,
  live?: ActiveJobLive,
): RowRun {
  const own = jobs.filter((job) => job.media_id === mediaId);
  return rowRunFor(
    own,
    mediaId,
    activeJobId,
    (createdAt) =>
      jobs.some(
        (job) =>
          INFLIGHT.includes(job.status) && Math.abs(job.created_at - createdAt) <= SAME_RUN_MS,
      ),
    live,
  );
}

function rowRunFor(
  own: JobRecord[],
  mediaId: string,
  activeJobId: string,
  hasRecentWork: (createdAt: number) => boolean,
  live?: ActiveJobLive,
): RowRun {
  const inflight = own.filter((job) => INFLIGHT.includes(job.status));
  if (inflight.length) {
    const first = own[0];
    const isVideo = first?.media_kind === 'video';
    const detail = isVideo
      ? (inflight.find((job) => job.id === activeJobId) ?? inflight[0]).status
      : queueModelState(own, mediaId, activeJobId);
    const baseTitle = detail.charAt(0).toUpperCase() + detail.slice(1);
    const running =
      inflight.find((job) => job.id === activeJobId) ??
      inflight.find((job) => job.status !== 'queued');
    if (!running) return { kind: 'queued', progress: null, text: 'Queued', title: baseTitle };
    const isActive = Boolean(activeJobId && running.id === activeJobId);
    const steps = isActive ? (live?.steps ?? []) : [];
    const stepIndex = steps.length >= 2 ? activeStepIndex(steps) : -1;
    const liveTitle = stepIndex >= 0 ? stepLabel(steps, live?.stepNameSettings, isVideo) : '';
    const title = liveTitle || baseTitle;
    if (running.status === 'cancelling')
      return { kind: 'running', progress: null, text: 'Stopping…', title };
    const rawProgress = isActive && live?.progress !== undefined ? live.progress : running.progress;
    const known =
      (running.status === 'running' || (isActive && live?.progress !== undefined)) &&
      rawProgress > 0;
    const progress = known ? Math.min(100, Math.max(0, rawProgress)) : null;
    if (progress !== null && isSaving(progress))
      return { kind: 'running', progress: 100, text: 'Saving…', title };
    if (stepIndex >= 0) {
      const prefix = `Step ${stepIndex + 1} of ${steps.length}`;
      return {
        kind: 'running',
        progress,
        text: progress === null ? prefix : `${prefix} · ${Math.round(progress)}%`,
        title,
      };
    }
    return {
      kind: 'running',
      progress,
      text: progress === null ? 'Running' : `Running · ${Math.round(progress)}%`,
      title,
    };
  }
  let latest: JobRecord | undefined;
  for (const job of own) if (!latest || job.created_at > latest.created_at) latest = job;
  if (latest?.status !== 'completed') return idle;
  const batchActive = hasRecentWork(latest.created_at);
  if (!batchActive) return idle;
  const took = formatTook(latest.elapsed_seconds);
  const kept = keptPartialLabel(latest.error);
  if (kept) {
    return { kind: 'done', progress: null, text: kept, title: took ? `${kept} · ${took}` : '' };
  }
  return { kind: 'done', progress: null, text: took ? `Done · ${took}` : 'Done', title: '' };
}

export interface QueueRowState {
  run: RowRun;
  worked: boolean;
  failed: JobRecord | undefined;
  interrupted: JobRecord | undefined;
  cancelled: JobRecord | undefined;
}

export const EMPTY_QUEUE_ROW: QueueRowState = {
  run: idle,
  worked: false,
  failed: undefined,
  interrupted: undefined,
  cancelled: undefined,
};

export function interruptedReason(error?: string): string {
  if (!error || error === 'The desktop host stopped before the job finished.') {
    return 'LocalSR closed before this job finished.';
  }
  return error;
}

const RAW_FFMPEG_STDERR =
  /\[[\w.,/#-]+\s*@\s*0x[0-9a-f]+\]|Conversion failed!|Error (?:while )?(?:opening|initializing) (?:encoder|output stream)/i;

/**
 * Turns a raw worker/FFmpeg failure into one plain sentence for visible status text and tooltips,
 * leaving full logs for the log/diagnostics view. Plain human messages pass through untouched.
 */
export function plainFailureReason(error?: string): string {
  const trimmed = (error ?? '').trim();
  if (!trimmed) return '';
  const externalFfmpeg = /^External FFmpeg failed during ([^:]+):/i.exec(trimmed);
  if (externalFfmpeg) {
    const stage = externalFfmpeg[1].toLowerCase();
    if (stage.includes('encode')) {
      return 'FFmpeg could not encode the video; try another codec or format.';
    }
    if (stage.includes('decode')) {
      return 'FFmpeg could not read the source video.';
    }
    return 'FFmpeg could not finish exporting the video.';
  }
  if (RAW_FFMPEG_STDERR.test(trimmed)) {
    const beforeBracket = trimmed.split(RAW_FFMPEG_STDERR)[0]?.trim() ?? '';
    const cleaned = beforeBracket.replace(/[:;\s]+$/, '');
    if (cleaned && !/^(?:ffmpeg|external ffmpeg)/i.test(cleaned)) {
      const sentence = cleaned.split(/\r?\n/)[0].trim();
      if (sentence) return /[.!?]$/.test(sentence) ? sentence : `${sentence}.`;
    }
    return 'Could not export the video with the chosen codec or format.';
  }
  if (/Traceback \(most recent call last\):/.test(trimmed)) {
    const lines = trimmed
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    const last = lines.at(-1)?.replace(/^[A-Za-z_][\w.]*Error:\s*/, '') ?? '';
    return last || 'Could not finish the job.';
  }
  if (/[\r\n]/.test(trimmed)) {
    const first = trimmed
      .split(/\r?\n/)
      .map((line) => line.trim())
      .find(Boolean);
    return first ?? '';
  }
  return trimmed;
}

/** Calculate each row once, sharing the index of jobs and the current batch's times. */
export function queueRowStates(
  jobs: JobRecord[],
  activeJobId: string,
  engineJobIds: string[],
  live?: ActiveJobLive,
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
  for (const [id, own] of groups) {
    let latest: JobRecord | undefined;
    for (const job of own) if (!latest || job.created_at > latest.created_at) latest = job;
    rows.set(id, {
      run: rowRunFor(own, id, activeJobId, hasRecentWork, live),
      worked: own.some(
        (job) =>
          ['starting', 'running', 'cancelling'].includes(job.status) ||
          (engineIds.has(job.id) && INFLIGHT.includes(job.status)),
      ),
      failed: latest?.status === 'failed' ? latest : undefined,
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
): { mediaId: string; state: QueueRowState } | undefined {
  if (!activeJobId) return undefined;
  const mediaId = jobs.find((job) => job.id === activeJobId)?.media_id;
  if (mediaId === undefined) return undefined;
  const base = rows.get(mediaId) ?? EMPTY_QUEUE_ROW;
  return { mediaId, state: { ...base, run: rowRun(jobs, mediaId, activeJobId, live) } };
}

const sameRun = (left: RowRun, right: RowRun): boolean =>
  left.kind === right.kind &&
  left.progress === right.progress &&
  left.text === right.text &&
  left.title === right.title;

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

export const CANNOT_REMOVE = 'Cannot remove while it is running. Cancel the run instead.';

/** A picture the engine works on (or already holds in its batch) stays in the list until
 *  its run is cancelled or done; the others can be removed while a queue runs. */
export function beingWorkedOn(jobs: JobRecord[], mediaId: string, engineJobIds: string[]): boolean {
  return jobs.some(
    (job) =>
      job.media_id === mediaId &&
      (['starting', 'running', 'cancelling'].includes(job.status) ||
        (engineJobIds.includes(job.id) && INFLIGHT.includes(job.status))),
  );
}
