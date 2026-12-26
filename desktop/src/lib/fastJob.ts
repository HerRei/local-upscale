import type { CapabilityInfo } from './types';

/** Delay before showing any progress bar / working dot for a freshly started job (FINAL U1). */
export const PROGRESS_INDICATOR_DELAY_MS = 500;

/** Delay before showing progress percentages or ETA for a freshly started job (FINAL U1). */
export const PROGRESS_NUMBERS_DELAY_MS = 1000;

/** Delay after the engine's save-start status before showing `Saving…` and disabling Cancel (FINAL U3). */
export const SAVING_TITLE_DELAY_MS = 300;

/** The engine is still starting for job admission until it reports its hardware. */
export function isEngineBootingWorker(
  worker: string | undefined,
  capabilities?: CapabilityInfo,
): boolean {
  return (
    worker === 'starting' ||
    worker === 'negotiating' ||
    worker === 'restarting' ||
    // engine_info can arrive before capabilities_info. Match CapabilityInfo::detecting.
    (worker === 'ready' &&
      capabilities?.system_ram_total === 0 &&
      capabilities.devices.length === 1 &&
      capabilities.devices[0].name === 'CPU · detecting hardware')
  );
}

/**
 * Strip any trailing ETA clause (numeric or "measuring…") from a running status detail line so no
 * ETA flashes before the 1 s threshold or while saving.
 */
export function stripEtaDetail(detail: string): string {
  return detail
    .replace(/ · ETA(?: ≈)? (?:\d+\s*d \d+\s*h|\d+\s*h \d+\s*(?:min|m)|\d+:\d{2}|\d+\s*s)$/, '')
    .replace(/ · ETA: measuring first (?:tile|clip)…$/, '');
}

/**
 * Resolve on the first task after the current frame paints, so a UI swap (Start -> Cancel) is
 * painted before a host invoke runs (FINAL U1).
 */
export function afterPaint(): Promise<void> {
  if (typeof requestAnimationFrame !== 'function') return Promise.resolve();
  return new Promise((resolve) => {
    requestAnimationFrame(() => {
      setTimeout(resolve, 0);
    });
  });
}
