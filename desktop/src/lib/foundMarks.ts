import type { FoundMark, FoundSummary } from './types';

/** How many marks the engine takes at each stop (`sensitivity` of `find_marks`). */
export const SENSITIVITY_STOPS = [
  { value: 0.15, label: 'Careful', title: 'Only clear marks' },
  { value: 0.35, label: 'Normal', title: 'The usual setting' },
  { value: 0.6, label: 'Thorough', title: 'Fainter marks too; check fine detail' },
] as const;

export const DEFAULT_SENSITIVITY = 0.35;

/** The answer of a search that was stopped (`worker/dust_find.py`): it shows nothing. */
const STOPPED = 'Stopped.';

export interface PhotoSearch {
  status: 'idle' | 'searching' | 'failed';
  /** The last answer said so many marks for the photo's size that they should be looked at first. */
  many: boolean;
  /** The host's text of a failed search. */
  message: string;
}

export type Searches = Readonly<Record<string, PhotoSearch>>;

const IDLE: PhotoSearch = { status: 'idle', many: false, message: '' };

export function idleSearches(): Searches {
  return {};
}

export function searchOf(state: Searches, mediaId: string): PhotoSearch {
  return state[mediaId] ?? IDLE;
}

function withSearch(state: Searches, mediaId: string, search: PhotoSearch): Searches {
  return { ...state, [mediaId]: search };
}

/** A search for this photo begins; an earlier failure is forgotten. */
export function startSearch(state: Searches, mediaId: string): Searches {
  return withSearch(state, mediaId, {
    ...searchOf(state, mediaId),
    status: 'searching',
    message: '',
  });
}

/** The answer for this photo, and only for it; `many` is kept for the session. */
export function answerSearch(state: Searches, mediaId: string, answer: FoundSummary): Searches {
  return withSearch(state, mediaId, { status: 'idle', many: answer.many, message: '' });
}

/** A search ends without marks: `Stopped.` shows nothing and returns to what was known. */
export function failSearch(state: Searches, mediaId: string, message: string): Searches {
  const before = searchOf(state, mediaId);
  if (message.trim() === STOPPED) return stoppedSearch(state, mediaId);
  return withSearch(state, mediaId, { ...before, status: 'failed', message });
}

export function stoppedSearch(state: Searches, mediaId: string): Searches {
  return withSearch(state, mediaId, { ...searchOf(state, mediaId), status: 'idle', message: '' });
}

/** The popover trigger: `Find…`, `312 found`, `Looking…` while a search runs. */
export function triggerText(found: number, searching: boolean): string {
  if (searching) return 'Looking…';
  return found > 0 ? `${found} found` : 'Find…';
}

/** The popover's count: `312 found · 3 painted by you`, `1 found`, `None found`. */
export function countText(found: number, painted: number): string {
  const first = found > 0 ? `${found} found` : 'None found';
  return painted > 0 ? `${first} · ${painted} painted by you` : first;
}

/**
 * The mark `N` goes to from the one shown (an index, or null before the first): the next one
 * top to bottom with direction 1, the one before with -1, wrapping round. Null without marks.
 */
export function nextMark(
  marks: readonly FoundMark[],
  from: number | null,
  direction: 1 | -1,
): number | null {
  if (marks.length === 0) return null;
  if (from === null) return direction === 1 ? 0 : marks.length - 1;
  if (from < 0 || from >= marks.length) return 0;
  return (from + direction + marks.length) % marks.length;
}

/** The middle of a mark's box, in source pixels. */
export function markCentre(mark: FoundMark): { x: number; y: number } {
  return { x: (mark[0] + mark[2]) / 2, y: (mark[1] + mark[3]) / 2 };
}
