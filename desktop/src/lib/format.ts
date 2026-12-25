import {
  formatBytes as formatBytesIntl,
  formatDuration as formatDurationIntl,
  formatNumber,
} from './i18n/format';
import { translate, type MessageKey, type Translator } from './i18n';

export function formatBytes(bytes: number, decimals?: number, locale?: string): string {
  return formatBytesIntl(bytes, decimals, locale);
}

export type TimeUnit = 's' | 'min' | 'h' | 'd';

const TIME_UNIT_KEYS: Record<TimeUnit, MessageKey> = {
  s: 'estimate.time.unitSecond',
  min: 'estimate.time.unitMinute',
  h: 'estimate.time.unitHour',
  d: 'estimate.time.unitDay',
};

/** A figure and its time unit in the language of the window: `14 min`, `14 分钟`. */
export function timeAmount(amount: string, unit: TimeUnit, tr: Translator = translate): string {
  return `${amount} ${tr(TIME_UNIT_KEYS[unit])}`;
}

/** The unit marks of a duration written with `s`, `min`, `h` and `d` (`1 h 20 min`), in the
 * language of the window. Every shown duration goes through this or {@link timeAmount}. */
export function localTimeUnits(text: string, tr: Translator = translate): string {
  return text.replace(/\b(\d+(?:[.,]\d+)?) (s|min|h|d)\b/g, (_, amount: string, unit: TimeUnit) =>
    timeAmount(amount, unit, tr),
  );
}

export function formatDuration(seconds: number, locale?: string): string {
  return localTimeUnits(formatDurationIntl(seconds, locale));
}

/** A video's length: a clip under a second keeps its hundredths, so one frame never reads
 *  `0 s` (GUI test R2 B2-10). */
export function formatClipLength(seconds: number, locale?: string): string {
  if (Number.isFinite(seconds) && seconds > 0 && seconds < 0.995) {
    return `${formatNumber(Math.round(seconds * 100) / 100, { maximumFractionDigits: 2 }, locale)} s`;
  }
  return formatDurationIntl(seconds, locale);
}

/**
 * `7.3 GB` with a no-break space, so a line that wraps never parts a size from its unit
 * (`7.3⏎GB download`). For text that is shown; titles and spoken names keep the plain space.
 */
export function keepUnits(text: string): string {
  return text.replace(/(\d) (B|KB|MB|GB|TB)(?![\p{L}\d])/gu, '$1\u00a0$2');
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
  if (fractional) return timeAmount(seconds.toFixed(2), 's');
  return formatVideoClock(seconds);
}

type RoughDurationParts =
  | { kind: 'under1' }
  | { kind: 's'; amount: number }
  | { kind: 'min'; amount: number }
  | { kind: 'h'; amount: number; rest: number };

function roughDurationParts(seconds: number, perFrame: boolean): RoughDurationParts | null {
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  if (perFrame && seconds < 9.95) {
    return { kind: 's', amount: Math.max(0.1, Math.round(seconds * 10) / 10) };
  }
  if (seconds < 1) return { kind: 'under1' };
  if (seconds < 9.5) return { kind: 's', amount: Math.round(seconds) };
  if (seconds < 57.5) return { kind: 's', amount: Math.round(seconds / 5) * 5 };
  if (seconds / 60 < 59.5) return { kind: 'min', amount: Math.max(1, Math.round(seconds / 60)) };
  const minutes = Math.round(seconds / 600) * 10;
  return { kind: 'h', amount: Math.floor(minutes / 60), rest: minutes % 60 };
}

/**
 * A duration as a rating says it, coarser than a countdown: whole seconds to ten, steps of
 * five to a minute, whole minutes to an hour, then hours and steps of ten minutes. `≈` leads
 * every figure; under a second is "under 1 s". `perFrame` gives one decimal under ten seconds.
 */
export function formatRoughDuration(
  seconds: number,
  perFrame = false,
  tr: Translator = translate,
): string {
  return localTimeUnits(plainRoughDuration(seconds, perFrame, tr), tr);
}

/** {@link formatRoughDuration} with the plain `s`, `min` and `h` marks, for code that reads the
 * figure back (timeText's ranges and spoken text) before it is shown. */
export function plainRoughDuration(
  seconds: number,
  perFrame = false,
  tr: Translator = translate,
): string {
  const parts = roughDurationParts(seconds, perFrame);
  if (!parts) return '';
  if (parts.kind === 'under1') return tr('modelLibrary.duration.underOneSecondShort');
  const fmt = (value: number) =>
    formatNumber(value, { useGrouping: false, maximumFractionDigits: 1 });
  if (parts.kind === 's') return `≈ ${fmt(parts.amount)} s`;
  if (parts.kind === 'min') return `≈ ${fmt(parts.amount)} min`;
  return `≈ ${fmt(parts.amount)} h${parts.rest ? ` ${fmt(parts.rest)} min` : ''}`;
}

/** The same duration spoken: "about 12 seconds", "about 1 minute", "about 1 hour 20 minutes". */
export function spokenRoughDuration(
  seconds: number,
  perFrame = false,
  tr: Translator = translate,
): string {
  const parts = roughDurationParts(seconds, perFrame);
  if (!parts) return '';
  if (parts.kind === 'under1') return tr('modelLibrary.duration.underOneSecondSpoken');
  const fmt = (value: number) =>
    formatNumber(value, { useGrouping: false, maximumFractionDigits: 1 });
  if (parts.kind === 's') {
    return tr('modelLibrary.duration.aboutSeconds', {
      count: parts.amount,
      formatted: fmt(parts.amount),
    });
  }
  if (parts.kind === 'min') {
    return tr('modelLibrary.duration.aboutMinutes', {
      count: parts.amount,
      formatted: fmt(parts.amount),
    });
  }
  if (parts.rest) {
    return tr('modelLibrary.duration.aboutHoursMinutes', {
      hours: tr('modelLibrary.duration.hoursPart', {
        count: parts.amount,
        formatted: fmt(parts.amount),
      }),
      minutes: tr('modelLibrary.duration.minutesPart', {
        count: parts.rest,
        formatted: fmt(parts.rest),
      }),
    });
  }
  return tr('modelLibrary.duration.aboutHours', {
    count: parts.amount,
    formatted: fmt(parts.amount),
  });
}

/**
 * `6400 × 4268 px` with no-break spaces, so a narrow label column wraps before the size and never
 * inside it (`to 6400 ×` / `4268 px`). Only the display changes; the text reads the same.
 */
export function keepSizeTogether(text: string): string {
  return text.replace(
    /(\d+) × (\d+)(?: (px))?/g,
    (_match, width: string, height: string, unit?: string) =>
      `${width}\u00a0×\u00a0${height}${unit ? `\u00a0${unit}` : ''}`,
  );
}
