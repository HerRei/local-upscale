import { formatNumber, translate, type Translator } from './i18n';
import type { RepairStroke } from './maskPaint';
import type { FoundStamps, StampRegion, StepStageSelection, TextLines } from './types';
import type { Size } from './viewport';

/** How readily the text detector marks lettering (`text_sensitivity`). */
export const TEXT_SENSITIVITY_STOPS = [
  { value: 0.25, label: 'Careful', title: 'Only clear lettering' },
  { value: 0.5, label: 'Normal', title: 'The usual setting' },
  {
    value: 0.75,
    label: 'Thorough',
    title: 'Fainter lettering too; patterns can be taken for text',
  },
] as const;

export function textSensitivityStops(tr: Translator = translate) {
  return [
    {
      value: 0.25,
      label: tr('paint.find.sensitivity.careful'),
      title: tr('paint.textFind.sensitivity.carefulTitle'),
    },
    {
      value: 0.5,
      label: tr('paint.find.sensitivity.normal'),
      title: tr('paint.find.sensitivity.normalTitle'),
    },
    {
      value: 0.75,
      label: tr('paint.find.sensitivity.thorough'),
      title: tr('paint.textFind.sensitivity.thoroughTitle'),
    },
  ] as const;
}

export const DEFAULT_TEXT_SENSITIVITY = 0.5;

/** The answer of a search that was stopped (`worker/text_find.py`): it shows nothing. */
const STOPPED = 'Stopped.';

export type TextSearchState =
  | { status: 'idle' }
  | { status: 'searching' }
  | { status: 'found'; result: TextLines }
  | { status: 'failed'; message: string };

export interface TextLinesStore {
  /** Kept answers for the session, keyed by photo id and sensitivity. */
  readonly answers: Readonly<Record<string, TextLines>>;
  /** In-flight or failed search status, keyed by photo id and sensitivity. */
  readonly searches: Readonly<Record<string, TextSearchState>>;
}

const IDLE: TextSearchState = { status: 'idle' };

export function emptyTextLines(): TextLinesStore {
  return { answers: {}, searches: {} };
}

export function textSearchKey(mediaId: string, sensitivity: number): string {
  return `${mediaId}|${Number(sensitivity).toFixed(2)}`;
}

/** The stop matching the stored `text_sensitivity`, or `Normal` (0.5). */
export function textSensitivityOf(entry: StepStageSelection | undefined): number {
  const raw = entry?.params?.text_sensitivity;
  if (typeof raw !== 'number' || !Number.isFinite(raw)) return DEFAULT_TEXT_SENSITIVITY;
  let closest: number = DEFAULT_TEXT_SENSITIVITY;
  let best = Infinity;
  for (const stop of TEXT_SENSITIVITY_STOPS) {
    const distance = Math.abs(stop.value - raw);
    if (distance < best) {
      best = distance;
      closest = stop.value;
    }
  }
  return closest;
}

/** Kept detection for `(mediaId, sensitivity)` if already fetched this session. */
export function keptTextLines(
  store: TextLinesStore,
  mediaId: string,
  sensitivity: number,
): TextLines | undefined {
  if (!mediaId) return undefined;
  return store.answers[textSearchKey(mediaId, sensitivity)];
}

/** Current search state for `(mediaId, sensitivity)`: a kept answer is `found` at once. */
export function textSearchState(
  store: TextLinesStore,
  mediaId: string,
  sensitivity: number,
): TextSearchState {
  if (!mediaId) return IDLE;
  const key = textSearchKey(mediaId, sensitivity);
  const kept = store.answers[key];
  const current = store.searches[key];
  if (current) return current;
  return kept ? { status: 'found', result: kept } : IDLE;
}

/** Begins a search for `(mediaId, sensitivity)` unless its answer is already kept. */
export function startTextSearch(
  store: TextLinesStore,
  mediaId: string,
  sensitivity: number,
): TextLinesStore {
  if (!mediaId) return store;
  const key = textSearchKey(mediaId, sensitivity);
  const kept = store.answers[key];
  if (kept) {
    return {
      ...store,
      searches: { ...store.searches, [key]: { status: 'found', result: kept } },
    };
  }
  return {
    ...store,
    searches: { ...store.searches, [key]: { status: 'searching' } },
  };
}

/** Stores a detection answer for `(mediaId, sensitivity)` and marks it `found`. */
export function answerTextSearch(
  store: TextLinesStore,
  mediaId: string,
  sensitivity: number,
  result: TextLines,
): TextLinesStore {
  if (!mediaId) return store;
  const key = textSearchKey(mediaId, sensitivity);
  return {
    answers: { ...store.answers, [key]: result },
    searches: { ...store.searches, [key]: { status: 'found', result } },
  };
}

/** Records a failed search, or returns to `idle` (or kept answer) on `Stopped.`. */
export function failTextSearch(
  store: TextLinesStore,
  mediaId: string,
  sensitivity: number,
  message: string,
): TextLinesStore {
  if (!mediaId) return store;
  const key = textSearchKey(mediaId, sensitivity);
  const clean = message.replace(/^Error:\s*/, '').trim();
  if (clean === STOPPED) {
    const rest = { ...store.searches };
    delete rest[key];
    return { ...store, searches: rest };
  }
  return {
    ...store,
    searches: { ...store.searches, [key]: { status: 'failed', message: clean } },
  };
}

/** Status text for the count of found lines: `12 lines`, `1 line`, `No text found`. */
export function linesText(count: number, tr: Translator = translate): string {
  if (count <= 0) return tr('paint.textFind.noTextFound');
  return tr('paint.textFind.lineCount', {
    count,
    formatted: formatNumber(count, { useGrouping: false }),
  });
}

/** SVG path `d` for one line's corners `[x0, y0, x1, y1, ...]`, closed on the first corner. */
export function linePath(corners: readonly number[]): string {
  if (corners.length < 6 || corners.length % 2 !== 0) return '';
  const pairs: string[] = [];
  for (let index = 0; index < corners.length; index += 2) {
    pairs.push(`${corners[index]} ${corners[index + 1]}`);
  }
  return `M${pairs[0]} L${pairs.slice(1).join(' ')} Z`;
}

export type StampSearchState =
  | { status: 'idle' }
  | { status: 'searching' }
  | { status: 'found'; result: FoundStamps; omitted: ReadonlySet<number> }
  | { status: 'failed'; message: string };

export interface StampSearchStore {
  /** Kept answers for the session, keyed by photo id. */
  readonly answers: Readonly<Record<string, { result: FoundStamps; omitted: ReadonlySet<number> }>>;
  /** Current search state per photo id. */
  readonly searches: Readonly<Record<string, StampSearchState>>;
}

const STAMP_IDLE: StampSearchState = { status: 'idle' };

export function emptyStampSearches(): StampSearchStore {
  return { answers: {}, searches: {} };
}

export function stampSearchState(store: StampSearchStore, mediaId: string): StampSearchState {
  if (!mediaId) return STAMP_IDLE;
  const current = store.searches[mediaId];
  if (current) return current;
  const kept = store.answers[mediaId];
  return kept ? { status: 'found', result: kept.result, omitted: kept.omitted } : STAMP_IDLE;
}

export function startStampSearch(store: StampSearchStore, mediaId: string): StampSearchStore {
  if (!mediaId) return store;
  return {
    ...store,
    searches: { ...store.searches, [mediaId]: { status: 'searching' } },
  };
}

export function answerStampSearch(
  store: StampSearchStore,
  mediaId: string,
  result: FoundStamps,
): StampSearchStore {
  if (!mediaId) return store;
  const omitted = new Set<number>();
  return {
    answers: { ...store.answers, [mediaId]: { result, omitted } },
    searches: { ...store.searches, [mediaId]: { status: 'found', result, omitted } },
  };
}

export function failStampSearch(
  store: StampSearchStore,
  mediaId: string,
  message: string,
): StampSearchStore {
  if (!mediaId) return store;
  const clean = message.replace(/^Error:\s*/, '').trim();
  if (clean === STOPPED) {
    const rest = { ...store.searches };
    delete rest[mediaId];
    return { ...store, searches: rest };
  }
  return {
    ...store,
    searches: { ...store.searches, [mediaId]: { status: 'failed', message: clean } },
  };
}

export function toggleStampOmitted(
  store: StampSearchStore,
  mediaId: string,
  index: number,
): StampSearchStore {
  if (!mediaId) return store;
  const kept = store.answers[mediaId];
  if (!kept || index < 0 || index >= kept.result.regions.length) return store;
  const omitted = new Set(kept.omitted);
  if (omitted.has(index)) omitted.delete(index);
  else omitted.add(index);
  const nextEntry = { result: kept.result, omitted };
  return {
    answers: { ...store.answers, [mediaId]: nextEntry },
    searches: {
      ...store.searches,
      [mediaId]: { status: 'found', result: kept.result, omitted },
    },
  };
}

export function clearStampSearch(store: StampSearchStore, mediaId: string): StampSearchStore {
  if (!mediaId) return store;
  const answers = { ...store.answers };
  const searches = { ...store.searches };
  delete answers[mediaId];
  delete searches[mediaId];
  return { answers, searches };
}

/** Result summary for Remove objects' Find popover: `1 date stamp · 3 lines of text`, `Nothing found`. */
export function stampCountsText(
  regions: readonly (Pick<StampRegion, 'kind'> & { corners?: readonly number[] })[],
  tr: Translator = translate,
): string {
  let dates = 0;
  let texts = 0;
  for (const region of regions) {
    if (region.kind === 'date') dates += 1;
    else texts += 1;
  }
  if (dates === 0 && texts === 0) return tr('paint.removeFind.nothingFound');
  const parts: string[] = [];
  if (dates > 0) {
    parts.push(
      tr('paint.removeFind.dateStampCount', {
        count: dates,
        formatted: formatNumber(dates, { useGrouping: false }),
      }),
    );
  }
  if (texts > 0) {
    parts.push(
      tr('paint.removeFind.textLineCount', {
        count: texts,
        formatted: formatNumber(texts, { useGrouping: false }),
      }),
    );
  }
  return parts.join(' · ');
}

const REGION_GROW_RATIO = 0.06;
const MAX_STROKE_BRUSH = 1024;

function oneDecimal(value: number): number {
  return Math.round(value * 10) / 10;
}

/**
 * Converts a found region into one closed paint stroke grown outward by 6% of its height,
 * with a brush width equal to the grown region's short side so the interior fills solidly.
 */
export function regionStroke(
  region: Pick<StampRegion, 'corners'>,
  image?: Size,
): RepairStroke | null {
  const { corners } = region;
  if (corners.length < 6 || corners.length % 2 !== 0) return null;
  const pts: { x: number; y: number }[] = [];
  let minY = Infinity;
  let maxY = -Infinity;
  for (let i = 0; i < corners.length; i += 2) {
    const x = corners[i];
    const y = corners[i + 1];
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    pts.push({ x, y });
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
  }
  const height = Math.max(1, maxY - minY);
  const margin = height * REGION_GROW_RATIO;

  // Signed area in screen coords (y down): positive means clockwise.
  let area2 = 0;
  const n = pts.length;
  for (let i = 0; i < n; i += 1) {
    const a = pts[i];
    const b = pts[(i + 1) % n];
    area2 += a.x * b.y - b.x * a.y;
  }
  const sign = area2 >= 0 ? 1 : -1;

  // Outward unit normal for each edge.
  const normals = pts.map((a, i) => {
    const b = pts[(i + 1) % n];
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len = Math.hypot(dx, dy);
    if (len < 1e-6) return { x: 0, y: 0 };
    return { x: (sign * dy) / len, y: (-sign * dx) / len };
  });

  // Offset each corner to the intersection of its two adjacent outward-shifted edges.
  const grown = pts.map((p, i) => {
    const prev = normals[(i - 1 + n) % n];
    const curr = normals[i];
    const denom = 1 + prev.x * curr.x + prev.y * curr.y;
    let gx: number;
    let gy: number;
    if (denom > 0.25) {
      const scale = margin / denom;
      gx = p.x + (prev.x + curr.x) * scale;
      gy = p.y + (prev.y + curr.y) * scale;
    } else {
      gx = p.x + curr.x * margin;
      gy = p.y + curr.y * margin;
    }
    if (image) {
      gx = Math.min(image.width, Math.max(0, gx));
      gy = Math.min(image.height, Math.max(0, gy));
    }
    return { x: oneDecimal(gx), y: oneDecimal(gy) };
  });

  // Brush width: short side of the grown outline, rounded up to 0.1 px so the middle has no gap.
  let shortSide: number;
  if (grown.length === 4) {
    const e01 = Math.hypot(grown[1].x - grown[0].x, grown[1].y - grown[0].y);
    const e12 = Math.hypot(grown[2].x - grown[1].x, grown[2].y - grown[1].y);
    const e23 = Math.hypot(grown[3].x - grown[2].x, grown[3].y - grown[2].y);
    const e30 = Math.hypot(grown[0].x - grown[3].x, grown[0].y - grown[3].y);
    shortSide = Math.min((e01 + e23) / 2, (e12 + e30) / 2);
  } else {
    const xs = grown.map((p) => p.x);
    const ys = grown.map((p) => p.y);
    shortSide = Math.min(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys));
  }
  const size = Math.min(MAX_STROKE_BRUSH, Math.max(1, Math.ceil(shortSide * 10) / 10));

  const points: number[] = [];
  for (const p of grown) points.push(p.x, p.y);
  points.push(grown[0].x, grown[0].y);
  return { mode: 'paint', size, points };
}
