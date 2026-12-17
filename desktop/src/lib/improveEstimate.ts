import { writable } from 'svelte/store';
import { translate, type Translator } from './i18n';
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
  tr: Translator = translate,
): string {
  if (!progress || progress.state !== 'done') return '';
  const missing = progress.items.find((item) => item.state === 'missing');
  if (!missing) return '';
  const measured = progress.items.filter((item) => item.state === 'measured').length;
  return tr('estimate.improve.partialTooltip', {
    measured,
    total: progress.items.length,
    model: name(missing.model_id),
  });
}
