import { writable } from 'svelte/store';
import type { SpeedProbeProgress } from './types';

/** The host runs one probe at a time; remember which control started it. */
export const measurement = writable<{ scope: string; id: string; pending: boolean } | null>(null);
export const measurementAnnouncement = writable('');
export const measurementOutcome = writable<{ scope: string; progress: SpeedProbeProgress } | null>(
  null,
);

export function partialMeasurement(
  progress: SpeedProbeProgress | undefined,
  name: (id: string) => string,
): string {
  if (!progress || progress.state !== 'done') return '';
  const missing = progress.items.find((item) => item.state === 'missing');
  if (!missing) return '';
  const measured = progress.items.filter((item) => item.state === 'measured').length;
  return `${measured} of ${progress.items.length} models measured today. ${name(missing.model_id)} is not downloaded, so its time stays an estimate.`;
}
