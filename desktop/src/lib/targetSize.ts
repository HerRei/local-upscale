/**
 * A photo's output size asked for in pixels or as a print size.
 *
 * Mirrors `desktop/src-tauri/src/target_size.rs` and `src/localsr/core/target_size.py`: all three
 * assert `tests/fixtures/target-size-cases.json`, and they use whole-number arithmetic that rounds
 * halves up, so they agree to the pixel. The engine resolves the real size from the photo's own
 * pixels; this resolves it for the plan and the viewer.
 */
import { writable } from 'svelte/store';
import { translate, type Translator } from './i18n';
import type { MediaItem, TargetSizeSetting, UiSettings } from './types';

export const MAX_EDGE = 65_535;
export const MIN_PPI = 1;
export const MAX_PPI = 2_400;
/** The largest enlargement a target may ask for. */
export const MAX_FACTOR = 16;
const MAX_OUTPUT_PIXELS = 1_000_000_000;
const MAX_PRINT_SIDE = 100_000;

/** The pixel box the host sends the engine as `target_size`. */
export interface TargetBox {
  max_width: number | null;
  max_height: number | null;
  match_orientation?: boolean;
}

/** How one photo reaches its box. */
export interface TargetPlan {
  width: number;
  height: number;
  /** The enlargement asked for; under 1.05 when no model runs. */
  factor: number;
  resampleOnly: boolean;
  /** The x2 or x4 mode of a main model that has modes of its own (1 for a resize). */
  modelScale: 1 | 2 | 4;
}

const inPpiRange = (ppi: number): boolean =>
  Number.isInteger(ppi) && ppi >= MIN_PPI && ppi <= MAX_PPI;

/** The box a setting makes, or why it makes none. */
export function targetBox(
  setting: TargetSizeSetting,
  tr: Translator = translate,
): TargetBox | string {
  if (setting.ppi != null && !inPpiRange(setting.ppi)) {
    return tr('targetSize.error.ppiRange', { min: MIN_PPI, max: MAX_PPI });
  }
  if (setting.kind === 'long_edge' || setting.kind === 'width' || setting.kind === 'height') {
    const pixels = setting.pixels ?? 0;
    if (!Number.isInteger(pixels) || pixels < 1 || pixels > MAX_EDGE) {
      return tr('targetSize.error.pixelsRange', { max: MAX_EDGE });
    }
    if (setting.kind === 'long_edge') return { max_width: pixels, max_height: pixels };
    if (setting.kind === 'width') return { max_width: pixels, max_height: null };
    return { max_width: null, max_height: pixels };
  }
  if (setting.kind === 'print') {
    const ppi = setting.ppi;
    if (ppi == null || !inPpiRange(ppi)) {
      return tr('targetSize.error.printPpiRange', { min: MIN_PPI, max: MAX_PPI });
    }
    if (setting.unit !== 'cm' && setting.unit !== 'in') {
      return tr('targetSize.error.unitInvalid');
    }
    const perInch = setting.unit === 'in' ? 1 : 1 / 2.54;
    const side = (size: number | undefined): number | string => {
      if (size == null || !Number.isFinite(size) || size <= 0 || size > MAX_PRINT_SIDE) {
        return tr('targetSize.error.printPositive');
      }
      const pixels = Math.round(size * perInch * ppi);
      if (pixels < 1 || pixels > MAX_EDGE) {
        return tr('targetSize.error.printTooLarge', {
          size,
          unit: setting.unit ?? '',
          ppi,
          pixels,
          max: MAX_EDGE,
        });
      }
      return pixels;
    };
    const width = side(setting.width);
    if (typeof width === 'string') return width;
    const height = side(setting.height);
    if (typeof height === 'string') return height;
    return { max_width: width, max_height: height, match_orientation: true };
  }
  return tr('targetSize.error.kindInvalid');
}

/** The size of a `width` x `height` photo in `box`, and the way to it; a string says why not. */
export function planTarget(
  box: TargetBox,
  width: number,
  height: number,
  tr: Translator = translate,
): TargetPlan | string {
  if (!(width > 0 && height > 0)) return tr('targetSize.error.noPixels');
  let boxW = box.max_width;
  let boxH = box.max_height;
  if (box.match_orientation && boxW != null && boxH != null) {
    if (width === height) {
      boxW = boxH = Math.min(boxW, boxH);
    } else if (width > height !== boxW > boxH && boxW !== boxH) {
      [boxW, boxH] = [boxH, boxW];
    }
  }
  let outW: number;
  let outH: number;
  // Whole numbers throughout (products stay below 2^53), halves rounded up.
  if (boxH == null || (boxW != null && boxW * height <= boxH * width)) {
    if (boxW == null) return tr('targetSize.error.boxEmpty');
    outW = boxW;
    outH = Math.max(1, Math.floor((2 * height * boxW + width) / (2 * width)));
  } else {
    outW = Math.max(1, Math.floor((2 * width * boxH + height) / (2 * height)));
    outH = boxH;
  }
  if (outW > MAX_EDGE || outH > MAX_EDGE || outW * outH > MAX_OUTPUT_PIXELS) {
    return tr('targetSize.error.tooLarge', { width, height, outW, outH });
  }
  const factor = Math.max(outW / width, outH / height);
  if (factor > MAX_FACTOR) {
    return tr('targetSize.error.tooMuchEnlargement', {
      outW,
      outH,
      factor: factor.toFixed(0),
      max: MAX_FACTOR,
    });
  }
  // Under 5 % above the photo on both sides: resampling alone (whole numbers, so a factor of
  // exactly 1.05 runs the model, as in the engine and the host).
  const resampleOnly = outW * 20 < width * 21 && outH * 20 < height * 21;
  return {
    width: outW,
    height: outH,
    factor,
    resampleOnly,
    modelScale: resampleOnly ? 1 : factor <= 2 ? 2 : 4,
  };
}

/** A size as it is written: `20`, `20.5`, never `20.00`. */
export function sizeNumber(value: number): string {
  return value.toFixed(2).replace(/0+$/, '').replace(/\.$/, '');
}

/** What a setting says without a photo: `3000 px`, `3000 px wide`, `2000 px high`, `20 × 30 cm at 300 PPI`. */
export function describeTarget(setting: TargetSizeSetting, tr: Translator = translate): string {
  if (setting.kind === 'width') {
    return tr('targetSize.describe.wide', { pixels: setting.pixels ?? 0 });
  }
  if (setting.kind === 'height') {
    return tr('targetSize.describe.high', { pixels: setting.pixels ?? 0 });
  }
  if (setting.kind === 'print') {
    return tr('targetSize.describe.print', {
      width: sizeNumber(setting.width ?? 0),
      height: sizeNumber(setting.height ?? 0),
      unit: setting.unit ?? '',
      ppi: setting.ppi ?? 0,
    });
  }
  return tr('targetSize.describe.pixels', { pixels: setting.pixels ?? 0 });
}

/** The ending of an output file's name: `_3000px`, `_w3000px`, `_h2000px`, `_20x30cm`. */
export function targetNameSuffix(setting: TargetSizeSetting): string {
  if (setting.kind === 'width') return `_w${setting.pixels}px`;
  if (setting.kind === 'height') return `_h${setting.pixels}px`;
  if (setting.kind === 'print') {
    return `_${sizeNumber(setting.width ?? 0)}x${sizeNumber(setting.height ?? 0)}${setting.unit}`;
  }
  return `_${setting.pixels}px`;
}

/**
 * The Upscale row of a photo with a target size: `Upscale to 3000 px`, and with one photo
 * `Upscale ×3.2 to 3000 × 2000 px` (the scale the photo gets) or `Resize to 3000 × 2000 px` when
 * no model runs. `sourceSizes` are the pixels of the photos the job is for.
 */
export function targetLabel(
  setting: TargetSizeSetting,
  sourceSizes: readonly (readonly [number, number])[] = [],
  /** No photo is enlarged, so no model runs: the row says Resize, whatever the photo count. */
  resizeOnly = false,
  tr: Translator = translate,
): string {
  const box = targetBox(setting, tr);
  if (typeof box !== 'string' && sourceSizes.length === 1) {
    const plan = planTarget(box, sourceSizes[0][0], sourceSizes[0][1], tr);
    if (typeof plan !== 'string') {
      const size = `${plan.width} × ${plan.height} px`;
      return plan.resampleOnly
        ? tr('targetSize.label.resizeTo', { target: size })
        : tr('targetSize.label.upscaleFactorTo', { factor: sizeNumber(plan.factor), size });
    }
  }
  const target = describeTarget(setting, tr);
  return tr(resizeOnly ? 'targetSize.label.resizeTo' : 'targetSize.label.upscaleTo', { target });
}

/** Whether the target only resizes every photo of the job, so no upscaling model is needed. */
export function targetOnlyResizes(
  setting: TargetSizeSetting,
  sourceSizes: readonly (readonly [number, number])[],
): boolean {
  const box = targetBox(setting);
  if (typeof box === 'string' || sourceSizes.length === 0) return false;
  return sourceSizes.every(([width, height]) => {
    const plan = planTarget(box, width, height);
    return typeof plan !== 'string' && plan.resampleOnly;
  });
}

/**
 * What the engine does for one photo: the model's own scale and the resize after it, for the
 * line under the Upscale row (`modelScale` is the scale of the chosen model: its native scale,
 * or for Kandinsky ImageSR the mode the plan names).
 */
export function targetScaleUsed(
  plan: TargetPlan,
  modelScale: number,
): { enlargedBy: number; resize: 'none' | 'down' | 'up' } {
  if (plan.resampleOnly) {
    return { enlargedBy: 1, resize: plan.factor < 1 ? 'down' : plan.factor > 1 ? 'up' : 'none' };
  }
  const resize = modelScale > plan.factor ? 'down' : modelScale < plan.factor ? 'up' : 'none';
  return { enlargedBy: modelScale, resize };
}

/**
 * The largest side the writer of an output format stores, where it is below `MAX_EDGE`: the
 * mirror of `format_max_edge` in `target_size.rs` (WebP 16383, JPEG 65500).
 */
export function formatMaxEdge(format: string): number {
  switch (format.toLowerCase()) {
    case 'webp':
      return 16_383;
    case 'jpg':
    case 'jpeg':
      return 65_500;
    default:
      return MAX_EDGE;
  }
}

/** The format a `formatLimitFact` names: WebP and JPEG store less than `MAX_EDGE`; null for the rest. */
function limitedFormatName(format: string): 'WebP' | 'JPEG' | null {
  const lower = format.toLowerCase();
  if (lower === 'webp') return 'WebP';
  if (lower === 'jpg' || lower === 'jpeg') return 'JPEG';
  return null;
}

/**
 * Why a `width` × `height` px photo cannot become `outW` × `outH` px in `format`: the format's own
 * limit for WebP and JPEG, otherwise (PNG, TIFF) the largest size LocalSR writes. Never names a
 * format the output is not.
 */
function tooLargeFor(
  format: string,
  photo: readonly [number, number],
  out: readonly [number, number],
  tr: Translator,
): string | null {
  if (limitedFormatName(format)) return null;
  return tr('targetSize.error.tooLarge', {
    width: photo[0],
    height: photo[1],
    outW: out[0],
    outH: out[1],
  });
}

/** `A WebP image holds at most 16383 pixels on a side.` */
export function formatLimitFact(format: string, tr: Translator = translate): string {
  const name = format.toLowerCase() === 'webp' ? 'WebP' : 'JPEG';
  return tr('targetSize.error.formatLimitFact', { format: name, limit: formatMaxEdge(format) });
}

/** `A WebP image holds at most 16383 pixels on a side. Choose a smaller size or another format.` */
export function formatLimitSentence(format: string, tr: Translator = translate): string {
  return tr('targetSize.error.formatLimitSentence', { fact: formatLimitFact(format, tr) });
}

/** Whether `problem` is a format-limit refusal (locale-safe replacement for `'holds at most'`). */
export function isFormatLimitProblem(
  problem: string,
  format: string,
  tr: Translator = translate,
): boolean {
  if (problem.includes('holds at most')) return true;
  if (problem === formatLimitSentence(format, tr)) return true;
  const name = format.toLowerCase() === 'webp' ? 'WebP' : 'JPEG';
  const limit = formatMaxEdge(format);
  const subjectPrefix = tr('targetSize.error.formatLimitSubject', {
    format: name,
    limit,
    subject: '\u0000',
    width: 0,
    height: 0,
  }).split('\u0000')[0];
  return Boolean(subjectPrefix && problem.startsWith(subjectPrefix));
}

/**
 * What a Format option adds to its name when the format cannot store a result with this long
 * edge: `up to 16383 px`; null when it can, or when the edge is not known.
 */
export function formatOptionLimit(
  format: string,
  edge: number,
  tr: Translator = translate,
): string | null {
  const limit = formatMaxEdge(format);
  return edge > limit ? tr('targetSize.formatOptionLimit', { limit }) : null;
}

/**
 * The foot line for an open photo whose result a factor or a print size makes too large for the
 * output `format`: `4× makes this photo 24000 px wide. A WebP image holds at most 16383 pixels on
 * a side.` A size in pixels is refused in its own popover, so it has none; nor has Same size, an
 * edit or a run with no photo.
 */
export function resultFormatWarning(
  settings: {
    output_scale: number;
    task?: string;
    target_size?: TargetSizeSetting | null;
  },
  format: string,
  photo: readonly [number, number] | undefined,
  tr: Translator = translate,
): string {
  if (!photo || settings.task !== 'upscale') return '';
  const target = settings.target_size;
  const limit = formatMaxEdge(format);
  if (
    target &&
    target.kind !== 'print' &&
    (target.kind === 'long_edge' || (target.pixels ?? 0) > limit)
  ) {
    return '';
  }
  const edge = resultEdge(settings, photo[0], photo[1]);
  if (edge <= limit) {
    if (!target && settings.output_scale > 1) {
      const outW = photo[0] * settings.output_scale;
      const outH = photo[1] * settings.output_scale;
      if (outW * outH > MAX_OUTPUT_PIXELS) {
        return tr('targetSize.error.tooLarge', { width: photo[0], height: photo[1], outW, outH });
      }
    }
    return '';
  }
  if (!limitedFormatName(format)) {
    // PNG and TIFF: no format fact to name (A-08); the size LocalSR cannot write.
    const box = target ? targetBox(target, tr) : null;
    const planned = box && typeof box !== 'string' ? planTarget(box, photo[0], photo[1], tr) : null;
    const out: [number, number] =
      planned && typeof planned !== 'string'
        ? [planned.width, planned.height]
        : [photo[0] * settings.output_scale, photo[1] * settings.output_scale];
    return tooLargeFor(format, photo, out, tr) ?? '';
  }
  const what = target
    ? target.kind === 'print'
      ? tr('targetSize.error.thePrintSize')
      : describeTarget(target, tr)
    : `${settings.output_scale}×`;
  return tr(
    photo[0] >= photo[1]
      ? 'targetSize.error.resultFormatWide'
      : 'targetSize.error.resultFormatTall',
    { what, edge, fact: formatLimitFact(format, tr) },
  );
}

/**
 * Why a setting cannot be used, or null: the box's own reason (`targetBox`), with a photo that
 * photo's (`planTarget`), then the limit of the output `format`. A size in pixels ends on at least
 * that many pixels, and with `photo` both sides of `width` and `height` are checked; a print size
 * depends on the photo's shape and is judged only with `photo` (its pixels).
 */
export function targetProblem(
  setting: TargetSizeSetting,
  format: string,
  photo?: readonly [number, number],
  tr: Translator = translate,
): string | null {
  const box = targetBox(setting, tr);
  if (typeof box === 'string') return box;
  const limit = formatMaxEdge(format);
  if (setting.kind !== 'print') {
    if (photo) {
      const plan = planTarget(box, photo[0], photo[1], tr);
      if (typeof plan === 'string') return plan;
      if ((setting.pixels ?? 0) <= limit && Math.max(plan.width, plan.height) > limit) {
        const name = format.toLowerCase() === 'webp' ? 'WebP' : 'JPEG';
        return tr('targetSize.error.formatLimitSubject', {
          format: name,
          limit,
          subject: tr('targetSize.error.thisOne'),
          width: plan.width,
          height: plan.height,
        });
      }
    }
    return (setting.pixels ?? 0) > limit ? formatLimitSentence(format, tr) : null;
  }
  if (!photo) return null;
  const plan = planTarget(box, photo[0], photo[1], tr);
  if (typeof plan === 'string') return plan;
  return Math.max(plan.width, plan.height) > limit ? formatLimitSentence(format, tr) : null;
}

/**
 * Why a native scale cannot be saved in `format` for `photo`, or null when it fits.
 * Mirrors `validate_scale_for_photo` in `target_size.rs`.
 */
export function scaleFormatProblem(
  scale: number,
  format: string,
  photo: readonly [number, number],
  name?: string,
  tr: Translator = translate,
): string | null {
  const factor = Math.max(1, scale);
  const outW = photo[0] * factor;
  const outH = photo[1] * factor;
  const limit = formatMaxEdge(format);
  // The target size's pixel limit holds for a native scale too (R1-08).
  if (Math.max(outW, outH) <= limit)
    return outW * outH > MAX_OUTPUT_PIXELS
      ? tr('targetSize.error.tooLarge', { width: photo[0], height: photo[1], outW, outH })
      : null;
  const lower = format.toLowerCase();
  if (lower === 'webp' || lower === 'jpg' || lower === 'jpeg') {
    const formatName = lower === 'webp' ? 'WebP' : 'JPEG';
    const subject = name || tr('targetSize.error.thisOne');
    return tr('targetSize.error.formatLimitSubject', {
      format: formatName,
      limit,
      subject,
      width: outW,
      height: outH,
    });
  }
  return tr('targetSize.error.tooLarge', { width: photo[0], height: photo[1], outW, outH });
}

export const allReady = (items: MediaItem[]): boolean =>
  items.length > 0 && items.every((media) => media.probe_status === 'ready');

export function targetSizeProblemFor(
  target: UiSettings['target_size'],
  draftProblem: string,
  format: string,
  items: MediaItem[],
  task: UiSettings['task'],
  restoringNow: boolean,
  scale: number,
  tr: Translator = translate,
): string {
  const readyImages = items.filter(
    (media) => media.kind === 'image' && media.width > 0 && media.height > 0,
  );
  if (!target) {
    if (task !== 'upscale' && task !== 'denoise') return '';
    const effectiveScale = restoringNow ? 1 : Math.max(1, scale);
    for (const media of readyImages) {
      const problem = scaleFormatProblem(
        effectiveScale,
        format,
        [media.width, media.height],
        readyImages.length === 1 ? undefined : media.name,
        tr,
      );
      if (problem) return problem;
    }
    return '';
  }
  if (draftProblem) return draftProblem;
  const one =
    readyImages.length === 1 ? ([readyImages[0].width, readyImages[0].height] as const) : undefined;
  const base = targetProblem(target, format, one, tr);
  if (base) return base;
  for (const media of readyImages) {
    const problem = targetProblem(target, format, [media.width, media.height], tr);
    if (problem) return problem;
  }
  return '';
}

/**
 * The output dimensions portion of the status-bar plan line for a target size, e.g.
 * `12000 × 8000 · 2×`, `3000 × 2000 · resize`, or `6000 × 4000 · original size`.
 */
export function targetDimensions(
  setting: TargetSizeSetting,
  width: number,
  height: number,
  tr: Translator = translate,
): string {
  const box = targetBox(setting, tr);
  if (typeof box !== 'string') {
    const plan = planTarget(box, width, height, tr);
    if (typeof plan !== 'string') {
      const size = `${plan.width} × ${plan.height}`;
      if (plan.width === width && plan.height === height) {
        return tr('targetSize.dimensions.original', { size });
      }
      return plan.resampleOnly
        ? tr('targetSize.dimensions.resize', { size })
        : tr('targetSize.dimensions.scale', { size, factor: sizeNumber(plan.factor) });
    }
  }
  return describeTarget(setting, tr);
}

/**
 * The long edge the result of a photo will have: the target size's when one is set and makes a
 * box, else the photo's long edge times the factor (1 when restoring).
 */
export function resultEdge(
  settings: { output_scale: number; target_size?: TargetSizeSetting | null },
  width: number,
  height: number,
  restoring = false,
): number {
  if (settings.target_size) {
    const box = targetBox(settings.target_size);
    if (typeof box !== 'string') {
      const plan = planTarget(box, width, height);
      if (typeof plan !== 'string') return Math.max(plan.width, plan.height);
    }
  }
  return Math.max(width, height) * (restoring ? 1 : settings.output_scale);
}

/** A number typed in a size field: whole or with up to two decimals, more than 0 and at most 100000. */
export function parseTargetField(text: string): number | null {
  const value = text.trim().replace(',', '.');
  if (!/^\d+(\.\d{1,2})?$/.test(value)) return null;
  const number = Number(value);
  return number > 0 && number <= MAX_PRINT_SIDE ? number : null;
}

// The last size in pixels this session wrote, which leaving a print size brings back.
let lastPixels = 0;

export function rememberPixels(pixels: number): void {
  lastPixels = pixels;
}

/** The last size in pixels of this session, or 4000 when none was written yet. */
export function recalledPixels(): number {
  return lastPixels || 4000;
}

/** What a first press of Custom writes: the long edge the Result head shows now, within the format. */
export function firstTarget(longEdge: number, format: string): TargetSizeSetting {
  const pixels = Math.max(1, Math.min(Math.round(longEdge) || 4000, formatMaxEdge(format)));
  lastPixels = pixels;
  return { kind: 'long_edge', pixels };
}

/**
 * The Result head of a target size: `3000 × 2000` when exactly one photo is the job's, else what
 * the setting says (`3000 px`, `3000 px wide`, `20 × 30 cm at 300 PPI`).
 */
export function targetResult(
  setting: TargetSizeSetting,
  photos: readonly (readonly [number, number])[],
  tr: Translator = translate,
): string {
  const box = targetBox(setting, tr);
  if (typeof box !== 'string' && photos.length === 1) {
    const plan = planTarget(box, photos[0][0], photos[0][1], tr);
    if (typeof plan !== 'string') return `${plan.width} × ${plan.height}`;
  }
  return describeTarget(setting, tr);
}

/** Validation reason of the open Custom size fields while invalid, or '' when valid/closed. */
export const targetSizeDraftProblem = writable('');

let activeTargetSizeFlush: (() => boolean) | null = null;

export function registerTargetSizeFlush(fn: (() => boolean) | null): void {
  activeTargetSizeFlush = fn;
}

/** Commits any valid unblurred Custom size draft before starting; returns false if invalid. */
export function flushTargetSizeDraft(): boolean {
  return activeTargetSizeFlush ? activeTargetSizeFlush() : true;
}
