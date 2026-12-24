import { timeAmount } from './format';
import { translate, type Translator } from './i18n';
import { jobFailureSentence } from './plainError';
import { plainFailureReason } from './rowRun';
import type { JobRecord, MediaItem, QueueSummary } from './types';

const INFLIGHT = ['queued', 'starting', 'running', 'cancelling'];

/** When the current queue run began: the oldest creation time among the jobs that wait or
 *  run, kept for as long as any do. A run ends when none is left; `previous` is the value
 *  from before the snapshot changed. */
export function queueRunSince(
  jobs: JobRecord[],
  previous: number | null,
  stopping = false,
): number | null {
  const open = jobs.filter((job) => INFLIGHT.includes(job.status));
  // A cancel the engine has not finished carrying out is still the same run.
  if (!open.length) return stopping ? previous : null;
  return previous ?? Math.min(...open.map((job) => job.created_at));
}

/** The pictures that have a job in the current run, whatever became of it (waiting, running,
 *  finished, failed or cancelled). Only the others are new input to add. */
export function mediaInRun(jobs: JobRecord[], since: number | null): Set<string> {
  if (since === null) return new Set();
  return new Set(jobs.filter((job) => job.created_at >= since).map((job) => job.media_id));
}

export type QueueTask = 'upscale' | 'restore' | 'edit' | 'video';

const OPEN = ['queued', 'starting', 'running'];

/** An edit's words in a row: the instruction trimmed, runs of white space made one space, cut
 *  to its first 40 characters; the ellipsis follows only when something was cut. */
export function editJobLabel(instruction: string): string {
  const text = instruction.replace(/\s+/g, ' ').trim();
  return text.length > 40 ? `${text.slice(0, 40)}…` : text;
}

/** `job` after a number wherever one file can stand behind several of them. */
export const jobCountText = (n: number, tr: Translator = translate): string =>
  tr('queueRun.jobCount', { count: n });

/** What the panel would queue now, in the words a job record carries (`label`, `model_name`). */
export interface WantedJob {
  /** The row label: an edit's instruction cut to 40 characters, `Upscale 4×`, `Restore`. */
  label: string;
  /** False when `label` was cut: two long instructions can share it, so it proves nothing. */
  exact: boolean;
  /** The catalog name of the primary model; empty when the panel does not know it. */
  model: string;
}

/** The label the host gives a photo job of this task and scale (`results::job_label`). */
export function photoJobLabel(task: QueueTask, scale: number): string {
  if (task === 'restore') return 'Restore';
  if (task === 'video') return 'Video';
  return scale >= 2 ? `Upscale ${scale}×` : 'Upscale';
}

/**
 * The job of this run for `mediaId` that equals the job the panel would queue now (C31), or
 * none. The host sends no `queue_match`, so the window works it out from what it has: the
 * recipe key of each job it queued itself, and for any other job its kind and label (and
 * model). A job it cannot prove equal is not a match: the host refuses a true duplicate, and
 * the refusal is shown. Only a waiting or running job counts: doing a finished photo again is
 * new work.
 */
export function queueMatch(
  mediaId: string,
  jobs: JobRecord[],
  recorded: Map<string, Set<string>>,
  key: string,
  task: QueueTask,
  wanted: WantedJob,
): 'waiting' | 'running' | null {
  const keys = recorded.get(mediaId);
  if (keys && !keys.has(key)) return null;
  let firstOpen: JobRecord | undefined;
  for (const job of jobs) {
    if (job.media_id !== mediaId || !OPEN.includes(job.status)) continue;
    firstOpen ??= job;
    const state = job.status === 'running' ? 'running' : 'waiting';
    if (keys) return state;
    if (job.kind) {
      if (job.kind !== task) continue;
      if (task === 'edit' && (!wanted.exact || job.label !== wanted.label)) continue;
      if (task !== 'edit' && task !== 'video' && job.label && job.label !== wanted.label) continue;
      if (task !== 'edit' && job.model_name && wanted.model && job.model_name !== wanted.model) {
        continue;
      }
      return state;
    }
    // A host that names no kind: a picture's job is the same work, an edit is never guessed.
    if (task !== 'edit' && (task === 'video') === (firstOpen.media_kind === 'video')) return state;
  }
  return null;
}

/** What the Add buttons say, for `files` of the task's kind and `n` that a press would add.
 *  One button, `Add to queue`, unless several files are listed and the open one is not the
 *  only one to add. */
export function addLabels(
  files: number,
  n: number,
  openIsNew: boolean,
  tr: Translator = translate,
): { pair: boolean; rest?: string } {
  if (files <= 1 || n === 0 || (n === 1 && openIsNew)) return { pair: false };
  return {
    pair: true,
    rest: n === files ? tr('queueRun.addAll', { count: n }) : tr('queueRun.addCount', { count: n }),
  };
}

/** Items in `media` that have no waiting or running job in the active queue (W-23). */
export function unqueued(media: readonly MediaItem[], jobs: readonly JobRecord[]): MediaItem[] {
  const since = queueRunSince([...jobs], null);
  if (since === null) return [...media];
  const covered = new Set<string>();
  for (const job of jobs) {
    if (INFLIGHT.includes(job.status) || job.created_at >= since) {
      covered.add(job.media_id);
    }
  }
  return media.filter((item) => !covered.has(item.id));
}

function formatSummaryDuration(seconds: number, tr: Translator): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  if (seconds < 1) return tr('modelLibrary.duration.underOneSecondShort');
  const total = Math.round(seconds);
  if (total < 60) return timeAmount(String(total), 's', tr);
  const totalMinutes = Math.round(total / 60);
  if (totalMinutes < 60) return timeAmount(String(totalMinutes), 'min', tr);
  const hours = Math.floor(totalMinutes / 60);
  const mins = totalMinutes % 60;
  return mins > 0
    ? `${timeAmount(String(hours), 'h', tr)} ${timeAmount(String(mins), 'min', tr)}`
    : timeAmount(String(hours), 'h', tr);
}

/**
 * One-line summary shown in the status bar after a queue of two or more jobs ends (W-26).
 * Parts with a count of 0 are omitted; order is done, failed, cancelled, skipped, time.
 */
export function queueSummary(
  summary: QueueSummary | undefined | null,
  tr: Translator = translate,
): string {
  if (!summary) return '';
  const parts: string[] = [];
  if (summary.done > 0) parts.push(tr('queueRun.summary.done', { count: summary.done }));
  if (summary.failed > 0) parts.push(tr('queueRun.summary.failed', { count: summary.failed }));
  if (summary.cancelled > 0)
    parts.push(tr('queueRun.summary.cancelled', { count: summary.cancelled }));
  if (summary.skipped > 0) parts.push(tr('queueRun.summary.skipped', { count: summary.skipped }));
  const time = formatSummaryDuration(summary.seconds, tr);
  if (time) parts.push(time);
  return parts.join(' · ');
}

/**
 * The second status line under the end summary (A2-14): the failed photo of the run that ended,
 * with the reason its row's Failed badge gives, or the first of several and how many others.
 * `since` is when that run began (`queueRunSince` while it ran); '' when none of it failed.
 */
export function queueFailureNote(
  jobs: readonly JobRecord[],
  since: number | null,
  tr: Translator = translate,
): string {
  if (since === null) return '';
  const failed = jobs
    .filter((job) => job.status === 'failed' && !job.section && job.created_at >= since)
    .sort((a, b) => a.created_at - b.created_at);
  const first = failed[0];
  if (!first) return '';
  const name = first.media_name;
  if (failed.length > 1) {
    return tr('queueRun.failedNote.several', { name, count: failed.length - 1 });
  }
  const reason =
    jobFailureSentence(first.error_code, { name }, tr) || plainFailureReason(first.error);
  return reason
    ? tr('queueRun.failedNote.oneWithReason', { name, reason })
    : tr('queueRun.failedNote.one', { name });
}

/**
 * Status note and Start-all tooltip wording when Start leaves one or more files out (W-26).
 */
export function skippedNote(
  reasons: readonly string[],
  noun: 'photo' | 'video' | 'file' = 'photo',
  tr: Translator = translate,
): string {
  const clean = reasons.map((reason) => reason.trim()).filter(Boolean);
  if (clean.length === 0) return '';
  const unique = new Set(clean);
  if (noun === 'video') {
    if (clean.length === 1 || unique.size === 1) {
      return tr('queueRun.skippedVideo', { count: clean.length, reason: clean[0] });
    }
    return tr('queueRun.skippedVideoManyVarious', { count: clean.length });
  }
  if (noun === 'file') {
    if (clean.length === 1 || unique.size === 1) {
      return tr('queueRun.skippedFile', { count: clean.length, reason: clean[0] });
    }
    return tr('queueRun.skippedFileManyVarious', { count: clean.length });
  }
  if (clean.length === 1 || unique.size === 1) {
    return tr('queueRun.skippedPhoto', { count: clean.length, reason: clean[0] });
  }
  return tr('queueRun.skippedPhotoManyVarious', { count: clean.length });
}
