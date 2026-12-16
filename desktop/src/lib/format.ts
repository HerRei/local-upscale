import {
  formatBytes as formatBytesIntl,
  formatDuration as formatDurationIntl,
} from './i18n/format';

export function formatBytes(bytes: number, decimals?: number, locale?: string): string {
  return formatBytesIntl(bytes, decimals, locale);
}

export function formatDuration(seconds: number, locale?: string): string {
  return formatDurationIntl(seconds, locale);
}

export function formatVideoClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  const total = Math.round(seconds);
  if (total >= 3600) {
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

/** Timeline end label: rounds to the nearest second so e.g. 11.6 s reads 0:12 (W-22 #10). */
export function formatTimelineEnd(seconds: number, fractional = false): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  if (fractional) return `${seconds.toFixed(2)} s`;
  return formatVideoClock(seconds);
}

/**
 * A duration as a rating says it, coarser than a countdown: whole seconds to ten, steps of
 * five to a minute, whole minutes to an hour, then hours and steps of ten minutes. `≈` leads
 * every figure; under a second is "under 1 s". `perFrame` gives one decimal under ten seconds.
 */
export function formatRoughDuration(seconds: number, perFrame = false): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  if (perFrame && seconds < 9.95) return `≈ ${Math.max(0.1, Math.round(seconds * 10) / 10)} s`;
  if (seconds < 1) return 'under 1 s';
  if (seconds < 9.5) return `≈ ${Math.round(seconds)} s`;
  if (seconds < 57.5) return `≈ ${Math.round(seconds / 5) * 5} s`;
  if (seconds / 60 < 59.5) return `≈ ${Math.max(1, Math.round(seconds / 60))} min`;
  const minutes = Math.round(seconds / 600) * 10;
  const hours = Math.floor(minutes / 60);
  return `≈ ${hours} h${minutes % 60 ? ` ${minutes % 60} min` : ''}`;
}

/** The same duration spoken: "about 12 seconds", "about 1 minute", "about 1 hour 20 minutes". */
export function spokenRoughDuration(seconds: number, perFrame = false): string {
  const written = formatRoughDuration(seconds, perFrame);
  if (!written) return '';
  if (written === 'under 1 s') return 'under 1 second';
  const [, amount, unit, rest] = /^≈ (\d+(?:\.\d)?) (s|min|h)(?: (\d+) min)?$/.exec(written) ?? [];
  const plural = (count: string, one: string): string =>
    `${count} ${one}${count === '1' ? '' : 's'}`;
  if (unit === 's') return `about ${plural(amount, 'second')}`;
  if (unit === 'min') return `about ${plural(amount, 'minute')}`;
  return `about ${plural(amount, 'hour')}${rest ? ` ${plural(rest, 'minute')}` : ''}`;
}
