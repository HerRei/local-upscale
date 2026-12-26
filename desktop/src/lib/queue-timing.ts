import { formatNumber, translate, type Translator } from './i18n';
import type { AppSnapshot, JobRecord } from './types';

const positive = (value: number | null | undefined): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value > 0;

/** A longer pause between two looks means the window did not run: the computer slept, the app
 * was frozen, or a hidden window's timers were stopped (Windows and Linux WebViews may do that).
 * While a queue runs and the window shows, it looks at least once a second. The host's awake
 * clock (`host_awake_seconds`, from each change answer) then gives back the awake time of such a pause. */
export const ASLEEP_GAP_SECONDS = 15;
/** The finished jobs the queue's own speed is taken over, and the fewest that make one. */
const THROUGHPUT_JOBS = 12;
const THROUGHPUT_MIN_JOBS = 3;

/**
 * How fast this queue run is getting through its work, from the jobs it finished: the time
 * between finished jobs over the work they held, per workload. A whole job is the unit, so the
 * speed does not swing with a job's steps or tiles, and the time the window was asleep is not
 * counted (A2-07).
 */
export class QueueThroughput {
  private awake = 0;
  private lastLook: number | null = null;
  private lastDone: number | null = null;
  private seen = new Set<string>();
  private primed = false;
  private done = new Map<string, { seconds: number; units: number }[]>();
  private activeId = '';
  private activeSince = 0;
  private hostReading: number | null = null;
  private hostReadingAwake = 0;

  /** Take the jobs as they are at `now` (seconds on a steady clock). `hostAwake` is the host's
   * awake clock (`host_awake_seconds`, from each change answer), when the host sends one. */
  observe(jobs: JobRecord[], activeId: string, now: number, hostAwake?: number | null): void {
    if (this.lastLook !== null) {
      const gap = now - this.lastLook;
      if (gap > 0 && gap <= ASLEEP_GAP_SECONDS) this.awake += gap;
    }
    this.lastLook = now;
    if (typeof hostAwake === 'number' && Number.isFinite(hostAwake)) {
      // The host's clock stops while the computer sleeps but runs while the window's timers
      // do not, so a new reading tells how much awake time passed since the last one.
      if (this.hostReading !== null && hostAwake > this.hostReading)
        this.awake = Math.max(this.awake, this.hostReadingAwake + hostAwake - this.hostReading);
      if (hostAwake !== this.hostReading) {
        this.hostReading = hostAwake;
        this.hostReadingAwake = this.awake;
      }
    }
    const idle = !activeId && !jobs.some((job) => job.status === 'queued');
    const completed: JobRecord[] = [];
    for (const job of jobs) {
      if (job.status !== 'completed' || this.seen.has(job.id)) continue;
      this.seen.add(job.id);
      if (this.primed) completed.push(job);
    }
    if (idle) {
      // The run is over: the next one measures itself again.
      this.done.clear();
      this.lastDone = null;
    } else if (completed.length > 0) {
      // The first job of a run also loaded its model: it only starts the clock. When a hidden
      // window misses the first completions together, none of that batch has a baseline before
      // it, so the clock starts once after the whole batch.
      if (this.lastDone !== null) {
        const elapsed = this.awake - this.lastDone;
        const measured = completed.filter(
          (job): job is JobRecord & { work_key: string; work_units: number } =>
            Boolean(job.work_key) && positive(job.work_units),
        );
        const keys = new Set(measured.map((job) => job.work_key));
        if (measured.length === completed.length && keys.size === 1) {
          const totalUnits = measured.reduce((sum, job) => sum + job.work_units, 0);
          const key = measured[0].work_key;
          const list = this.done.get(key) ?? [];
          for (const job of [...measured].reverse()) {
            list.push({
              seconds: elapsed * (job.work_units / totalUnits),
              units: job.work_units,
            });
            if (list.length > THROUGHPUT_JOBS) list.shift();
          }
          this.done.set(key, list);
        }
      }
      this.lastDone = this.awake;
    }
    this.primed = true;
    if (activeId !== this.activeId) {
      this.activeId = activeId;
      this.activeSince = this.awake;
    }
  }

  /** Seconds per unit of `key`'s work in this run, or null before enough jobs finished. */
  rate(key: string | undefined): number | null {
    const list = key ? this.done.get(key) : undefined;
    if (!list || list.length < THROUGHPUT_MIN_JOBS) return null;
    const seconds = list.reduce((sum, item) => sum + item.seconds, 0);
    const units = list.reduce((sum, item) => sum + item.units, 0);
    return seconds > 0 && units > 0 ? seconds / units : null;
  }

  /** The time the running job has run while the window was awake. */
  activeSeconds(): number {
    return this.awake - this.activeSince;
  }
}

/** Estimates use real timings for the same saved workflow/device, never the
 * inspector's currently selected model or an unrelated benchmark score. The engine owns
 * the running job's remaining time; this only scales a typical speed to the queued jobs.
 * Once the run has finished a few jobs of a workload, its own speed (`throughput`) times
 * the work left gives that workload's part of the whole-queue time. */
export function queueTiming(
  snapshot: AppSnapshot,
  live?: { remaining: number | null; elapsed: number },
  tr: Translator = translate,
  throughput?: QueueThroughput,
) {
  const active = snapshot.jobs.find((job) => job.id === snapshot.runtime.active_job_id);
  if (
    !active ||
    ['cancelling', 'cancelled', 'failed', 'interrupted'].includes(active.status) ||
    snapshot.runtime.status_title === 'Cancelling'
  )
    return null;
  const queued = snapshot.jobs.filter((job) => job.status === 'queued').reverse();
  if (!queued.length) return null;
  const rates = new Map<string, number>();
  // The host works out each workload's typical speed from its recent runs (never the latest
  // alone, never a different model, device or settings).
  for (const job of snapshot.jobs) {
    if (job.work_key && positive(job.seconds_per_unit) && !rates.has(job.work_key))
      rates.set(job.work_key, job.seconds_per_unit);
  }
  // The window passes the counted-down values, which move between the engine's reports.
  const liveRemaining = live ? live.remaining : snapshot.runtime.estimated_remaining_seconds;
  const elapsed = Math.max(0, live ? live.elapsed : snapshot.runtime.elapsed_seconds);
  if (active.work_key && positive(active.work_units) && positive(liveRemaining)) {
    // The engine's estimate covers the whole job, so what has run plus what remains is its
    // length, whatever the stages weigh. Keep an earlier typical speed through early warm-up
    // (under 10 %), then blend toward the live speed through 25 % so queued estimates follow
    // progress instead of staying frozen on a stale historical rate.
    const liveRate = (elapsed + liveRemaining) / active.work_units;
    const prior = rates.get(active.work_key);
    if (prior === undefined || snapshot.runtime.progress >= 25) {
      rates.set(active.work_key, liveRate);
    } else if (snapshot.runtime.progress >= 10) {
      const share = (snapshot.runtime.progress - 10) / 15;
      rates.set(active.work_key, prior + (liveRate - prior) * share);
    }
  }
  const estimate = (job: JobRecord): number | null => {
    if (job.status === 'queued' && positive(job.estimate?.seconds)) return job.estimate.seconds;
    const rate = job.work_key ? rates.get(job.work_key) : undefined;
    return positive(rate) && positive(job.work_units) ? rate * job.work_units : null;
  };
  const activeEstimate = estimate(active);
  // An estimate that the running job has already used up is no estimate.
  const left = activeEstimate === null ? 0 : activeEstimate - elapsed;
  const currentSeconds = positive(liveRemaining) ? liveRemaining : left > 0 ? left : null;
  const durations = queued.map(estimate);
  // The run's own speed, where it has one: per job, so it does not swing with each step.
  const runRate = (item: JobRecord) =>
    throughput && positive(item.work_units) ? throughput.rate(item.work_key) : null;
  const activeRate = runRate(active);
  const activeLength = activeRate === null ? null : activeRate * (active.work_units ?? 0);
  const activeLeft =
    activeLength === null
      ? currentSeconds
      : Math.max(activeLength * 0.05, activeLength - throughput!.activeSeconds());
  const queueDurations = queued.map((item, index) => {
    const rate = runRate(item);
    return rate === null ? durations[index] : rate * (item.work_units ?? 0);
  });
  const unknownItems =
    queueDurations.filter((value) => value === null).length + Number(activeLeft === null);
  const knownSeconds =
    (activeLeft ?? 0) + queueDurations.reduce<number>((sum, value) => sum + (value ?? 0), 0);
  // Several runs of one image share a file name; then the model tells them apart.
  const next = queued[0];
  const sameImage = [active, ...queued].filter((job) => job.media_id === next.media_id).length;
  return {
    currentSeconds,
    nextName: next.chained_from
      ? tr('queue.timing.nextChained', {
          media: next.media_name,
          label: next.label || tr('statusBar.action.upscale'),
        })
      : sameImage > 1 && next.model_label
        ? `${next.media_name} · ${next.model_label}`
        : next.media_name,
    nextSeconds: queueDurations[0],
    queueSeconds: unknownItems ? null : knownSeconds,
    knownSeconds,
    unknownItems,
    itemCount: queued.length + 1,
  };
}

/** "Running SwinIR · 2 queued": the active job first, then this image's queue. */
export function queueModelState(
  jobs: JobRecord[],
  mediaId: string,
  activeJobId: string,
  tr: Translator = translate,
): string {
  const inflight = jobs.filter(
    (job) =>
      job.media_id === mediaId &&
      ['queued', 'starting', 'running', 'cancelling'].includes(job.status),
  );
  const active =
    inflight.find((job) => job.id === activeJobId) ??
    inflight.find((job) => job.status !== 'queued');
  const queued = inflight.filter((job) => job.status === 'queued').length;
  const fmtCount = formatNumber(queued, { useGrouping: false });
  if (active) {
    const baseLabel = active.model_label || tr('queue.timing.modelFallback');
    const label = active.chained_from
      ? tr('queue.row.chainedUpscale', { label: baseLabel })
      : baseLabel;
    if (active.status === 'cancelling') {
      return queued
        ? tr('queue.timing.cancellingModelQueued', { label, count: fmtCount })
        : tr('queue.timing.cancellingModel', { label });
    }
    return queued
      ? tr('queue.timing.runningModelQueued', { label, count: fmtCount })
      : tr('queue.timing.runningModel', { label });
  }
  return queued > 1
    ? tr('queue.timing.queuedCount', { count: fmtCount })
    : tr('queue.timing.queued');
}
