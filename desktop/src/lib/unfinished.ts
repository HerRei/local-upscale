/**
 * A job that was stopped and kept: how much of it is there, in words, and where a
 * photo's finished tiles lie. Nothing here knows the layout.
 */
import { formatVideoClock } from './format';
import { formatNumber, translate, type Translator } from './i18n';
import type { ResultSummary } from './types';

/** A finished tile as the host reports it: x, y, width, height in pixels of the saved file. */
export type TileRect = [number, number, number, number];

const counted = (
  count: number,
  key: 'unfinished.frameCount' | 'unfinished.tileCount',
  tr: Translator,
) => tr(key, { count, formatted: formatNumber(count, { useGrouping: false }) });

/** Under this many seconds a kept part is counted in frames: "0:00" says nothing. */
const FRAMES_BELOW_SECONDS = 1;

/**
 * The kept part of a video: "2 frames", "2 of 54 frames", "0:05", "0:05 of 0:12". Zero
 * seconds or frames mean the host did not record them. '' when nothing is known.
 */
export function keptVideoText(
  kept: { seconds?: number | null; frames?: number | null; fps?: number },
  totalSeconds = 0,
  tr: Translator = translate,
): string {
  const fps = kept.fps && kept.fps > 0 ? kept.fps : 0;
  const frames = kept.frames && kept.frames > 0 ? Math.round(kept.frames) : 0;
  const seconds =
    kept.seconds && kept.seconds > 0 ? kept.seconds : frames && fps ? frames / fps : 0;
  if (!seconds) return frames ? counted(frames, 'unfinished.frameCount', tr) : '';
  if (seconds >= FRAMES_BELOW_SECONDS) {
    const clock = formatVideoClock(Math.floor(seconds));
    const total = totalSeconds > seconds ? formatVideoClock(totalSeconds) : '';
    return total && total !== clock ? tr('unfinished.of', { done: clock, total }) : clock;
  }
  const shown = frames || (fps ? Math.max(1, Math.round(seconds * fps)) : 0);
  if (!shown) return tr('unfinished.underSecond');
  const all = fps && totalSeconds > seconds ? Math.round(totalSeconds * fps) : 0;
  return all > shown
    ? tr('unfinished.of', {
        done: formatNumber(shown, { useGrouping: false }),
        total: counted(all, 'unfinished.frameCount', tr),
      })
    : counted(shown, 'unfinished.frameCount', tr);
}

/** The kept part of a photo: "12 of 40 tiles". '' when the host recorded no tiles. */
export function keptTilesText(finished: number, total: number, tr: Translator = translate): string {
  if (total > 0 && finished >= 0) {
    return tr('unfinished.of', {
      done: formatNumber(Math.min(finished, total), { useGrouping: false }),
      total: counted(total, 'unfinished.tileCount', tr),
    });
  }
  return finished > 0 ? counted(finished, 'unfinished.tileCount', tr) : '';
}

/** Seconds a stopped video kept; older results carry them only in the file name. */
function partialKeptSeconds(
  result: Pick<ResultSummary, 'partial' | 'kept_seconds' | 'output_name'>,
): number | null {
  if (!result.partial) return null;
  if (typeof result.kept_seconds === 'number' && Number.isFinite(result.kept_seconds)) {
    return Math.max(0, result.kept_seconds);
  }
  const match = /_partial_(\d+)m(\d{2})s(?:\.[^.]+)?$/i.exec(result.output_name ?? '');
  if (!match) return null;
  const minutes = Number(match[1]);
  const secs = Number(match[2]);
  return secs < 60 ? minutes * 60 + secs : null;
}

/** What is there of a kept result, without the word Unfinished. */
function keptText(
  result: ResultSummary,
  totalDuration = 0,
  sourceFps = 0,
  tr: Translator = translate,
): string {
  if (!result.partial) return '';
  if (result.kind !== 'video' && (result.finished_tiles || result.total_tiles))
    return keptTilesText(result.finished_tiles?.length ?? 0, result.total_tiles ?? 0, tr);
  return keptVideoText(
    {
      seconds: partialKeptSeconds(result),
      frames: result.kept_frames,
      fps: result.output_fps || sourceFps,
    },
    Math.max(result.output_duration_seconds || 0, totalDuration || 0),
    tr,
  );
}

/** The mark of a kept result: "Unfinished · 2 of 54 frames". '' for a finished one. */
export function unfinishedLabel(
  result: ResultSummary,
  totalDuration = 0,
  sourceFps = 0,
  tr: Translator = translate,
): string {
  if (!result.partial) return '';
  const kept = keptText(result, totalDuration, sourceFps, tr);
  return kept ? tr('unfinished.labelWithDetail', { detail: kept }) : tr('unfinished.label');
}

/** A photo's finished tiles with the pixel size of the saved file they are measured in. */
export interface SizedTiles {
  tiles: TileRect[];
  width: number;
  height: number;
}

/** What a view needs to mark an unfinished result. */
export interface UnfinishedMark {
  label: string;
  /** A photo's finished tiles; absent for a video, or when neither they nor a size are known. */
  tiles?: SizedTiles;
  /** What a video kept, as the host measured it in the file: its length and its frames. */
  seconds?: number;
  frames?: number;
}

type Size = { width?: number; height?: number };

/**
 * `decoded` is the pixel size read from the saved file, which the tiles are measured in.
 * Until it is known the size is the source's times the recorded scale; a result without
 * a scale has the source's size (only an Edit records none, and an Edit is never kept).
 */
export function unfinishedMark(
  result: ResultSummary | undefined,
  about: { duration?: number; fps?: number; decoded?: Size; source?: Size } = {},
): UnfinishedMark | undefined {
  if (!result?.partial) return undefined;
  const scale = result.scale || 1;
  const width = about.decoded?.width || scale * (about.source?.width ?? 0);
  const height = about.decoded?.height || scale * (about.source?.height ?? 0);
  const seconds = partialKeptSeconds(result);
  return {
    label: unfinishedLabel(result, about.duration, about.fps),
    // A photo kept whole (stopped after its main model) has no tiles to mark.
    ...(result.kind !== 'video' && result.finished_tiles?.length && width > 0 && height > 0
      ? { tiles: { tiles: result.finished_tiles, width, height } }
      : {}),
    ...(seconds ? { seconds } : {}),
    ...(result.kept_frames && result.kept_frames > 0 ? { frames: result.kept_frames } : {}),
  };
}

/** An unfinished result on one side of the preview; the id tells one result from the next. */
export type PaneUnfinished = UnfinishedMark & { id: string };

/** SVG paths, in pixels of the saved file, that mark a photo's finished tiles. */
export interface TileMarks {
  /** The outline of every finished tile. */
  grid: string;
  /** The whole picture with the finished tiles cut out (even-odd). */
  rest: string;
  /** The line where finished tiles meet the part that was not reached. */
  frontier: string;
}

/** Past this many cells the frontier is left out; the tiles and the rest are still drawn. */
const MAX_CELLS = 250_000;

const rectPath = (x0: number, y0: number, x1: number, y1: number) =>
  `M${x0} ${y0}H${x1}V${y1}H${x0}Z`;

/**
 * The tiles need not form a regular grid: their edges cut the picture into cells, a
 * cell is finished when a tile covers it, and the frontier runs between finished and
 * unfinished cells. The picture's own border is not part of it.
 */
export function tileMarks(tiles: TileRect[], width: number, height: number): TileMarks | null {
  if (!(width > 0) || !(height > 0)) return null;
  const frame = rectPath(0, 0, width, height);
  const boxes = tiles
    .map(([x, y, w, h]) => ({
      x0: Math.max(0, Math.min(width, Math.round(x))),
      y0: Math.max(0, Math.min(height, Math.round(y))),
      x1: Math.max(0, Math.min(width, Math.round(x + w))),
      y1: Math.max(0, Math.min(height, Math.round(y + h))),
    }))
    .filter((box) => box.x1 > box.x0 && box.y1 > box.y0);
  const grid = boxes.map((box) => rectPath(box.x0, box.y0, box.x1, box.y1)).join('');
  const edges = (values: number[], end: number) =>
    [...new Set([0, end, ...values])].sort((a, b) => a - b);
  const xs = edges(
    boxes.flatMap((box) => [box.x0, box.x1]),
    width,
  );
  const ys = edges(
    boxes.flatMap((box) => [box.y0, box.y1]),
    height,
  );
  const columns = xs.length - 1;
  const rows = ys.length - 1;
  if (columns * rows > MAX_CELLS) return { grid, rest: frame + grid, frontier: '' };

  const column = new Map(xs.map((value, index) => [value, index]));
  const row = new Map(ys.map((value, index) => [value, index]));
  const done = new Uint8Array(columns * rows);
  for (const box of boxes) {
    for (let j = row.get(box.y0)!; j < row.get(box.y1)!; j += 1)
      done.fill(1, j * columns + column.get(box.x0)!, j * columns + column.get(box.x1)!);
  }
  const finished = (i: number, j: number) => done[j * columns + i] === 1;

  let rest = frame;
  let frontier = '';
  for (let j = 0; j < rows; j += 1) {
    for (let i = 0; i < columns; i += 1) {
      if (!finished(i, j)) continue;
      const start = i;
      while (i + 1 < columns && finished(i + 1, j)) i += 1;
      rest += rectPath(xs[start], ys[j], xs[i + 1], ys[j + 1]);
    }
  }
  // Vertical runs between two columns, then horizontal runs between two rows.
  for (let i = 1; i < columns; i += 1) {
    for (let j = 0; j < rows; j += 1) {
      if (finished(i - 1, j) === finished(i, j)) continue;
      const start = j;
      while (j + 1 < rows && finished(i - 1, j + 1) !== finished(i, j + 1)) j += 1;
      frontier += `M${xs[i]} ${ys[start]}V${ys[j + 1]}`;
    }
  }
  for (let j = 1; j < rows; j += 1) {
    for (let i = 0; i < columns; i += 1) {
      if (finished(i, j - 1) === finished(i, j)) continue;
      const start = i;
      while (i + 1 < columns && finished(i + 1, j - 1) !== finished(i + 1, j)) i += 1;
      frontier += `M${xs[start]} ${ys[j]}H${xs[i + 1]}`;
    }
  }
  return { grid, rest, frontier };
}
