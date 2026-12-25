import { localTimeUnits, plainRoughDuration } from './format';
import { translate, type MessageKey, type Translator } from './i18n';
import { formatDayMonth } from './i18n/format';
import type { Estimate } from './types';

export interface TimeText {
  text: string;
  bareText?: string;
  label: string;
  action?: 'benchmark';
  title: string;
  spoken: string;
  plainSpoken?: string;
  improve: Estimate['improve'];
}

// The host's hardware class ids (estimate.rs `hardware`), and the English names older hosts sent.
const HARDWARE_CLASS_KEYS = new Map<string, MessageKey>([
  ['cpu', 'estimate.class.cpu'],
  ['apple_m1_pro', 'estimate.class.appleM1Pro'],
  ['integrated_gpu', 'estimate.class.integratedGpu'],
  ['discrete_gpu', 'estimate.class.discreteGpu'],
  ['CPU class', 'estimate.class.cpu'],
  ['Apple M1 Pro class', 'estimate.class.appleM1Pro'],
  ['integrated GPU class', 'estimate.class.integratedGpu'],
  ['discrete GPU class', 'estimate.class.discreteGpu'],
]);

/** A rough estimate's hardware class in the UI language; an unknown name is shown as sent. */
export function hardwareClassLabel(name: string, tr: Translator = translate): string {
  const key = HARDWARE_CLASS_KEYS.get(name);
  return key ? tr(key) : name;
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

/** True when timeText labels this estimate as an old measurement: the part it rests on is
 * stale (old, or from another LocalSR version) and the estimate has a date. Callers test this,
 * not the label's wording, which changes with the language. */
export function isOldMeasurement(estimate: Estimate): boolean {
  const weakest = (estimate.parts ?? []).find((part) => part.source === estimate.source);
  return Boolean(weakest?.stale) && dateText(estimate.measured_at).text !== '';
}

const ESTIMATE_SOURCE_RANK: Record<Estimate['source'], number> = {
  job: 0,
  probe: 1,
  benchmark: 1,
  // A speed test of a similar model on this computer: weaker than a measured model, stronger
  // than an anchor scaled from another model's speed.
  arch: 1.5,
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

function dateText(
  seconds: number | null | undefined,
  spoken = false,
  tr: Translator = translate,
): { text: string; isToday: boolean } {
  if (!seconds || !Number.isFinite(seconds)) return { text: '', isToday: false };
  const date = new Date(seconds * 1000);
  if (Number.isNaN(date.getTime())) return { text: '', isToday: false };
  const now = new Date();
  if (date.toDateString() === now.toDateString()) {
    return { text: tr('benchmark.speeds.today'), isToday: true };
  }
  return {
    text: formatDayMonth(date, {
      longMonth: spoken,
      includeYear: date.getFullYear() !== now.getFullYear(),
    }),
    isToday: false,
  };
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
function duration(seconds: number, frames: boolean, tr: Translator): string {
  return plainRoughDuration(seconds, frames, tr).replace(/^≈ /, '');
}
function spokenDuration(text: string, underOneShort: string, tr: Translator): string {
  if (text === underOneShort) return tr('modelLibrary.duration.underOneSecondSpoken');
  return text.replace(/\b(\d+(?:\.\d+)?) (s|min|h)\b/g, (_, n: string, unit: string) => {
    const key =
      unit === 's'
        ? 'estimate.time.spokenSecond'
        : unit === 'min'
          ? 'estimate.time.spokenMinute'
          : 'estimate.time.spokenHour';
    return tr(key, { count: Number(n), value: n });
  });
}

/** One presentation for host estimates. Numbers from old hosts remain supported. */
export function timeText(
  value: Estimate | number | null | undefined,
  options: {
    form: 'line' | 'cell' | 'foot';
    frames?: boolean;
    count?: number;
    kind?: string;
    modelName?: (id: string) => string;
    deviceName?: string;
    benchmarkRunning?: boolean;
  } = {
    form: 'line',
  },
  tr: Translator = translate,
): TimeText {
  const estimate = asEstimate(value);
  if (!estimate) {
    const noTime = tr('benchmark.speeds.noTimeYet');
    const baseTitle = tr('estimate.time.notTimedTitle', {
      device: options.deviceName || tr('estimate.time.thisDevice'),
    });
    if (options.form === 'foot') {
      const running = Boolean(options.benchmarkRunning);
      const label = running ? tr('estimate.time.measuring') : tr('estimate.improve.measureIt');
      return {
        text: noTime,
        bareText: noTime,
        label,
        action: running ? undefined : 'benchmark',
        title: running ? baseTitle : `${baseTitle} ${tr('estimate.time.opensBenchmarkSuffix')}`,
        spoken: running ? `${noTime}, ${label}` : noTime,
        plainSpoken: noTime,
        improve: undefined,
      };
    }
    return {
      text: noTime,
      bareText: noTime,
      label: '',
      title: baseTitle,
      spoken: noTime,
      plainSpoken: noTime,
      improve: undefined,
    };
  }
  const frames = Boolean(options.frames);
  const rough = estimate.source === 'catalog';
  const underOneShort = tr('modelLibrary.duration.underOneSecondShort');
  let figure = duration(Math.max(estimate.seconds, 0.1), frames, tr);
  let isUpperBound = false;
  if (
    rough &&
    Number.isFinite(estimate.low) &&
    Number.isFinite(estimate.high) &&
    estimate.low > 0 &&
    estimate.high > 0
  ) {
    const low = duration(roundedBound(estimate.low, 'down', frames), frames, tr);
    const high = duration(roundedBound(estimate.high, 'up', frames), frames, tr);
    if (low === high) figure = low;
    else if (low === underOneShort) {
      figure = tr('estimate.time.upTo', { duration: high });
      isUpperBound = true;
    } else {
      const lowMatch = /^(\d+(?:\.\d+)?) (s|min|h)$/.exec(low);
      const highMatch = /^(\d+(?:\.\d+)?) (s|min|h)$/.exec(high);
      figure =
        lowMatch && highMatch && lowMatch[2] === highMatch[2]
          ? tr('estimate.time.range', { low: lowMatch[1], high })
          : tr('estimate.time.range', { low, high });
    }
  }
  const hasQualifier = isUpperBound || figure === underOneShort;
  // What is shown carries the language's unit marks; the spoken text below is built from `figure`.
  const shownFigure = localTimeUnits(figure, tr);
  const baseText =
    hasQualifier || options.form === 'foot'
      ? shownFigure
      : options.form === 'line'
        ? tr('estimate.time.about', { duration: shownFigure })
        : `≈ ${shownFigure}`;
  const hasCount = Boolean(options.count && options.count > 1);
  const countKind = options.kind ?? tr('estimate.time.kindPhotos');
  const text = hasCount
    ? tr('estimate.time.forCount', { duration: baseText, count: options.count!, kind: countKind })
    : baseText;
  const bareText = hasCount
    ? tr('estimate.time.forCount', {
        duration: shownFigure,
        count: options.count!,
        kind: countKind,
      })
    : shownFigure;
  const dateInfo = dateText(estimate.measured_at, false, tr);
  const date = dateInfo.text;
  const weakest = (estimate.parts ?? []).find((part) => part.source === estimate.source);
  const stale = weakest?.stale;
  const device = estimate.device_name || tr('estimate.time.thisDevice');
  const computer = estimate.class_name
    ? hardwareClassLabel(estimate.class_name, tr)
    : tr('estimate.time.thisComputer');
  const modelName = options.modelName ?? ((id: string) => id);
  let label = '';
  let title = '';
  // Labels carry no date (GUI check 18 Dec): the title keeps when it was measured.
  if (stale && date) {
    label = tr('estimate.time.oldMeasurement');
    title =
      stale === 'version'
        ? dateInfo.isToday
          ? tr('estimate.time.staleVersionTodayTitle')
          : tr('estimate.time.staleVersionTitle', { date })
        : tr('estimate.time.staleAgeTitle', { date });
  } else if (rough) {
    label = tr('modelLibrary.time.cell.roughEstimate');
    title = tr('estimate.time.roughTitle', { computer });
    if (estimate.improve?.seconds && options.form !== 'foot') {
      title += ` ${tr('estimate.time.roughImproveSuffix')}`;
    }
  } else if (estimate.source === 'arch') {
    label = tr('modelLibrary.time.cell.estimate');
    title = tr('estimate.time.archTitle');
  } else if (estimate.source === 'anchor') {
    label = tr('modelLibrary.time.cell.estimate');
    const anchorModel = weakest?.anchor_model_id
      ? modelName(weakest.anchor_model_id)
      : tr('estimate.time.anotherModel');
    title = !date
      ? tr('estimate.time.anchorTitle', { model: anchorModel })
      : dateInfo.isToday
        ? tr('estimate.time.anchorTitleToday', { model: anchorModel })
        : tr('estimate.time.anchorTitleDate', { model: anchorModel, date });
  } else if (estimate.source === 'shared') {
    label = tr('modelLibrary.time.cell.estimate');
    title =
      estimate.shared_count === undefined
        ? tr('estimate.time.sharedTitle', { computer })
        : tr('estimate.time.sharedTitleCount', { count: estimate.shared_count, computer });
  } else if (estimate.source === 'job' && (estimate.whole_job || (weakest?.samples ?? 1) >= 2)) {
    title = !date
      ? tr('estimate.time.jobsTitle', { device })
      : dateInfo.isToday
        ? tr('estimate.time.jobsTitleToday', { device })
        : tr('estimate.time.jobsTitleDate', { device, date });
  } else {
    label = tr('modelLibrary.time.cell.measured');
    if (estimate.source === 'job') {
      title = !date
        ? tr('estimate.time.measuredJobTitle', { device })
        : dateInfo.isToday
          ? tr('estimate.time.measuredJobTodayTitle', { device })
          : tr('estimate.time.measuredJobDateTitle', { device, date });
    } else {
      title = !date
        ? tr('estimate.time.measuredTitle', { device })
        : dateInfo.isToday
          ? tr('estimate.time.measuredTodayTitle', { device })
          : tr('estimate.time.measuredDateTitle', { device, date });
    }
  }
  const parts = (estimate.parts ?? []).filter((part) => part.model_id);
  if (new Set(parts.map((part) => part.source)).size > 1) {
    const details = parts.slice(0, 4).map((part) => {
      const day = dateText(part.measured_at, false, tr).text;
      const basis =
        part.source === 'catalog'
          ? tr('modelLibrary.time.cell.roughEstimate')
          : part.source === 'anchor' || part.source === 'shared' || part.source === 'arch'
            ? tr('modelLibrary.time.cell.estimate')
            : day
              ? tr('estimate.time.measuredDate', { date: day })
              : tr('modelLibrary.time.cell.measured');
      return `${modelName(part.model_id)} ${basis}`;
    });
    title += ` ${details.join('; ')}.`;
  }
  let action: TimeText['action'];
  if (options.form === 'foot') {
    const needsBenchmark = Boolean((stale && date) || rough || estimate.source === 'shared');
    if (options.benchmarkRunning) {
      label = tr('estimate.time.measuring');
    } else if (needsBenchmark) {
      label = tr('modelLibrary.time.cell.estimate');
      action = 'benchmark';
      title += ` ${tr('estimate.time.opensBenchmarkSuffix')}`;
    } else if (estimate.source === 'anchor' || estimate.source === 'arch') {
      // Scaled from another model's or similar models' speed: not measured (R1-04).
      label = tr('modelLibrary.time.cell.estimate');
    } else {
      label = tr('modelLibrary.time.cell.measured');
    }
  }
  const spokenLabel = label || (estimate.source === 'job' ? tr('estimate.time.fromYourJobs') : '');
  const spokenFigure = spokenDuration(figure, underOneShort, tr);
  const spokenCore = hasQualifier
    ? spokenFigure
    : tr('estimate.time.about', { duration: spokenFigure });
  const plainSpoken = hasCount
    ? tr('estimate.time.forCount', {
        duration: spokenCore,
        count: options.count!,
        kind: countKind,
      })
    : spokenCore;
  return {
    text,
    bareText,
    label,
    action,
    title,
    spoken: `${plainSpoken}${spokenLabel ? `, ${spokenLabel}` : ''}`,
    plainSpoken,
    improve: estimate.improve,
  };
}
