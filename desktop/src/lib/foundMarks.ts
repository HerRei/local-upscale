import { formatNumber, translate, type Translator } from './i18n';
import type { FoundMark, FoundSummary, MediaItem } from './types';
import { clampPan, panBounds, type Point, type Size } from './viewport';

/** How many marks the engine takes at each stop (`sensitivity` of `find_marks`). */
export const SENSITIVITY_STOPS = [
  { value: 0.15, label: 'Careful', title: 'Only clear marks' },
  { value: 0.35, label: 'Normal', title: 'The usual setting' },
  { value: 0.6, label: 'Thorough', title: 'Fainter marks too; check fine detail' },
] as const;

export function sensitivityStops(tr: Translator = translate) {
  return [
    {
      value: 0.15,
      label: tr('paint.find.sensitivity.careful'),
      title: tr('paint.findMarks.sensitivity.carefulTitle'),
    },
    {
      value: 0.35,
      label: tr('paint.find.sensitivity.normal'),
      title: tr('paint.find.sensitivity.normalTitle'),
    },
    {
      value: 0.6,
      label: tr('paint.find.sensitivity.thorough'),
      title: tr('paint.findMarks.sensitivity.thoroughTitle'),
    },
  ] as const;
}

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

/** Total marks Dust & scratches will fill on a photo (found and painted together). */
export function marksCount(
  media: Pick<MediaItem, 'repair_marks' | 'repair_found'> | null | undefined,
): number {
  if (!media) return 0;
  return Math.max(0, media.repair_marks ?? 0, media.repair_found ?? 0);
}

/** The popover trigger: `Find…`, `1 mark`, `9 marks`, `Looking…` while a search runs. */
export function triggerText(total: number, searching: boolean, tr: Translator = translate): string {
  if (searching) return tr('paint.find.lookingEllipsis');
  if (total <= 0) return tr('paint.find.findEllipsis');
  return tr('paint.findMarks.markCount', {
    count: total,
    formatted: formatNumber(total, { useGrouping: false }),
  });
}

/** The popover's count: `312 found · 3 painted by you`, `1 found`, `None found`. */
export function countText(found: number, painted: number, tr: Translator = translate): string {
  const first =
    found > 0
      ? tr('paint.findMarks.foundCount', {
          formatted: formatNumber(found, { useGrouping: false }),
        })
      : tr('paint.findMarks.noneFound');
  return painted > 0
    ? tr('paint.findMarks.foundAndPainted', {
        first,
        painted: formatNumber(painted, { useGrouping: false }),
      })
    : first;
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

export interface MarkView {
  canvas: Size;
  stage: Size;
  image: Size;
  zoom: number;
  pan: Point;
  minZoom: number;
  maxZoom: number;
}

const TINY_MARK_MIN_PX = 24;
const TINY_MARK_TARGET_PX = 48;
const MARK_MAX_ZOOM = 4;

/**
 * View needed to inspect a found mark on `N` / `Shift+N`:
 * keeps the current view when the mark is already fully inside and at least 24 screen px wide;
 * raises zoom so a tiny mark reaches 48 screen px (at most 400%); centres the mark when moved.
 */
export function viewForMark(mark: FoundMark, view: MarkView): { zoom: number; pan: Point } {
  const sx = view.stage.width / Math.max(1, view.image.width);
  const sy = view.stage.height / Math.max(1, view.image.height);
  const markWidth = Math.max(1, mark[2] - mark[0]);
  const screenWidth = markWidth * sx * view.zoom;

  let targetZoom = view.zoom;
  if (screenWidth < TINY_MARK_MIN_PX) {
    const cap = Math.min(MARK_MAX_ZOOM, view.maxZoom);
    if (view.zoom < cap) {
      const needed = TINY_MARK_TARGET_PX / Math.max(markWidth * sx, 1e-6);
      targetZoom = Math.min(cap, Math.max(view.zoom, view.minZoom, needed));
    }
  }

  const left =
    view.canvas.width / 2 + view.pan.x + (mark[0] * sx - view.stage.width / 2) * view.zoom;
  const right =
    view.canvas.width / 2 + view.pan.x + (mark[2] * sx - view.stage.width / 2) * view.zoom;
  const top =
    view.canvas.height / 2 + view.pan.y + (mark[1] * sy - view.stage.height / 2) * view.zoom;
  const bottom =
    view.canvas.height / 2 + view.pan.y + (mark[3] * sy - view.stage.height / 2) * view.zoom;
  const inside =
    left >= 0 && right <= view.canvas.width && top >= 0 && bottom <= view.canvas.height;

  if (targetZoom === view.zoom && inside) {
    return { zoom: view.zoom, pan: { x: view.pan.x, y: view.pan.y } };
  }

  const point = markCentre(mark);
  const bounds = panBounds(view.canvas, view.stage, targetZoom);
  const pan = clampPan(
    {
      x: -targetZoom * (point.x * sx - view.stage.width / 2),
      y: -targetZoom * (point.y * sy - view.stage.height / 2),
    },
    bounds,
  );
  return { zoom: targetZoom, pan };
}
