import type { StepStageSelection, TextLines } from './types';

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
export function linesText(count: number): string {
  if (count <= 0) return 'No text found';
  return count === 1 ? '1 line' : `${count} lines`;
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
