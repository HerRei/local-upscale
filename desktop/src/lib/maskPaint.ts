import { generativeLimitPercent, REMOVE_GENERATIVE_LIMIT } from './fixRows';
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

/** The step id the host keeps an Edit's painted mask under. */
export const EDIT_MASK_STEP = 'edit';

/** Mask bounding box wider than this share of the Edit size shows the softer-output note. */
export const EDIT_MASK_SOFTER_RATIO = 1.5;

/** Colour takes a mask in the engine, but not in 0.7.0; Edit paints its mask in the composer. */
const NO_AREA = ['colour', EDIT_MASK_STEP];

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
  'B paints, E erases, [ and ] resize the brush, and holding M hides paint. Each photo keeps its own marks.';

/** The Dust & scratches `?` of the bar; with the fill model it names MI-GAN and its download. */
export function repairTip(model: boolean, missingSize: string): string {
  return model
    ? `${REPAIR_TIP_START}, a stain. Thin marks fill from adjacent pixels, and wider ones are filled by a small model, MI-GAN, before other fixes run. Keep the brush close to the mark. A mark over a face, lettering, or fine detail can still come out wrong. ${REPAIR_TIP_END}${missingSize ? ` The first start downloads ${missingSize}.` : ''}`
    : `${REPAIR_TIP_START}. Painted places fill from nearby pixels before other fixes run, which suits small marks on sky, walls, and skin. Wide areas or marks over fine detail come out smeared. ${REPAIR_TIP_END}`;
}

/** The Remove objects `?` of the bar; while MI-GAN is not downloaded the first start fetches it. */
export function removeTip(
  missingSize: string,
  preview = false,
  generativeLimit = REMOVE_GENERATIVE_LIMIT,
): string {
  const previewSentence = preview
    ? ' Preview ends painting and shows the fill on a square of the photo.'
    : '';
  const generativeSentence =
    generativeLimit > 0
      ? ` Generative is for small objects: up to ${generativeLimitPercent(generativeLimit)} % of the photo each.`
      : '';
  return `Paint slightly past the edge of what should go, including its shadow. Thin items like cables fill from nearby pixels, and larger ones fill with MI-GAN before other fixes run, where detailed backgrounds can look invented.${previewSentence} ${REPAIR_TIP_END}${generativeSentence}${missingSize ? ` The first start downloads ${missingSize}.` : ''}`;
}

/** The `?` of the bar while the area of a step is painted. */
export function areaTip(label: string): string {
  return `Paint where ${label} applies, with a soft edge and the rest of the photo left untouched. An unpainted photo runs ${label} everywhere. B paints, E erases, [ and ] resize the brush, and holding M hides paint.`;
}

/** The `?` of the bar while an Edit mask is painted. */
export const EDIT_MASK_TIP =
  'Paint where the edit applies, with a soft edge. Everything left unpainted stays exactly as it is. With no paint the edit covers the whole photo. B paints, E erases, [ and ] resize the brush, and holding M hides paint.';
export function textTip(mac: boolean, stops = false): string {
  const alt = mac ? 'Option' : 'Alt';
  return `Outlines show the text LocalSR found to rebuild from the original photo instead of letting the upscaler redraw it. Paint Text on missed lettering, hold ${alt} for Not text on false matches like fences, and press E to erase.${stops ? ' Careful, Normal, and Thorough set how readily lettering is found.' : ''}`;
}

/** What the rows need to show the area line: the host offers it, a photo is open, its stroke counts. */
export interface AreaFacts {
  offered: boolean;
  open: boolean;
  /** The open photo's `step_areas`: strokes of each painted area. */
  painted: Record<string, number>;
  /** Steps whose painted area is inverted on the open photo (`paintBounds(...).inverted`). */
  inverted?: Record<string, boolean>;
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
  return target.kind === 'text' || (target.kind === 'area' && target.step === EDIT_MASK_STEP)
    ? Math.min(limits.max, limits.first * 4)
    : limits.first;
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

function sameStroke(a: RepairStroke, b: RepairStroke): boolean {
  return (
    a.mode === b.mode &&
    a.size === b.size &&
    a.points.length === b.points.length &&
    a.points.every((value, index) => value === b.points[index])
  );
}

/**
 * Swaps painted and unpainted: one paint stroke that covers the photo, then the old strokes with
 * their modes swapped (so what was painted is erased and what was erased is painted over it).
 * Inverting an already-inverted list strips its leading cover stroke instead of stacking cover
 * pairs. Null when the host's limits would not take the list. One new list, so Undo takes it back
 * whole.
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
  const swapMode = (stroke: RepairStroke): RepairStroke => ({
    ...stroke,
    mode: stroke.mode === 'paint' ? 'erase' : 'paint',
  });
  if (strokes.length > 0 && sameStroke(strokes[0], cover)) {
    return strokes.slice(1).map(swapMode);
  }
  const next = [cover, ...strokes.map(swapMode)];
  const numbers = next.reduce((total, entry) => total + entry.points.length, 0);
  return next.length <= MAX_STROKES && numbers <= MAX_NUMBERS ? next : null;
}

export interface PaintBounds {
  left: number;
  top: number;
  right: number;
  bottom: number;
  inverted: boolean;
}

function pointNearStroke(stroke: RepairStroke, x: number, y: number): boolean {
  const r = stroke.size / 2;
  const pts = stroke.points;
  if (pts.length < 2) return false;
  if (pts.length === 2) return Math.hypot(x - pts[0], y - pts[1]) <= r;
  for (let i = 0; i + 3 < pts.length; i += 2) {
    const x0 = pts[i];
    const y0 = pts[i + 1];
    const x1 = pts[i + 2];
    const y1 = pts[i + 3];
    const dx = x1 - x0;
    const dy = y1 - y0;
    const len2 = dx * dx + dy * dy;
    const t = len2 === 0 ? 0 : Math.max(0, Math.min(1, ((x - x0) * dx + (y - y0) * dy) / len2));
    if (Math.hypot(x - (x0 + t * dx), y - (y0 + t * dy)) <= r) return true;
  }
  return false;
}

function strokeCoversCanvas(stroke: RepairStroke, image: Size): boolean {
  if (
    stroke.mode !== 'paint' ||
    stroke.points.length < 2 ||
    image.width <= 0 ||
    image.height <= 0
  ) {
    return false;
  }
  return (
    pointNearStroke(stroke, 0.5, 0.5) &&
    pointNearStroke(stroke, image.width - 0.5, 0.5) &&
    pointNearStroke(stroke, 0.5, image.height - 0.5) &&
    pointNearStroke(stroke, image.width - 0.5, image.height - 0.5) &&
    pointNearStroke(stroke, image.width / 2, image.height / 2)
  );
}

/** Source-pixel bounds of painted strokes clipped to `image`, noting whether the mask is inverted. */
export function paintBounds(strokes: readonly RepairStroke[], image: Size): PaintBounds | null {
  const width = Math.max(0, image.width);
  const height = Math.max(0, image.height);
  if (width <= 0 || height <= 0) return null;
  if (strokes.some((stroke) => strokeCoversCanvas(stroke, image))) {
    return { left: 0, top: 0, right: width, bottom: height, inverted: true };
  }
  let left = Infinity;
  let top = Infinity;
  let right = -Infinity;
  let bottom = -Infinity;
  for (const stroke of strokes) {
    if (stroke.mode !== 'paint' || stroke.points.length < 2) continue;
    const r = stroke.size / 2;
    for (let i = 0; i + 1 < stroke.points.length; i += 2) {
      const x = stroke.points[i];
      const y = stroke.points[i + 1];
      if (x - r < left) left = x - r;
      if (y - r < top) top = y - r;
      if (x + r > right) right = x + r;
      if (y + r > bottom) bottom = y + r;
    }
  }
  if (!Number.isFinite(left)) return null;
  const cl = Math.max(0, left);
  const ct = Math.max(0, top);
  const cr = Math.min(width, right);
  const cb = Math.min(height, bottom);
  if (cl >= cr || ct >= cb) return null;
  return { left: cl, top: ct, right: cr, bottom: cb, inverted: false };
}

/** True when a step's stroke list on `image` was inverted (`Everything but the paint`, W-26). */
export function isAreaInverted(strokes: readonly RepairStroke[], image: Size): boolean {
  return Boolean(paintBounds(strokes, image)?.inverted);
}

/** The `title` of a paint control on the photo a running job is processing (EQ-1). */
export const PAINT_CLOSED = 'This photo is being processed. Paint on it when it is done.';
