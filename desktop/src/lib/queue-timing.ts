import { formatNumber, translate, type Translator } from './i18n';
import type { AppSnapshot, JobRecord } from './types';

const positive = (value: number | null | undefined): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value > 0;

/** Estimates use real timings for the same saved workflow/device, never the
 * inspector's currently selected model or an unrelated benchmark score. The engine owns
 * the running job's remaining time; this only scales a typical speed to the queued jobs. */
export function queueTiming(
  snapshot: AppSnapshot,
  live?: { remaining: number | null; elapsed: number },
  tr: Translator = translate,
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
  const unknownItems =
    durations.filter((value) => value === null).length + Number(currentSeconds === null);
  const knownSeconds =
    (currentSeconds ?? 0) + durations.reduce<number>((sum, value) => sum + (value ?? 0), 0);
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
    nextSeconds: durations[0],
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
