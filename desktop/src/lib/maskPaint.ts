import type { Size } from './viewport';

/** One stroke of Dust & scratches, as the host keeps it (`repair_mask.rs`). */
export interface RepairStroke {
  mode: 'paint' | 'erase';
  /** Brush width in source pixels, 1 to 1024. */
  size: number;
  /** x0, y0, x1, y1, … in source pixels with one decimal; two numbers are a dot. */
  points: number[];
}

/** What is painted: Dust & scratches, Remove objects, or the area a step works on. */
export type PaintTarget =
  | { kind: 'repair' }
  | { kind: 'remove' }
  /** `step` is the step's id; `label` the row's name. */
  | { kind: 'area'; step: string; label: string };

/** The step id the host keeps this target's strokes under. */
export function targetStep(target: PaintTarget): string {
  return target.kind === 'area' ? target.step : target.kind;
}

/** The bar's accessible name: `Dust & scratches`, `Remove objects`, `Noise: area`. */
export function targetName(target: PaintTarget): string {
  switch (target.kind) {
    case 'repair':
      return 'Dust & scratches';
    case 'remove':
      return 'Remove objects';
    case 'area':
      return `${target.label}: area`;
  }
}

/** The key one photo's paint for one target is kept under in the window. */
export function paintKey(target: PaintTarget, mediaId: string): string {
  return `${targetStep(target)}|${mediaId}`;
}

const REPAIR_TIP_START = 'Paint over each mark: a speck of dust, a scratch, a spot';
const REPAIR_TIP_END =
  'Zoom in with the wheel to see small marks; hold Space and drag to move the picture. B paints, E erases, [ and ] change the brush, and holding M hides the paint. Each photo keeps its own marks, and a photo without marks is left as it is.';

/** The Dust & scratches `?` of the bar; with the fill model it names MI-GAN and its download. */
export function repairTip(model: boolean, missingSize: string): string {
  return model
    ? `${REPAIR_TIP_START}, a stain. When you start, LocalSR fills the painted places before the other fixes and the upscale. Thin marks are filled from the picture right beside them. Wider ones are filled by a small model, MI-GAN, which continues the surroundings into the gap. Use a brush that just covers the mark: a hairline painted with a wide brush is treated as a wide mark. A mark across a face, lettering or other fine detail can still come out wrong. ${REPAIR_TIP_END}${missingSize ? ` The first start downloads ${missingSize}.` : ''}`
    : `${REPAIR_TIP_START}. When you start, LocalSR fills the painted places from the picture around them, before the other fixes and the upscale. This works for small marks on even areas such as sky, walls and skin. A large area, or one that crosses fine detail, comes out smeared. ${REPAIR_TIP_END}`;
}

/** The Remove objects `?` of the bar; while MI-GAN is not downloaded the first start fetches it. */
export function removeTip(missingSize: string): string {
  return `Paint over everything that should go, a little beyond its edge and including its shadow. When you start, LocalSR fills each painted place from what is around it, before the other fixes and the upscale. Automatic fills thin things such as cables from the photo itself and thicker ones with a model. A large object in front of a detailed background can come out blurred or invented: look at the result. Zoom in with the wheel; hold Space and drag to move the picture. B paints, E erases, [ and ] change the brush, and holding M hides the paint. Each photo keeps its own paint, and a photo without paint is left as it is.${missingSize ? ` The first start downloads ${missingSize}.` : ''}`;
}

/** The host's limits for one photo (`MAX_STROKES`, `MAX_NUMBERS` in `repair_mask.rs`). */
export const MAX_STROKES = 2000;
export const MAX_NUMBERS = 100_000;

const SMALLEST_BRUSH = 2;
const BRUSH_STEP = 1.25;

function oneDecimal(value: number): number {
  return Math.round(value * 10) / 10;
}

function held(value: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, value));
}

/** The brush sizes a photo allows, in source pixels, and the size painting starts with. */
export function brushLimits(image: Size): { min: number; max: number; first: number } {
  const longer = Math.max(image.width, image.height, 1);
  return {
    min: SMALLEST_BRUSH,
    max: Math.round(held(longer / 20, 40, 400)),
    first: Math.round(held(longer / 250, 4, 64)),
  };
}

/** `[` divides the size by 1.25 and `]` multiplies it, inside the photo's limits. */
export function stepBrush(size: number, key: '[' | ']', image: Size): number {
  const { min, max } = brushLimits(image);
  return oneDecimal(held(key === '[' ? size / BRUSH_STEP : size * BRUSH_STEP, min, max));
}

/**
 * The stroke with the point added, held to the picture and rounded to one decimal; a point
 * closer than an eighth of the brush to the last one is dropped.
 */
export function addPoint(stroke: RepairStroke, x: number, y: number, image: Size): RepairStroke {
  const px = oneDecimal(held(x, 0, image.width));
  const py = oneDecimal(held(y, 0, image.height));
  const count = stroke.points.length;
  if (count >= 2) {
    const dx = px - stroke.points[count - 2];
    const dy = py - stroke.points[count - 1];
    if (Math.hypot(dx, dy) < stroke.size / 8) return stroke;
  }
  return { ...stroke, points: [...stroke.points, px, py] };
}

/** The `d` of the stroke's path; one point is a line of no length, which its round cap draws as a dot. */
export function strokePath(stroke: RepairStroke): string {
  const pairs: string[] = [];
  for (let index = 0; index + 1 < stroke.points.length; index += 2) {
    pairs.push(`${stroke.points[index]} ${stroke.points[index + 1]}`);
  }
  if (pairs.length === 0) return '';
  if (pairs.length === 1) pairs.push(pairs[0]);
  return `M${pairs[0]} L${pairs.slice(1).join(' ')}`;
}

/** The marks the photo has: its paint strokes, as the host counts them. */
export function paintMarks(strokes: readonly RepairStroke[]): number {
  return strokes.filter((stroke) => stroke.mode === 'paint').length;
}

/** Another stroke still fits the host's limits. */
export function roomFor(strokes: readonly RepairStroke[], stroke: RepairStroke): boolean {
  const numbers = strokes.reduce((total, entry) => total + entry.points.length, 0);
  return strokes.length < MAX_STROKES && numbers + stroke.points.length <= MAX_NUMBERS;
}

/** One photo's strokes, the lists undo returns to (`past`) and the ones redo brings back. */
export interface PaintHistory {
  strokes: RepairStroke[];
  undone: RepairStroke[][];
  past: RepairStroke[][];
}

export function emptyHistory(strokes: RepairStroke[] = []): PaintHistory {
  return { strokes, undone: [], past: [] };
}

/** A new list (a stroke, or Clear's empty one) is one step; it empties redo. */
export function commit(history: PaintHistory, strokes: RepairStroke[]): PaintHistory {
  return { strokes, undone: [], past: [...history.past, history.strokes] };
}

export function undo(history: PaintHistory): PaintHistory {
  const previous = history.past.at(-1);
  if (!previous) return history;
  return {
    strokes: previous,
    undone: [...history.undone, history.strokes],
    past: history.past.slice(0, -1),
  };
}

export function redo(history: PaintHistory): PaintHistory {
  const next = history.undone.at(-1);
  if (!next) return history;
  return {
    strokes: next,
    undone: history.undone.slice(0, -1),
    past: [...history.past, history.strokes],
  };
}
