import { formatRoughDuration } from './format';
import type { Estimate } from './types';

export interface TimeText {
  text: string;
  label: string;
  title: string;
  spoken: string;
  improve: Estimate['improve'];
}

/** Read older hosts' scalar answers as a whole-job measurement. */
export function asEstimate(value: Estimate | number | null | undefined): Estimate | null {
  if (typeof value === 'number') {
    return Number.isFinite(value) && value > 0
      ? {
          seconds: value,
          low: value,
          high: value,
          source: 'job',
          measured_at: null,
          parts: [],
          whole_job: true,
        }
      : null;
  }
  return value && Number.isFinite(value.seconds) && value.seconds >= 0 ? value : null;
}

const ESTIMATE_SOURCE_RANK: Record<Estimate['source'], number> = {
  job: 0,
  probe: 1,
  benchmark: 1,
  anchor: 2,
  shared: 3,
  catalog: 4,
};

/** Combine two sequential estimates (e.g. an edit and its chained upscale) into one total. */
export function combineEstimates(
  first: Estimate | null | undefined,
  second: Estimate | null | undefined,
): Estimate | null {
  if (!first) return null;
  if (!second) return first;
  const source =
    ESTIMATE_SOURCE_RANK[second.source] > ESTIMATE_SOURCE_RANK[first.source]
      ? second.source
      : first.source;
  const measuredAt =
    first.measured_at != null && second.measured_at != null
      ? Math.min(first.measured_at, second.measured_at)
      : (first.measured_at ?? second.measured_at ?? null);
  return {
    seconds: first.seconds + second.seconds,
    low: first.low + second.low,
    high: first.high + second.high,
    source,
    measured_at: measuredAt,
    parts: [...(first.parts ?? []), ...(second.parts ?? [])],
    whole_job: Boolean(first.whole_job && second.whole_job),
    device_name: first.device_name || second.device_name,
    class_name: first.class_name || second.class_name,
    shared_count: first.shared_count ?? second.shared_count,
    improve: first.improve ?? second.improve,
  };
}

function dateText(seconds: number | null | undefined, spoken = false): string {
  if (!seconds || !Number.isFinite(seconds)) return '';
  const date = new Date(seconds * 1000);
  if (Number.isNaN(date.getTime())) return '';
  const now = new Date();
  if (date.toDateString() === now.toDateString()) return 'today';
  return new Intl.DateTimeFormat('en-GB', {
    day: 'numeric',
    month: spoken ? 'long' : 'short',
    ...(date.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}),
  }).format(date);
}

function roundedBound(value: number, direction: 'down' | 'up', frames: boolean): number {
  if (frames && value < 10) return Math[direction === 'down' ? 'floor' : 'ceil'](value * 10) / 10;
  if (value < 1) return direction === 'down' ? value : 1;
  const step = value < 10 ? 1 : value < 60 ? 5 : value < 3600 ? 60 : 600;
  return Math.max(
    frames ? 0.1 : 1,
    Math[direction === 'down' ? 'floor' : 'ceil'](value / step) * step,
  );
}
function duration(seconds: number, frames: boolean): string {
  return formatRoughDuration(seconds, frames).replace(/^≈ /, '');
}
function spokenDuration(text: string): string {
  return text.replace(/\b(\d+(?:\.\d+)?) (s|min|h)\b/g, (_, n: string, unit: string) => {
    const word = unit === 's' ? 'second' : unit === 'min' ? 'minute' : 'hour';
    return `${n} ${word}${n === '1' ? '' : 's'}`;
  });
}

/** One presentation for host estimates. Numbers from old hosts remain supported. */
export function timeText(
  value: Estimate | number | null | undefined,
  options: {
    form: 'line' | 'cell';
    frames?: boolean;
    count?: number;
    kind?: string;
    modelName?: (id: string) => string;
    deviceName?: string;
  } = {
    form: 'line',
  },
): TimeText {
  const estimate = asEstimate(value);
  if (!estimate)
    return {
      text: 'No time yet',
      label: '',
      title: `LocalSR has not timed this on ${options.deviceName || 'this device'} yet.`,
      spoken: 'No time yet',
      improve: undefined,
    };
  const frames = Boolean(options.frames);
  const rough = estimate.source === 'catalog';
  let figure = duration(Math.max(estimate.seconds, 0.1), frames);
  if (
    rough &&
    Number.isFinite(estimate.low) &&
    Number.isFinite(estimate.high) &&
    estimate.low > 0 &&
    estimate.high > 0
  ) {
    const low = duration(roundedBound(estimate.low, 'down', frames), frames);
    const high = duration(roundedBound(estimate.high, 'up', frames), frames);
    if (low === high) figure = low;
    else {
      const lowMatch = /^(\d+(?:\.\d+)?) (s|min|h)$/.exec(low);
      const highMatch = /^(\d+(?:\.\d+)?) (s|min|h)$/.exec(high);
      figure =
        lowMatch && highMatch && lowMatch[2] === highMatch[2]
          ? `${lowMatch[1]} to ${high}`
          : `${low} to ${high}`;
    }
  }
  const prefix = figure.startsWith('under ') ? '' : options.form === 'line' ? 'about ' : '≈ ';
  const count =
    options.count && options.count > 1 ? ` for ${options.count} ${options.kind ?? 'photos'}` : '';
  const text = `${prefix}${figure}${count}`;
  const date = dateText(estimate.measured_at);
  const weakest = (estimate.parts ?? []).find((part) => part.source === estimate.source);
  const stale = weakest?.stale;
  const device = estimate.device_name || 'this device';
  const modelName = options.modelName ?? ((id: string) => id);
  let label = '';
  let title = '';
  if (stale && date) {
    label = `last measured ${date}`;
    title =
      stale === 'version'
        ? `Measured on ${date}, before an update. Improve estimate measures it again.`
        : `Last measured on ${date}. Improve estimate measures it again.`;
  } else if (rough) {
    label = 'rough estimate';
    title = `A rough estimate for ${estimate.class_name || 'this computer'}.`;
    if (estimate.improve?.seconds)
      title += ` Improve estimate measures it in ${formatRoughDuration(estimate.improve.seconds).replace('≈ ', 'about ')}.`;
  } else if (estimate.source === 'anchor') {
    label = 'estimate';
    title = `Estimated from how fast ${weakest?.anchor_model_id ? modelName(weakest.anchor_model_id) : 'another model'} ran here${date ? ` on ${date}` : ''}.`;
  } else if (estimate.source === 'shared') {
    label = 'estimate';
    title = `Estimated from ${estimate.shared_count === undefined ? '' : `${estimate.shared_count} `}shared results for ${estimate.class_name || 'this computer'}.`;
  } else if (estimate.source === 'job' && (estimate.whole_job || (weakest?.samples ?? 1) >= 2)) {
    title = `From your own jobs on ${device}${date ? `, last on ${date}` : ''}.`;
  } else {
    label = date ? `measured ${date}` : 'measured';
    title =
      estimate.source === 'job'
        ? `Measured in one of your jobs on ${device}${date ? (date === 'today' ? ' today' : ` on ${date}`) : ''}.`
        : `Measured on ${device}${date ? (date === 'today' ? ' today' : ` on ${date}`) : ''}.`;
  }
  const parts = (estimate.parts ?? []).filter((part) => part.model_id);
  if (new Set(parts.map((part) => part.source)).size > 1) {
    const details = parts.slice(0, 4).map((part) => {
      const day = dateText(part.measured_at);
      const basis =
        part.source === 'catalog'
          ? 'rough estimate'
          : part.source === 'anchor' || part.source === 'shared'
            ? 'estimate'
            : day
              ? `measured ${day}`
              : 'measured';
      return `${modelName(part.model_id)} ${basis}`;
    });
    title += ` ${details.join('; ')}.`;
  }
  const spokenDate = dateText(estimate.measured_at, true);
  const spokenLabel =
    (label && date && spokenDate ? label.replace(date, spokenDate) : label) ||
    (estimate.source === 'job' ? 'from your jobs' : '');
  return {
    text,
    label,
    title,
    spoken: `${figure.startsWith('under ') ? '' : 'about '}${spokenDuration(figure)}${count}${spokenLabel ? `, ${spokenLabel}` : ''}`,
    improve: estimate.improve,
  };
}
