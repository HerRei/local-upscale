import { DEREFLECT_FAMILY } from './dereflect';
import { formatNumber, translate, type Translator } from './i18n';
import { displayName, type PlanStage } from './plan';
import { planLine } from './planLine';
import { panBounds, type Point, type Size } from './viewport';
import type {
  PatchRegion,
  PatchState,
  PatchStep,
  PreviewPatchSize,
  StartBatchInput,
  UiSettings,
} from './types';

/** Default preview square side in source pixels, or the picture's shorter side when smaller. */
export const PATCH_SIZE: PreviewPatchSize = 384;
export const PREVIEW_PATCH_SIZES: readonly PreviewPatchSize[] = [192, 256, 384, 512, 768];
const PATCH_PADDING = 32;
const SNAP = 16;
const STEP = 32;
const STEP_SHIFT = 128;

export function normalizePatchSize(value: unknown): PreviewPatchSize {
  return typeof value === 'number' &&
    (PREVIEW_PATCH_SIZES as readonly number[]).includes(value)
    ? (value as PreviewPatchSize)
    : PATCH_SIZE;
}

export interface PatchPixels {
  width: number;
  height: number;
  /** RGBA, as `ImageData.data`. */
  data: ArrayLike<number>;
}

export function sideFor(image: Size, preferredSize: number = PATCH_SIZE): number {
  return Math.max(1, Math.min(normalizePatchSize(preferredSize), image.width, image.height));
}

function snapAxis(value: number, side: number, extent: number): number {
  const room = Math.max(0, extent - side);
  const snapped = Math.round(value / SNAP) * SNAP;
  return Math.max(0, Math.min(snapped, Math.floor(room / SNAP) * SNAP));
}

export interface PatchPanBounds {
  x: number;
  minY: number;
  maxY: number;
}

/**
 * Pan limits while the preview square sits over the canvas: the sides and bottom keep `margin`
 * px of breathing room when zoomed in, while the top edge can pan down to `topInset` so a square
 * near the top of the photo keeps its pill inside the viewer.
 */
export function patchPanBounds(
  canvas: Size,
  fitted: Size,
  zoom: number,
  topInset = 0,
  margin = 0,
): PatchPanBounds {
  const base = panBounds(canvas, fitted, zoom);
  const scaledWidth = Math.max(1, fitted.width) * zoom;
  const scaledHeight = Math.max(1, fitted.height) * zoom;
  const halfExcessX = (scaledWidth - Math.max(1, canvas.width)) / 2;
  const halfExcessY = (scaledHeight - Math.max(1, canvas.height)) / 2;
  const x = margin > 0 ? Math.max(0, halfExcessX + margin) : base.x;
  const minY = margin > 0 ? -Math.max(0, halfExcessY + margin) : -base.y;
  if (!(topInset > 0)) {
    return { x, minY, maxY: -minY };
  }
  return {
    x,
    minY,
    maxY: Math.max(topInset / 2, halfExcessY + topInset),
  };
}

export function clampPatchPan(point: Point, bounds: PatchPanBounds): Point {
  return {
    x: Math.max(-bounds.x, Math.min(bounds.x, point.x)),
    y: Math.max(bounds.minY, Math.min(bounds.maxY, point.y)),
  };
}

export interface ScreenRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/** Where the square is on the canvas (px from its top left), for the viewer's zoom and pan. */
export function frameOnScreen(
  region: PatchRegion,
  image: Size,
  stage: Size,
  zoom: number,
  pan: { x: number; y: number },
  canvas: Size,
): ScreenRect {
  const width = stage.width * zoom;
  const height = stage.height * zoom;
  const left = canvas.width / 2 + pan.x + (region.x / image.width - 0.5) * width;
  const top = canvas.height / 2 + pan.y + (region.y / image.height - 0.5) * height;
  return {
    left,
    top,
    right: left + (region.width / image.width) * width,
    bottom: top + (region.height / image.height) * height,
  };
}

/** Positions snap to 16 px and stay inside the picture. */
export function snapRegion(
  region: Pick<PatchRegion, 'x' | 'y'> & Partial<PatchRegion>,
  image: Size,
  preferredSize: number = PATCH_SIZE,
): PatchRegion {
  const side = sideFor(image, preferredSize);
  return {
    x: snapAxis(region.x, side, image.width),
    y: snapAxis(region.y, side, image.height),
    width: side,
    height: side,
  };
}

/** The square centred on a point of the picture (source pixels), snapped and kept inside. */
export function placeRegion(
  point: { x: number; y: number },
  image: Size,
  preferredSize: number = PATCH_SIZE,
): PatchRegion {
  const side = sideFor(image, preferredSize);
  return snapRegion({ x: point.x - side / 2, y: point.y - side / 2 }, image, preferredSize);
}

/** Resize the square while keeping its current centre as closely as 16 px snapping and bounds allow. */
export function resizePatchRegion(
  region: PatchRegion,
  preferredSize: number,
  image: Size,
): PatchRegion {
  const cx = region.x + region.width / 2;
  const cy = region.y + region.height / 2;
  return placeRegion({ x: cx, y: cy }, image, preferredSize);
}

export function centreRegion(image: Size, preferredSize: number = PATCH_SIZE): PatchRegion {
  const side = sideFor(image, preferredSize);
  return snapRegion(
    { x: (image.width - side) / 2, y: (image.height - side) / 2 },
    image,
    preferredSize,
  );
}

function luminance(pixels: PatchPixels, x: number, y: number): number {
  const i = 4 * (y * pixels.width + x);
  return 0.2126 * pixels.data[i] + 0.7152 * pixels.data[i + 1] + 0.0722 * pixels.data[i + 2];
}

/**
 * The first position for a file: the cell with the most luminance variance on the source
 * preview, weighted down towards the edges so a busy border does not beat the middle.
 * The centre when the preview cannot be read or has no detail at all.
 */
export function pickPatchRegion(
  pixels: PatchPixels | null,
  image: Size,
  preferredSize: number = PATCH_SIZE,
): PatchRegion {
  const centre = centreRegion(image, preferredSize);
  if (!pixels || pixels.width < 2 || pixels.height < 2 || !image.width || !image.height) {
    return centre;
  }
  const side = sideFor(image, preferredSize);
  const cellW = Math.max(1, Math.round((side * pixels.width) / image.width));
  const cellH = Math.max(1, Math.round((side * pixels.height) / image.height));
  const maxX = Math.max(0, pixels.width - cellW);
  const maxY = Math.max(0, pixels.height - cellH);
  const strideX = Math.max(1, Math.floor(cellW / 2));
  const strideY = Math.max(1, Math.floor(cellH / 2));
  const sample = Math.max(1, Math.floor(Math.min(cellW, cellH) / 16));
  const xs = new Set<number>([maxX]);
  const ys = new Set<number>([maxY]);
  for (let x = 0; x < maxX; x += strideX) xs.add(x);
  for (let y = 0; y < maxY; y += strideY) ys.add(y);

  let best = { score: 0, x: -1, y: -1 };
  for (const y of ys) {
    for (const x of xs) {
      let sum = 0;
      let sumSquares = 0;
      let count = 0;
      for (let yy = y; yy < y + cellH; yy += sample) {
        for (let xx = x; xx < x + cellW; xx += sample) {
          const l = luminance(pixels, xx, yy);
          sum += l;
          sumSquares += l * l;
          count++;
        }
      }
      const mean = sum / count;
      const variance = sumSquares / count - mean * mean;
      const dx = (x + cellW / 2) / pixels.width - 0.5;
      const dy = (y + cellH / 2) / pixels.height - 0.5;
      const distance = Math.min(1, Math.hypot(dx, dy) / Math.SQRT1_2);
      const score = variance * (1 - 0.5 * distance);
      if (score > best.score) best = { score, x, y };
    }
  }
  if (best.x < 0 || best.score < 1) return centre;
  return snapRegion(
    { x: (best.x * image.width) / pixels.width, y: (best.y * image.height) / pixels.height },
    image,
    preferredSize,
  );
}

export type PatchArrow = 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown';

/** An arrow key moves the patch by 32 px, with Shift by 128 px, and keeps it in the picture. */
export function movePatch(
  region: PatchRegion,
  key: PatchArrow,
  shift: boolean,
  image: Size,
  preferredSize: number = region.width || PATCH_SIZE,
): PatchRegion {
  const step = shift ? STEP_SHIFT : STEP;
  const dx = key === 'ArrowLeft' ? -step : key === 'ArrowRight' ? step : 0;
  const dy = key === 'ArrowUp' ? -step : key === 'ArrowDown' ? step : 0;
  return snapRegion({ x: region.x + dx, y: region.y + dy }, image, preferredSize);
}

/**
 * Nominal Kandinsky ImageSR 4B output-tile count for an interior crop of `preferredSize`
 * (`1024` output-px tiles, `0.25` overlap, `+32 px` padding on each side bounded by `image`).
 */
export function kandinskyTileCountFor(
  preferredSize: number,
  image: Size,
  outputScale: number,
): number {
  const factor = outputScale <= 1 ? 1 : outputScale <= 2 ? 2 : 4;
  const lqTile = Math.floor(1024 / factor);
  const stride = Math.max(1, Math.floor(lqTile * 0.75));
  const side = sideFor(image, preferredSize);
  const cropW = Math.min(Math.max(1, image.width), side + 2 * PATCH_PADDING);
  const cropH = Math.min(Math.max(1, image.height), side + 2 * PATCH_PADDING);
  const axisTiles = (extent: number): number => {
    const padded = Math.max(extent, lqTile);
    if (padded <= lqTile) return 1;
    let count = 0;
    let last = 0;
    for (let pos = 0; pos < padded - lqTile; pos += stride) {
      count++;
      last = pos;
    }
    if (count === 0 || last + lqTile < padded) count++;
    return count;
  };
  return axisTiles(cropW) * axisTiles(cropH);
}

/** The id a step is known by while the plan keeps it. */
export function patchStepKey(step: Pick<PatchStep, 'kind' | 'fix'>): string {
  return step.fix || step.kind;
}

/** One entry of the plan line, as the tab names it. */
export interface PatchPlanEntry {
  name: string;
  /** Shown in the `title` of a chip whose model is missing. */
  modelName?: string;
  /** The model needs a licence tick or an own file, which only the panel can give. */
  needsPanel?: boolean;
  /** The step's key (`patchStepKey` of the host's step): the fix, or the kind. */
  key?: string;
  /** The model the plan runs for the step, when it has one. */
  modelId?: string;
}

const VIDEO_ONLY_KINDS: ReadonlySet<PlanStage['kind']> = new Set([
  'deflicker',
  'interpolate',
  'audio_denoise',
  'edit',
  'deinterlace',
  'stabilise',
  'sdr_to_hdr',
  'temporal_denoise',
]);

export function isPatchPlanStage(stage: Pick<PlanStage, 'kind'>): boolean {
  return !VIDEO_ONLY_KINDS.has(stage.kind);
}

/**
 * The plan line as the tab names it: the steps a photo goes through, the upscale named by its size.
 * Missing models and models only a panel step can fix are marked for the chips and the button.
 */
export function patchPlanEntries(
  stages: readonly PlanStage[],
  settings: Pick<
    UiSettings,
    'task' | 'output_scale' | 'video_target_resolution' | 'video_interpolation'
  >,
): PatchPlanEntry[] {
  const kept = stages.filter(isPatchPlanStage);
  const names = planLine(kept, settings, { kind: 'image' }, { amounts: false });
  return kept.map((stage, index) => ({
    name: names[index].replace(/^Upscale (?=\d)/, ''),
    modelName: stage.model
      ? displayName(stage.model)
      : stage.videoModel
        ? stage.videoModel.name
        : stage.photoModel
          ? stage.photoModel.name.split(' — ')[0]
          : stage.kind === 'dereflect' && stage.editModel
            ? DEREFLECT_FAMILY.label
            : undefined,
    needsPanel: !stage.installed && stage.needsFile ? true : undefined,
    key: stage.kind === 'video' ? 'video_ai' : (stage.fix ?? stage.kind),
    modelId:
      stage.model?.model_id ??
      stage.videoModel?.model_id ??
      stage.photoModel?.model_id ??
      stage.editModel?.model_id ??
      undefined,
  }));
}

/** What the running slot text reads while a step runs, with window count above 1. */
export function runningText(
  step: Pick<PatchStep, 'done' | 'total'> | null | undefined,
  name: string,
  elapsedSeconds: number,
  tr: Translator = translate,
): string {
  const seconds = formatNumber(elapsedSeconds, { useGrouping: false });
  if (step?.total && step.total > 1) {
    return tr('viewer.patch.runningStepCount', {
      name,
      done: formatNumber(step.done ?? 0, { useGrouping: false }),
      total: formatNumber(step.total, { useGrouping: false }),
      seconds,
    });
  }
  return tr('viewer.patch.runningStep', { name, seconds });
}

/**
 * The host's steps lined up with the plan: a step counts for the plan's step at its place only
 * when its key and model are the plan's. While the plan settles after a fix was removed or a
 * model was changed, the answer still describes the old plan; its picture then does not sit
 * under another name, and the step waits.
 */
export function matchedSteps(
  state: PatchState | null | undefined,
  plan: PatchPlanEntry[],
): PatchStep[] {
  return plan.map((entry, index) => {
    const step = state?.steps[index];
    const sameKey = !entry.key || !step || patchStepKey(step) === entry.key;
    const sameModel =
      !entry.modelId ||
      !step?.model_id ||
      step.model_id === entry.modelId ||
      (step.state === 'missing' && step.model_id === 'taef1');
    if (step && sameKey && sameModel) return step;
    return {
      kind: entry.key ?? '',
      fix: '',
      model_id: entry.modelId ?? '',
      state: 'waiting',
      url: '',
      width: 0,
      height: 0,
      seconds: 0,
      note: '',
    };
  });
}

/**
 * Whether a step has a picture to show: it is done, or it keeps the last picture of earlier
 * settings (mixed again with a new strength, or waiting for its new one) until that lands.
 */
function hasPicture(step: PatchStep): boolean {
  return (
    step.state === 'done' ||
    (Boolean(step.url) && (step.state === 'running' || step.state === 'waiting'))
  );
}

/**
 * The step whose picture the patch shows: the newest one with a picture, until the user picked
 * a chip; the pick holds for as long as the plan keeps it and has a picture. -1 is Original.
 */
export function shownStep(steps: PatchStep[], picked: string | null): number {
  if (picked !== null) {
    const index = steps.findIndex((step) => patchStepKey(step) === picked);
    if (index >= 0 && hasPicture(steps[index])) return index;
  }
  for (let index = steps.length - 1; index >= 0; index--) {
    if (hasPicture(steps[index])) return index;
  }
  return -1;
}

/** Whether a slot has settled with a picture of every step for this photo and square. */
export function sideComplete(
  state: PatchState | null | undefined,
  mediaId: string,
  region: PatchRegion | null | undefined,
  pending: boolean,
): boolean {
  if (pending || !state || state.state !== 'ready') return false;
  if (state.media_id !== mediaId || !state.region || !region) return false;
  if (
    state.region.x !== region.x ||
    state.region.y !== region.y ||
    state.region.width !== region.width ||
    state.region.height !== region.height
  ) {
    return false;
  }
  return state.steps.every((step) => step.state === 'done' || step.state === 'skipped');
}

/**
 * The segment's `title` when a settled side is not complete, or empty while it is complete,
 * still running, idle or busy.
 */
export function sideMark(
  state: PatchState | null | undefined,
  pending: boolean,
  modelName: (modelId: string) => string = (id) => id,
  tr: Translator = translate,
): string {
  if (!state || state.state === 'idle' || state.state === 'running' || state.state === 'busy') {
    return '';
  }
  if (state.state === 'failed') return tr('viewer.patch.sideFailed');
  const missing = state.steps.find((step) => step.state === 'missing');
  if (missing) {
    const name =
      missing.model_id === 'taef1'
        ? tr('enhance.panel.fastPreviewDecoder.label')
        : missing.model_id
          ? modelName(missing.model_id)
          : '';
    return tr('viewer.patch.sideNotDownloaded', {
      name: name || missing.fix || missing.kind || tr('viewer.patch.sideModelFallback'),
    });
  }
  if (state.state === 'stale') return tr('viewer.patch.sideStale');
  if (pending) return tr('viewer.patch.sideEarlierSettings');
  return '';
}

/** What a patch request depends on; the same key means the same picture. */
export function patchRequestKey(request: {
  mediaId: string;
  slot: 'a' | 'b';
  region: PatchRegion;
  frameIndex?: number;
  input: Partial<StartBatchInput>;
  replace?: { slot: 'a' | 'b'; fix: string; model_id: string } | null;
  alternative?: string | null;
  alternativeOffers?: string[] | null;
  stageLimit?: number | null;
  /** The photo's `repair_rev`: new paint is a new mask, so the same plan asks again. */
  repairRev?: number;
  /** The photo's `remove_rev`: new Remove objects paint is a new mask, so the plan asks again. */
  removeRev?: number;
}): string {
  const { input } = request;
  return JSON.stringify([
    request.mediaId,
    request.slot,
    request.frameIndex ?? -1,
    request.region.x,
    request.region.y,
    request.region.width,
    request.region.height,
    input.task,
    input.model_id,
    input.video_model_id ?? null,
    input.video_target_resolution ?? null,
    input.fix_stages,
    input.step_stages,
    input.output_scale,
    input.target_size ?? null,
    // Kandinsky ImageSR's creativity: another level is another picture.
    input.primary_params,
    input.ui?.quality,
    input.ui?.content,
    input.device,
    input.precision,
    input.tile_size,
    input.halo,
    input.neural_engine,
    input.safe_memory,
    request.replace ?? null,
    request.alternative ?? null,
    request.alternativeOffers?.length ? request.alternativeOffers : null,
    request.stageLimit ?? null,
    request.repairRev ?? 0,
    request.removeRev ?? 0,
  ]);
}

/** The host's answer for a slot, or a failed state when the host refused the request. */
export function patchAnswer(
  answer: PatchState | undefined,
  error: string,
  mediaId: string | undefined,
  region: PatchRegion | null,
): PatchState | null {
  if (error && mediaId) {
    return {
      state: 'failed',
      media_id: mediaId,
      region,
      estimate_seconds: 0,
      error,
      steps: [],
    };
  }
  return answer ?? null;
}

/** The slot shows the stage a slider moves for this photo and position, finished. */
export function patchStepDone(
  state: PatchState | undefined,
  mediaId: string,
  region: PatchRegion,
  stageLimit: number,
): boolean {
  if (!state || state.media_id !== mediaId || !state.region) return false;
  if (
    state.region.x !== region.x ||
    state.region.y !== region.y ||
    state.region.width !== region.width ||
    state.region.height !== region.height
  ) {
    return false;
  }
  return state.steps[stageLimit - 1]?.state === 'done';
}
