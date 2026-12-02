import { STEPS, type StepDefinition } from './steps';
import type { Size } from './viewport';

/** One stroke of Dust & scratches, Remove objects, Text, or a step's area, as the host keeps it (`repair_mask.rs`). */
export interface RepairStroke {
  mode: 'paint' | 'exclude' | 'erase';
  /** Brush width in source pixels, 1 to 1024. */
  size: number;
  /** x0, y0, x1, y1, … in source pixels with one decimal; two numbers are a dot. */
  points: number[];
}

/** What is painted: Dust & scratches, Remove objects, Text, or the area a step works on. */
export type PaintTarget =
  | { kind: 'repair' }
  | { kind: 'remove' }
  | { kind: 'text' }
  /** `step` is the step's id; `label` the row's name. */
  | { kind: 'area'; step: string; label: string };

/** Colour takes a mask in the engine, but not in 0.7.0: owner decision on the spec's open question 3. */
const NO_AREA = ['colour'];

/**
 * The step takes an area: a photo step that takes a mask without needing one (Dust & scratches and
 * Remove objects have their own paint) or editing its detection (Text), apart from Colour.
 */
export function takesArea(step: string, steps: readonly StepDefinition[] = STEPS): boolean {
  const found = steps.find((candidate) => candidate.id === step);
  return Boolean(
    found &&
    !NO_AREA.includes(step) &&
    found.media.includes('image') &&
    found.supports_mask &&
    !found.requires_mask &&
    !found.mask_edits_detection,
  );
}

/** The step id the host keeps this target's strokes under. */
export function targetStep(target: PaintTarget): string {
  return target.kind === 'area' ? target.step : target.kind;
}

/** The bar's accessible name: `Dust & scratches`, `Remove objects`, `Text`, `Noise: area`. */
export function targetName(target: PaintTarget): string {
  switch (target.kind) {
    case 'repair':
      return 'Dust & scratches';
    case 'remove':
      return 'Remove objects';
    case 'text':
      return 'Text';
    case 'area':
      return `${target.label}: area`;
  }
}

export interface BrushModeOption {
  mode: RepairStroke['mode'];
  label: string;
  title: string;
}

/** The brush mode segments for a paint target. */
export function brushModes(target: PaintTarget, mac = false): readonly BrushModeOption[] {
  if (target.kind === 'text') {
    const alt = mac ? 'Option' : 'Alt';
    return [
      { mode: 'paint', label: 'Text', title: 'Mark lettering that was missed (B)' },
      {
        mode: 'exclude',
        label: 'Not text',
        title: `Mark a place that is no lettering (hold ${alt} while painting)`,
      },
      { mode: 'erase', label: 'Erase', title: 'Take your paint off again (E)' },
    ];
  }
  return [
    { mode: 'paint', label: 'Paint', title: 'Paint over a mark · B' },
    { mode: 'erase', label: 'Erase', title: 'Take paint away · E' },
  ];
}

/**
 * The stroke mode when a stroke begins with `pressed` selected and `alt` held. For Text, Alt
 * swaps `paint` ↔ `exclude` and leaves `erase` alone; for other targets, Alt erases.
 */
export function strokeMode(
  pressed: RepairStroke['mode'],
  alt: boolean,
  allowExclude = true,
): RepairStroke['mode'] {
  if (!allowExclude) return alt ? 'erase' : pressed;
  if (!alt || pressed === 'erase') return pressed;
  return pressed === 'paint' ? 'exclude' : 'paint';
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
export function removeTip(missingSize: string, preview = false): string {
  const previewSentence = preview
    ? ' Preview ends painting and shows the fill on a square of the photo.'
    : '';
  return `Paint over everything that should go, a little beyond its edge and including its shadow. When you start, LocalSR fills each painted place from what is around it, before the other fixes and the upscale. Automatic fills thin things such as cables from the photo itself and thicker ones with a model. A large object in front of a detailed background can come out blurred or invented: look at the result.${previewSentence} Zoom in with the wheel; hold Space and drag to move the picture. B paints, E erases, [ and ] change the brush, and holding M hides the paint. Each photo keeps its own paint, and a photo without paint is left as it is.${missingSize ? ` The first start downloads ${missingSize}.` : ''}`;
}

/** The `?` of the bar while the area of a step is painted. */
export function areaTip(label: string): string {
  return `Paint where ${label} should work. Everywhere else the photo stays as it was before this step, and the edge of the paint is soft. Each photo keeps its own area; a photo without paint gets the step everywhere. B paints, E erases, [ and ] change the brush, and holding M hides the paint.`;
}

/** The `?` of the bar for Text. */
export function textTip(mac: boolean, stops = false): string {
  const alt = mac ? 'Option' : 'Alt';
  return `The outlined lines are the text LocalSR finds on this photo. When you start, each one is made again from the photo instead of being redrawn by the upscaler. Paint Text over lettering that was missed. Paint Not text over an outline that is no lettering, such as a fence or a pattern. Erase takes your paint off again, and your paint always wins over what is found. The lines are found again when the job runs, after the fixes, so an outline can sit a little differently. B paints Text, holding ${alt} paints Not text, E erases, [ and ] change the brush, and holding M hides the paint and the outlines. Each photo keeps its own paint.${stops ? ' Careful, Normal and Thorough set how readily lettering is found, for every photo.' : ''}`;
}

/** What the rows need to show the area line: the host offers it, a photo is open, its stroke counts. */
export interface AreaFacts {
  offered: boolean;
  open: boolean;
  /** The open photo's `step_areas`: strokes of each painted area. */
  painted: Record<string, number>;
}

export const NO_AREAS: AreaFacts = { offered: false, open: false, painted: {} };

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

/** The initial brush size when painting opens for a target on an image. */
export function defaultBrushSize(target: PaintTarget, image: Size): number {
  const limits = brushLimits(image);
  return target.kind === 'text' ? Math.min(limits.max, limits.first * 4) : limits.first;
}

/** The marks the photo has: its paint strokes, as the host counts them. */
export function paintMarks(strokes: readonly RepairStroke[]): number {
  return strokes.filter((stroke) => stroke.mode === 'paint').length;
}

/**
 * The centre of the last paint stroke (middle of its bounding box in source pixels), ignoring
 * erase strokes; null when there is no paint stroke with coordinates.
 */
export function lastPaintCentre(strokes: readonly RepairStroke[]): { x: number; y: number } | null {
  for (let index = strokes.length - 1; index >= 0; index--) {
    const stroke = strokes[index];
    if (stroke.mode !== 'paint' || stroke.points.length < 2) continue;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (let point = 0; point + 1 < stroke.points.length; point += 2) {
      const x = stroke.points[point];
      const y = stroke.points[point + 1];
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
    }
    return { x: (minX + maxX) / 2, y: (minY + maxY) / 2 };
  }
  return null;
}

/** Stroke count for a step (`text` counts both `paint` and `exclude`). */
export function stepMarks(step: string, strokes: readonly RepairStroke[]): number {
  return step === 'text'
    ? strokes.filter((stroke) => stroke.mode === 'paint' || stroke.mode === 'exclude').length
    : paintMarks(strokes);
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

const WIDEST_BRUSH = 1024;

/**
 * Swaps painted and unpainted: one paint stroke that covers the photo, then the old strokes with
 * their modes swapped (so what was painted is erased and what was erased is painted over it).
 * Null when the host's limits would not take the list. One new list, so Undo takes it back whole.
 */
export function inverted(strokes: readonly RepairStroke[], image: Size): RepairStroke[] | null {
  const width = Math.max(1, image.width);
  const height = Math.max(1, image.height);
  // Bands as wide as the brush allows, along the photo and back, overlapping by a tenth.
  const size = Math.min(WIDEST_BRUSH, Math.max(2, Math.ceil(Math.max(height, 2))));
  const half = size / 2;
  const last = Math.max(half, height - half);
  const step = Math.max(1, size * 0.9);
  const points: number[] = [];
  let forward = true;
  for (let y = Math.min(half, height / 2); ; y += step) {
    const row = Math.min(y, last);
    const [from, to] = forward ? [0, width] : [width, 0];
    points.push(oneDecimal(from), oneDecimal(row), oneDecimal(to), oneDecimal(row));
    forward = !forward;
    if (row >= last) break;
  }
  const cover: RepairStroke = { mode: 'paint', size, points };
  const swapped = strokes.map((stroke): RepairStroke => ({
    ...stroke,
    mode: stroke.mode === 'paint' ? 'erase' : 'paint',
  }));
  const next = [cover, ...swapped];
  const numbers = next.reduce((total, entry) => total + entry.points.length, 0);
  return next.length <= MAX_STROKES && numbers <= MAX_NUMBERS ? next : null;
}
