import type { JobRecord } from './types';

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
export const jobCountText = (n: number): string => `${n} ${n === 1 ? 'job' : 'jobs'}`;

/**
 * The job of this run for `media` that equals the job the panel would queue now (C31), or none.
 * The host says so with `queue_match`. Without it the window uses what it knows: the recipe key
 * of each job it queued itself, then the kind of any other job, and for an edit its words.
 * Only a waiting or running job counts: doing a finished photo again is new work.
 */
export function queueMatch(
  media: { id: string; kind: string; queue_match?: 'waiting' | 'running' | 'ended' | null },
  jobs: JobRecord[],
  recorded: Map<string, Set<string>>,
  key: string,
  task: QueueTask,
  label: string,
): 'waiting' | 'running' | 'ended' | null {
  if (media.queue_match !== undefined) return media.queue_match;
  const own = jobs.filter((job) => job.media_id === media.id && OPEN.includes(job.status));
  if (!own.length) return null;
  const keys = recorded.get(media.id);
  for (const job of own) {
    const state = job.status === 'running' ? 'running' : 'waiting';
    if (keys) {
      if (keys.has(key)) return state;
      continue;
    }
    if (job.kind) {
      if (job.kind !== task) continue;
      if (task === 'edit' && job.label !== label) continue;
      return state;
    }
    // A host that names no kind: a picture's job is the same work, an edit is never guessed.
    if (task !== 'edit' && (task === 'video') === (job.media_kind === 'video')) return state;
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
): { pair: boolean; rest?: string } {
  if (files <= 1 || n === 0 || (n === 1 && openIsNew)) return { pair: false };
  return { pair: true, rest: n === files ? `Add all ${n}` : `Add ${n} to queue` };
}
