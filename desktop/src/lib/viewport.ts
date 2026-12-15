export interface Size {
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

export interface PanBounds {
  x: number;
  y: number;
}

const MIN_DIMENSION = 1;

function positive(value: number): number {
  return Number.isFinite(value) && value > 0 ? value : MIN_DIMENSION;
}

export function fitSize(canvas: Size, image: Size, padding = 56): Size {
  const availableWidth = Math.max(MIN_DIMENSION, positive(canvas.width) - padding);
  const availableHeight = Math.max(MIN_DIMENSION, positive(canvas.height) - padding);
  const imageWidth = positive(image.width);
  const imageHeight = positive(image.height);
  const scale = Math.min(availableWidth / imageWidth, availableHeight / imageHeight);

  return {
    width: Math.max(MIN_DIMENSION, imageWidth * scale),
    height: Math.max(MIN_DIMENSION, imageHeight * scale),
  };
}

/**
 * Zoom is expressed relative to the fitted view. A large source therefore
 * gets enough headroom to reach at least 1:1 source pixels, while ordinary
 * previews keep the familiar 800% ceiling. Two-times source pixels is useful
 * for inspecting reconstruction artifacts without allowing unbounded CSS
 * transforms.
 */
export function zoomLimits(
  image: Size,
  fitted: Size,
): { min: number; max: number; actual: number } {
  const actual = Math.max(
    positive(image.width) / positive(fitted.width),
    positive(image.height) / positive(fitted.height),
  );
  return {
    // Fit is 1. A tiny source is enlarged at Fit, so its true 1:1 view is
    // below 1 and must remain reachable from the dedicated control.
    min: Math.min(1, actual),
    max: Math.min(64, Math.max(8, actual * 2)),
    actual,
  };
}

export function panBounds(canvas: Size, fitted: Size, zoom: number): PanBounds {
  return {
    x: Math.max(0, (positive(fitted.width) * zoom - positive(canvas.width)) / 2),
    y: Math.max(0, (positive(fitted.height) * zoom - positive(canvas.height)) / 2),
  };
}

export function clampPan(point: Point, bounds: PanBounds): Point {
  return {
    x: Math.max(-bounds.x, Math.min(bounds.x, point.x)),
    y: Math.max(-bounds.y, Math.min(bounds.y, point.y)),
  };
}

export interface ComparisonGeometry {
  /** Divider position in canvas pixels from the left edge. */
  x: number;
  /** The same position in percent of the canvas width. */
  percent: number;
  /** Visible part of the image, in canvas pixels. */
  left: number;
  right: number;
  top: number;
  bottom: number;
  /** Handle centre in canvas pixels from the top. */
  handleY: number;
  /** Where the divider cuts the image, in percent of the image width. */
  imagePercent: number;
  /** Share of the visible image width that shows the result. */
  enhancedPercent: number;
}

/**
 * The comparison divider lives in canvas coordinates: `compare` is a
 * percentage of the canvas width, so zooming and panning move both images
 * under a divider that keeps its place, thickness and handle. It is held on
 * the visible part of the image, so a deep zoom always shows both sides.
 */
export function comparisonGeometry(
  canvas: Size,
  fitted: Size,
  zoom: number,
  pan: Point,
  compare: number,
  handleRadius = 19,
): ComparisonGeometry {
  const scale = positive(zoom);
  const canvasWidth = positive(canvas.width);
  const canvasHeight = positive(canvas.height);
  const width = positive(fitted.width) * scale;
  const height = positive(fitted.height) * scale;
  const left = canvasWidth / 2 + pan.x - width / 2;
  const top = canvasHeight / 2 + pan.y - height / 2;
  const visibleLeft = Math.max(0, Math.min(canvasWidth, left));
  const visibleRight = Math.max(visibleLeft, Math.min(canvasWidth, left + width));
  const visibleTop = Math.max(0, Math.min(canvasHeight, top));
  const visibleBottom = Math.max(visibleTop, Math.min(canvasHeight, top + height));
  const wanted = (canvasWidth * (Number.isFinite(compare) ? compare : 50)) / 100;
  const x = Math.max(visibleLeft, Math.min(visibleRight, wanted));
  // The handle follows the vertical middle of the canvas, not of the image.
  const handleY =
    visibleBottom - visibleTop >= 2 * handleRadius
      ? Math.max(
          visibleTop + handleRadius,
          Math.min(visibleBottom - handleRadius, canvasHeight / 2),
        )
      : (visibleTop + visibleBottom) / 2;
  const visibleWidth = visibleRight - visibleLeft;
  return {
    x,
    percent: (x / canvasWidth) * 100,
    left: visibleLeft,
    right: visibleRight,
    top: visibleTop,
    bottom: visibleBottom,
    handleY,
    imagePercent: Math.max(0, Math.min(100, ((x - left) / width) * 100)),
    enhancedPercent: visibleWidth > 0 ? ((visibleRight - x) / visibleWidth) * 100 : 0,
  };
}

/** Keep the image coordinate below the pointer fixed while zooming. */
export function pointerCenteredPan(
  current: Point,
  pointerFromCanvasCenter: Point,
  currentZoom: number,
  nextZoom: number,
  bounds: PanBounds,
): Point {
  const ratio = nextZoom / Math.max(currentZoom, Number.EPSILON);
  return clampPan(
    {
      x: pointerFromCanvasCenter.x - (pointerFromCanvasCenter.x - current.x) * ratio,
      y: pointerFromCanvasCenter.y - (pointerFromCanvasCenter.y - current.y) * ratio,
    },
    bounds,
  );
}

/**
 * Undo a scroll of a box that clips a zoomed stage. `overflow: clip` stops it where the engine
 * has it; elsewhere focus on a control inside, or scrollIntoView, scrolls the box, and the
 * picture would no longer stand where pan (and the sharp crops) say it does.
 */
export function unscroll(event: Event): void {
  const box = event.currentTarget;
  if (box instanceof HTMLElement && (box.scrollTop || box.scrollLeft)) {
    box.scrollTop = 0;
    box.scrollLeft = 0;
  }
}

/** Minimum screen width (px) at which opening the preview square keeps the current zoom (W-18 #2). */
export const SQUARE_KEEP_ZOOM_PX = 240;
/** Minimum margin (px) kept between the preview square + pill and the viewer edges (W-18 #3). */
export const SQUARE_VIEW_MARGIN = 12;

export interface SquareRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/**
 * Zoom for opening the preview square (relative to Fit, where 1 is 100 %).
 * Opening the square never zooms in: if the square is at least 240 screen px wide at the
 * current zoom, the zoom stays; otherwise the view goes to 100 % (Fit = 1), still never
 * zooming in above `currentZoom`.
 */
export function squareOpeningZoom(
  image: Size,
  fitted: Size,
  square: number,
  currentZoom: number,
): number {
  const zoom = positive(currentZoom);
  const screenWidth = (positive(square) / positive(image.width)) * positive(fitted.width) * zoom;
  if (screenWidth >= SQUARE_KEEP_ZOOM_PX) return zoom;
  return Math.min(zoom, 1);
}

/**
 * Pan that scrolls the viewer so the whole preview square and its pill above it stay inside
 * `canvas` with `margin` px to spare (default 12 px). When `centre` is true, starts centred on
 * the square; otherwise keeps `pan` and shifts only as far as needed.
 */
export function panSquareIntoView(options: {
  region: SquareRect;
  image: Size;
  fitted: Size;
  zoom: number;
  canvas: Size;
  pan: Point;
  pillHeight?: number;
  pillWidth?: number;
  margin?: number;
  centre?: boolean;
}): Point {
  const margin = options.margin ?? SQUARE_VIEW_MARGIN;
  const pillHeight = Math.max(0, options.pillHeight ?? 32);
  const pillWidth = Math.max(0, options.pillWidth ?? 0);
  const cw = positive(options.canvas.width);
  const ch = positive(options.canvas.height);
  const iw = positive(options.image.width);
  const ih = positive(options.image.height);
  const scaledW = positive(options.fitted.width) * positive(options.zoom);
  const scaledH = positive(options.fitted.height) * positive(options.zoom);

  const sqLeftRel = (options.region.x / iw - 0.5) * scaledW;
  const sqRightRel = ((options.region.x + options.region.width) / iw - 0.5) * scaledW;
  const sqTopRel = (options.region.y / ih - 0.5) * scaledH;
  const sqBottomRel = ((options.region.y + options.region.height) / ih - 0.5) * scaledH;
  const sqCenterXRel = (sqLeftRel + sqRightRel) / 2;
  const sqCenterYRel = (sqTopRel + sqBottomRel) / 2;

  const boxLeftRel = Math.min(sqLeftRel, sqCenterXRel - pillWidth / 2);
  const boxRightRel = Math.max(sqRightRel, sqCenterXRel + pillWidth / 2);
  const boxTopRel = sqTopRel - pillHeight;
  const boxBottomRel = sqBottomRel;

  let x = options.centre ? -sqCenterXRel : options.pan.x;
  let y = options.centre ? -sqCenterYRel + pillHeight / 2 : options.pan.y;

  const mx = cw > 2 * margin ? margin : 0;
  const my = ch > 2 * margin ? margin : 0;

  const availW = cw - 2 * mx;
  if (availW <= 0 || boxRightRel - boxLeftRel >= availW) {
    x = -(boxLeftRel + boxRightRel) / 2;
  } else {
    const left = cw / 2 + x + boxLeftRel;
    const right = cw / 2 + x + boxRightRel;
    if (left < mx) x += mx - left;
    else if (right > cw - mx) x -= right - (cw - mx);
  }

  const availH = ch - 2 * my;
  if (ch <= pillHeight + 2 * my) {
    y = -sqCenterYRel + pillHeight / 2;
  } else if (boxBottomRel - boxTopRel >= availH) {
    y = my - ch / 2 - boxTopRel;
  } else {
    const top = ch / 2 + y + boxTopRel;
    const bottom = ch / 2 + y + boxBottomRel;
    if (top < my) y += my - top;
    else if (bottom > ch - my) y -= bottom - (ch - my);
  }

  const maxX = Math.max(0, (scaledW - cw) / 2 + mx);
  const minY = -Math.max(0, (scaledH - ch) / 2 + my);
  const maxY = Math.max(0, (scaledH - ch) / 2 + pillHeight + my);
  return {
    x: Math.max(-maxX, Math.min(maxX, x)),
    y: Math.max(minY, Math.min(maxY, y)),
  };
}
