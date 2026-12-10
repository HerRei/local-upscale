import type { Point, Size } from './viewport';

export interface Region {
  x: number;
  y: number;
  width: number;
  height: number;
  target_width: number;
  target_height: number;
}

export interface RegionResult {
  bounds: Region;
  data_url: string;
  /** The crop has an alpha channel (the host reads it from the PNG it saved). */
  has_alpha?: boolean;
}

export interface PreviewRegions {
  original: Region | null;
  showing: Region | null;
  against: Region | null;
}

export function sameRegion(a: Region | null | undefined, b: Region | null | undefined): boolean {
  return (
    !!a &&
    !!b &&
    a.x === b.x &&
    a.y === b.y &&
    a.width === b.width &&
    a.height === b.height &&
    a.target_width === b.target_width &&
    a.target_height === b.target_height
  );
}

export function cropStyle(bounds: Region, image: Size): string {
  return `left:${(100 * bounds.x) / image.width}%;top:${(100 * bounds.y) / image.height}%;width:${(100 * bounds.width) / image.width}%;height:${(100 * bounds.height) / image.height}%`;
}

/** Screen pixels a zoom crop reaches past each edge of the view. */
const CROP_EDGE_MARGIN = 4;

export function visibleRegion(input: {
  image: Size;
  preview: Size;
  cell: Size;
  fit: Size;
  zoom: number;
  pan: Point;
  pixelRatio?: number;
}): Region | null {
  const { image, preview, cell, fit, zoom, pan } = input;
  const pixelRatio = Math.max(1, input.pixelRatio || 1);
  if (
    !preview.width ||
    !preview.height ||
    (fit.width * zoom * pixelRatio <= preview.width &&
      fit.height * zoom * pixelRatio <= preview.height)
  )
    return null;
  const scaleX = (fit.width * zoom) / image.width;
  const scaleY = (fit.height * zoom) / image.height;
  const left = (cell.width - fit.width * zoom) / 2 + pan.x;
  const top = (cell.height - fit.height * zoom) / 2 + pan.y;
  // WebKit draws the outermost pixel of a scaled image off-colour (a brighter line on a
  // red area), so the crop reaches past the view and that pixel stays out of sight.
  const marginX = CROP_EDGE_MARGIN / scaleX;
  const marginY = CROP_EDGE_MARGIN / scaleY;
  const x = Math.max(0, Math.floor(-left / scaleX - marginX));
  const y = Math.max(0, Math.floor(-top / scaleY - marginY));
  const right = Math.min(image.width, Math.ceil((cell.width - left) / scaleX + marginX));
  const bottom = Math.min(image.height, Math.ceil((cell.height - top) / scaleY + marginY));
  if (right <= x || bottom <= y) return null;
  return {
    x,
    y,
    width: right - x,
    height: bottom - y,
    target_width: Math.max(1, Math.min(2048, Math.ceil((right - x) * scaleX * pixelRatio))),
    target_height: Math.max(1, Math.min(2048, Math.ceil((bottom - y) * scaleY * pixelRatio))),
  };
}

export function previewRegionsFor(input: {
  cell: Size;
  fit: Size;
  zoom: number;
  pan: Point;
  pixelRatio?: number;
  comparisonView: 'original' | 'split' | 'enhanced';
  peeking: boolean;
  singleFrame: boolean;
  referenceIsResult: boolean;
  original?: { image: Size; preview: Size } | null;
  showing?: { image: Size; preview: Size } | null;
  against?: { image: Size; preview: Size } | null;
}): PreviewRegions {
  const common = {
    cell: input.cell,
    fit: input.fit,
    zoom: input.zoom,
    pan: input.pan,
    pixelRatio: input.pixelRatio,
  };
  const wantOriginal =
    !input.singleFrame &&
    Boolean(input.original) &&
    (input.peeking ||
      !input.showing ||
      (!input.referenceIsResult && input.comparisonView !== 'enhanced'));
  const wantShowing = Boolean(input.showing) && input.comparisonView !== 'original';
  const wantAgainst =
    !input.singleFrame &&
    input.referenceIsResult &&
    Boolean(input.against) &&
    input.comparisonView !== 'enhanced';
  return {
    original:
      wantOriginal && input.original ? visibleRegion({ ...common, ...input.original }) : null,
    showing: wantShowing && input.showing ? visibleRegion({ ...common, ...input.showing }) : null,
    against: wantAgainst && input.against ? visibleRegion({ ...common, ...input.against }) : null,
  };
}

/**
 * Whether a crop data URL holds transparency. The engine sends every crop as a PNG in RGB
 * or RGBA, so the colour type in the IHDR header tells (4 grey + alpha, 6 RGB + alpha).
 */
export function cropHasAlpha(dataUrl: string | undefined): boolean {
  const prefix = 'data:image/png;base64,';
  if (!dataUrl?.startsWith(prefix)) return false;
  try {
    // 36 base64 characters are the first 27 bytes: signature, IHDR length and type,
    // width, height, bit depth and colour type (byte 25).
    const header = atob(dataUrl.slice(prefix.length, prefix.length + 36));
    if (header.slice(12, 16) !== 'IHDR') return false;
    const colourType = header.charCodeAt(25);
    return colourType === 4 || colourType === 6;
  } catch {
    return false;
  }
}

/**
 * The clip of a picture drawn between `left` and `right` (percent of its width), with
 * a hole where its own sharper crop lies over it. A crop with transparency would show
 * the picture through its transparent parts a second time: a half-transparent area
 * looks three-quarters opaque inside the crop. Opaque crops need no hole and keep
 * `clip`, so no seam appears at their edges.
 */
export function clipUnderCrop(
  clip: string,
  band: { left: number; right: number },
  crop: { bounds: Region; image: Size; alpha: boolean } | null,
): string {
  if (!crop?.alpha || !crop.image.width || !crop.image.height) return clip;
  const { bounds, image } = crop;
  const x1 = Math.max(band.left, (100 * bounds.x) / image.width);
  const x2 = Math.min(band.right, (100 * (bounds.x + bounds.width)) / image.width);
  const y1 = Math.max(0, (100 * bounds.y) / image.height);
  const y2 = Math.min(100, (100 * (bounds.y + bounds.height)) / image.height);
  if (x2 <= x1 || y2 <= y1) return clip;
  const point = (x: number | string, y: number | string) =>
    `${typeof x === 'number' ? `${x}%` : x} ${typeof y === 'number' ? `${y}%` : y}`;
  // The browser places the crop on whole pixels and a clip in percent where it falls, so
  // the hole keeps 1 px inside the crop's own edges: the picture runs under the crop's
  // rim instead of leaving a line of background. Band and picture edges stay exact.
  const inward = (at: number, edge: boolean, sign: '+' | '-') =>
    edge ? at : `calc(${at}% ${sign} 1px)`;
  const left = inward(x1, x1 === band.left || x1 === 0, '+');
  const right = inward(x2, x2 === band.right || x2 === 100, '-');
  const top = inward(y1, y1 === 0, '+');
  const bottom = inward(y2, y2 === 100, '-');
  // One path: the band, then the hole; evenodd leaves the hole out.
  const path = [
    point(band.left, 0),
    point(band.right, 0),
    point(band.right, 100),
    point(band.left, 100),
    point(band.left, 0),
    point(left, top),
    point(right, top),
    point(right, bottom),
    point(left, bottom),
    point(left, top),
  ];
  return `clip-path: polygon(evenodd, ${path.join(', ')})`;
}

/**
 * Whether a crop has transparency. The app's crops are files, whose header the viewer
 * cannot read, so the host says; a data URL (the browser preview) is read directly.
 */
export function regionHasAlpha(
  region: Pick<RegionResult, 'data_url' | 'has_alpha'> | null | undefined,
): boolean {
  return Boolean(region && (region.has_alpha || cropHasAlpha(region.data_url)));
}
