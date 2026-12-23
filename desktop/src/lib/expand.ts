/**
 * Geometry of Generative Expand (Labs, issue #270): how many pixels are added on each side of
 * a photo. Pure functions; the limits equal the engine's (`src/localsr/core/image_expand.py`)
 * and both assert `tests/fixtures/expand-cases.json`.
 */

export interface Sides {
  left: number;
  top: number;
  right: number;
  bottom: number;
}
export type Edge = keyof Sides;
export interface Size {
  width: number;
  height: number;
}

/** At most this share of the photo's width / height on each side. */
export const SIDE_SHARE_LIMIT = 0.5;
export const MAX_PASSES = 2;
/** The expanded picture, in pixels. */
export const MAX_TOTAL_PIXELS = 50_000_000;
export const MIN_SIDE = 64;
/** The photo snaps to the middle within this many screen pixels. */
export const SNAP_SCREEN_PX = 6;

export const NO_SIDES: Sides = { left: 0, top: 0, right: 0, bottom: 0 };
export const SHAPES = ['free', 'original', '1:1', '4:3', '3:2', '16:9', '4:5', '9:16'] as const;
export type Shape = (typeof SHAPES)[number];

const horizontal = (edge: Edge): boolean => edge === 'left' || edge === 'right';
const extent = (photo: Size, edge: Edge): number => (horizontal(edge) ? photo.width : photo.height);

export function sideLimit(photo: Size, edge: Edge): number {
  return Math.floor(extent(photo, edge) * SIDE_SHARE_LIMIT);
}

/** Some side is at its limit (half of the photo): the bar says so. */
export function atSideLimit(photo: Size, sides: Sides): boolean {
  return (['left', 'top', 'right', 'bottom'] as const).some(
    (edge) => sides[edge] > 0 && sides[edge] >= sideLimit(photo, edge),
  );
}

export function newSize(photo: Size, sides: Sides): Size {
  return {
    width: photo.width + sides.left + sides.right,
    height: photo.height + sides.top + sides.bottom,
  };
}

export function total(sides: Sides): number {
  return sides.left + sides.top + sides.right + sides.bottom;
}

export function isEmpty(sides: Sides): boolean {
  return total(sides) === 0;
}

export function tooSmall(photo: Size): boolean {
  return Math.min(photo.width, photo.height) < MIN_SIDE;
}

export function withinCeiling(photo: Size, sides: Sides): boolean {
  const size = newSize(photo, sides);
  return size.width * size.height <= MAX_TOTAL_PIXELS;
}

/** Each side held to 0..half of the photo, and the total to the pixel ceiling. */
export function clampSides(photo: Size, sides: Sides): Sides {
  const out = { ...sides };
  for (const edge of ['left', 'top', 'right', 'bottom'] as const) {
    out[edge] = Math.max(0, Math.min(sideLimit(photo, edge), Math.round(sides[edge])));
  }
  // Over the ceiling: take pixels back from the largest side until it fits.
  while (!withinCeiling(photo, out) && total(out) > 0) {
    const edge = (['left', 'top', 'right', 'bottom'] as const).reduce((a, b) =>
      out[a] >= out[b] ? a : b,
    );
    out[edge] = Math.max(0, out[edge] - Math.max(1, Math.round(extent(photo, edge) / 100)));
  }
  return out;
}

/** The passes the engine runs: half the side limit (rounded up) each, so two always reach it. */
export function planPasses(photo: Size, sides: Sides): Sides[] {
  const limit = (edge: Edge): number => Math.ceil(sideLimit(photo, edge) / 2);
  const first = { left: 0, top: 0, right: 0, bottom: 0 };
  const rest = { left: 0, top: 0, right: 0, bottom: 0 };
  for (const edge of ['left', 'top', 'right', 'bottom'] as const) {
    first[edge] = Math.min(sides[edge], limit(edge));
    rest[edge] = sides[edge] - first[edge];
  }
  const passes: Sides[] = [];
  if (total(first) > 0) passes.push(first);
  if (total(rest) > 0) passes.push(rest);
  return passes;
}

export function ratioOf(shape: Shape, photo: Size): number | null {
  if (shape === 'free') return null;
  if (shape === 'original') return photo.width / photo.height;
  const [w, h] = shape.split(':').map(Number);
  return w / h;
}

/** The smallest size of `shape` that holds the photo, or null when it needs too much. */
export function shapeSize(photo: Size, shape: Shape): Size | null {
  const ratio = ratioOf(shape, photo);
  if (ratio === null) return null;
  let width = photo.width;
  let height = Math.round(width / ratio);
  if (height < photo.height) {
    height = photo.height;
    width = Math.round(height * ratio);
  }
  return { width, height };
}

export function shapeTooLarge(photo: Size, shape: Shape): boolean {
  const size = shapeSize(photo, shape);
  if (!size) return false;
  return (
    size.width - photo.width > 2 * sideLimit(photo, 'left') ||
    size.height - photo.height > 2 * sideLimit(photo, 'top') ||
    !withinCeiling(photo, {
      left: size.width - photo.width,
      top: size.height - photo.height,
      right: 0,
      bottom: 0,
    })
  );
}

/** Split `added` over two opposite sides by the share `first` (0..1) the first side had. */
function split(
  added: number,
  firstShare: number,
  limitFirst: number,
  limitSecond: number,
): [number, number] {
  let a = Math.round(added * firstShare);
  let b = added - a;
  if (a > limitFirst) {
    b += a - limitFirst;
    a = limitFirst;
  }
  if (b > limitSecond) {
    a = Math.min(limitFirst, a + b - limitSecond);
    b = limitSecond;
  }
  return [a, b];
}

/** The sides for a locked shape: its smallest size, the photo centred (or where it was). */
export function applyShape(photo: Size, sides: Sides, shape: Shape): Sides {
  const size = shapeSize(photo, shape);
  if (!size) return sides;
  const addW = size.width - photo.width;
  const addH = size.height - photo.height;
  const shareX = sides.left + sides.right > 0 ? sides.left / (sides.left + sides.right) : 0.5;
  const shareY = sides.top + sides.bottom > 0 ? sides.top / (sides.top + sides.bottom) : 0.5;
  const [left, right] = split(addW, shareX, sideLimit(photo, 'left'), sideLimit(photo, 'right'));
  const [top, bottom] = split(addH, shareY, sideLimit(photo, 'top'), sideLimit(photo, 'bottom'));
  return { left, top, right, bottom };
}

/** Where the limit lets a new size go: `min` is the photo's own size, `max` adds both halves. */
export function fieldRange(photo: Size, axis: 'width' | 'height'): { min: number; max: number } {
  const edge = axis === 'width' ? 'left' : 'top';
  const own = axis === 'width' ? photo.width : photo.height;
  return { min: own, max: own + 2 * sideLimit(photo, edge) };
}

/** A typed width or height: nearest allowed value; with a locked shape the other follows. */
export function setField(
  photo: Size,
  sides: Sides,
  axis: 'width' | 'height',
  value: number,
  shape: Shape,
): Sides {
  const ratio = ratioOf(shape, photo);
  const range = fieldRange(photo, axis);
  let target = Math.max(range.min, Math.min(range.max, Math.round(value)));
  let width = axis === 'width' ? target : 0;
  let height = axis === 'height' ? target : 0;
  if (ratio !== null) {
    if (axis === 'width') height = Math.round(target / ratio);
    else width = Math.round(target * ratio);
    const wr = fieldRange(photo, 'width');
    const hr = fieldRange(photo, 'height');
    // The other axis must also hold the photo and stay inside its limit.
    if (height < hr.min || height > hr.max || width < wr.min || width > wr.max) {
      height = Math.max(hr.min, Math.min(hr.max, height));
      width = Math.max(wr.min, Math.min(wr.max, width));
      if (axis === 'width') width = Math.round(height * ratio);
      else height = Math.round(width / ratio);
      width = Math.max(wr.min, Math.min(wr.max, width));
      height = Math.max(hr.min, Math.min(hr.max, height));
    }
  } else if (axis === 'width') {
    height = photo.height + sides.top + sides.bottom;
  } else {
    width = photo.width + sides.left + sides.right;
  }
  target = 0;
  const shareX = sides.left + sides.right > 0 ? sides.left / (sides.left + sides.right) : 0.5;
  const shareY = sides.top + sides.bottom > 0 ? sides.top / (sides.top + sides.bottom) : 0.5;
  const [left, right] = split(
    width - photo.width,
    shareX,
    sideLimit(photo, 'left'),
    sideLimit(photo, 'right'),
  );
  const [top, bottom] = split(
    height - photo.height,
    shareY,
    sideLimit(photo, 'top'),
    sideLimit(photo, 'bottom'),
  );
  return clampSides(photo, { left, top, right, bottom });
}

/**
 * Drag an edge to add `added` pixels there. Free: only that side moves. Locked shape: the frame
 * scales in the shape, the opposite edge stays, the other axis grows by the placement shares.
 */
export function moveEdge(
  photo: Size,
  sides: Sides,
  edge: Edge,
  added: number,
  shape: Shape,
): Sides {
  const next = {
    ...sides,
    [edge]: Math.max(0, Math.min(sideLimit(photo, edge), Math.round(added))),
  };
  const ratio = ratioOf(shape, photo);
  if (ratio === null) return clampSides(photo, next);
  const axis = horizontal(edge) ? 'width' : 'height';
  const size = newSize(photo, next);
  // The frame scales in its shape; the other axis follows by the placement shares.
  return setField(photo, next, axis, axis === 'width' ? size.width : size.height, shape);
}

export function readout(
  photo: Size,
  sides: Sides,
  edge: Edge,
): { pixels: number; percent: number } {
  const pixels = sides[edge];
  return { pixels, percent: Math.round((pixels / extent(photo, edge)) * 100) };
}

/**
 * Where an edge's readout ("+800 px · 50 %") goes, in the viewer's pixels: on the inner side of
 * the handle (towards the photo), clear of the 24-px handle, then clamped into the viewer, so it is
 * never cut by the viewer's edge: not at the cap, not with the handle in a corner, not zoomed in.
 */
export function placeReadout(
  edge: Edge,
  handle: { x: number; y: number },
  box: Size,
  viewer: Size,
  gap = 14,
  margin = 8,
): { left: number; top: number } {
  const left =
    edge === 'right'
      ? handle.x - gap - box.width
      : edge === 'left'
        ? handle.x + gap
        : handle.x - box.width / 2;
  const top =
    edge === 'bottom'
      ? handle.y - gap - box.height
      : edge === 'top'
        ? handle.y + gap
        : handle.y - box.height / 2;
  const clamp = (value: number, room: number, size: number): number =>
    Math.max(margin, Math.min(value, room - size - margin));
  return {
    left: Math.round(clamp(left, viewer.width, box.width)),
    top: Math.round(clamp(top, viewer.height, box.height)),
  };
}

/** Arrow keys on an edge: the outward arrow adds 1 % (Shift 5 %), the other takes it back. */
export function nudgeEdge(
  photo: Size,
  sides: Sides,
  edge: Edge,
  key: 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown' | 'Home' | 'End',
  shift: boolean,
  shape: Shape = 'free',
): Sides {
  if (key === 'Home') return moveEdge(photo, sides, edge, 0, shape);
  if (key === 'End') return moveEdge(photo, sides, edge, sideLimit(photo, edge), shape);
  const outward = { left: 'ArrowLeft', right: 'ArrowRight', top: 'ArrowUp', bottom: 'ArrowDown' }[
    edge
  ];
  const inward = { left: 'ArrowRight', right: 'ArrowLeft', top: 'ArrowDown', bottom: 'ArrowUp' }[
    edge
  ];
  const step = Math.max(1, Math.round(extent(photo, edge) * (shift ? 0.05 : 0.01)));
  if (key === outward) return moveEdge(photo, sides, edge, sides[edge] + step, shape);
  if (key === inward) return moveEdge(photo, sides, edge, sides[edge] - step, shape);
  return sides;
}

/**
 * Slide the photo inside the frame by (dx, dy) source pixels: the frame stays, the shares of
 * its two opposite sides change. Snaps to the middle within SNAP_SCREEN_PX / `scale` pixels.
 */
export function placePhoto(photo: Size, sides: Sides, dx: number, dy: number, scale = 1): Sides {
  const slide = (
    a: number,
    b: number,
    shift: number,
    edgeA: Edge,
    edgeB: Edge,
  ): [number, number] => {
    const sum = a + b;
    let first = Math.round(a + shift);
    const lo = Math.max(0, sum - sideLimit(photo, edgeB));
    const hi = Math.min(sum, sideLimit(photo, edgeA));
    first = Math.max(lo, Math.min(hi, first));
    const middle = sum / 2;
    if (Math.abs(first - middle) * scale <= SNAP_SCREEN_PX && middle >= lo && middle <= hi) {
      first = Math.round(middle);
    }
    return [first, sum - first];
  };
  const [left, right] = slide(sides.left, sides.right, dx, 'left', 'right');
  const [top, bottom] = slide(sides.top, sides.bottom, dy, 'top', 'bottom');
  return { left, top, right, bottom };
}

/** Can the photo move along this axis (is there room between its two sides)? */
export function canSlide(photo: Size, sides: Sides, axis: 'x' | 'y'): boolean {
  const [a, b, ea, eb]: [number, number, Edge, Edge] =
    axis === 'x'
      ? [sides.left, sides.right, 'left', 'right']
      : [sides.top, sides.bottom, 'top', 'bottom'];
  const sum = a + b;
  return Math.min(sum, sideLimit(photo, ea)) > Math.max(0, sum - sideLimit(photo, eb));
}

/** The request's `expand` field, or undefined for no expansion. */
export function toRequest(sides: Sides | undefined): Sides | undefined {
  if (!sides || isEmpty(sides)) return undefined;
  return { left: sides.left, top: sides.top, right: sides.right, bottom: sides.bottom };
}
