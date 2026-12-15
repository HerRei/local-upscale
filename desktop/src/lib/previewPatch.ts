import { DEREFLECT_FAMILY } from './dereflect';
import { displayName, type PlanStage } from './plan';
import { planLine } from './planLine';
import { panBounds, zoomLimits, type Point, type Size } from './viewport';
import type { PatchRegion, PatchState, PatchStep, StartBatchInput, UiSettings } from './types';

/** The patch is this many source pixels on a side, or the picture's shorter side when smaller. */
export const PATCH_SIZE = 384;
const SNAP = 16;
const STEP = 32;
const STEP_SHIFT = 128;

export interface PatchPixels {
  width: number;
  height: number;
  /** RGBA, as `ImageData.data`. */
  data: ArrayLike<number>;
}

function sideFor(image: Size): number {
  return Math.max(1, Math.min(PATCH_SIZE, image.width, image.height));
}

function snapAxis(value: number, side: number, extent: number): number {
  const room = Math.max(0, extent - side);
  const snapped = Math.round(value / SNAP) * SNAP;
  return Math.max(0, Math.min(snapped, Math.floor(room / SNAP) * SNAP));
}

/** Screen pixels kept free around the square when the preview opens: the bar and some air. */
const OPENING_MARGIN = 120;

/**
 * The viewer's zoom for opening the preview: one source pixel per screen pixel, or lower when the
 * canvas's unobstructed height or width is smaller than the square, so the whole square is in view.
 * The viewer's zoom is relative to Fit (1 is Fit), so it comes from the fitted size: a 6000 px
 * photo fitted to 768 px is 7.8 at 1:1. It never goes above the viewer's own limits.
 */
export function openingZoom(
  image: Size,
  fitted: Size,
  canvas: Size,
  square: number,
  topInset = 0,
): number {
  const limits = zoomLimits(image, fitted);
  const verticalMargin = Math.max(OPENING_MARGIN, topInset + 32);
  const room = Math.max(1, Math.min(canvas.width - OPENING_MARGIN, canvas.height - verticalMargin));
  const roomZoom = (room * image.width) / (Math.max(1, square) * Math.max(1, fitted.width));
  return Math.max(limits.min, Math.min(limits.max, limits.actual, roomZoom));
}

export interface PatchPanBounds {
  x: number;
  minY: number;
  maxY: number;
}

/**
 * Pan limits while the preview bar sits at the top of the canvas: the sides and bottom stay
 * clamped to the canvas, while the top edge can pan down to `topInset` so a square near the
 * top of the photo is not hidden behind the bar.
 */
export function patchPanBounds(
  canvas: Size,
  fitted: Size,
  zoom: number,
  topInset = 0,
): PatchPanBounds {
  const base = panBounds(canvas, fitted, zoom);
  if (!(topInset > 0)) {
    return { x: base.x, minY: -base.y, maxY: base.y };
  }
  const scaledHeight = Math.max(1, fitted.height) * zoom;
  const halfExcessY = (scaledHeight - Math.max(1, canvas.height)) / 2;
  return {
    x: base.x,
    minY: -base.y,
    maxY: Math.max(topInset / 2, halfExcessY + topInset),
  };
}

export function clampPatchPan(point: Point, bounds: PatchPanBounds): Point {
  return {
    x: Math.max(-bounds.x, Math.min(bounds.x, point.x)),
    y: Math.max(bounds.minY, Math.min(bounds.maxY, point.y)),
  };
}

/** Pan that centres `region` in the area below `topInset`, held to `patchPanBounds`. */
export function patchCentrePan(
  region: PatchRegion,
  image: Size,
  fitted: Size,
  zoom: number,
  canvas: Size,
  topInset = 0,
): Point {
  const offsetX = ((region.x + region.width / 2) / Math.max(1, image.width) - 0.5) * fitted.width;
  const offsetY =
    ((region.y + region.height / 2) / Math.max(1, image.height) - 0.5) * fitted.height;
  return clampPatchPan(
    { x: -offsetX * zoom, y: -offsetY * zoom + topInset / 2 },
    patchPanBounds(canvas, fitted, zoom, topInset),
  );
}

/**
 * The zoom at which one pixel of an upscaled result is one screen pixel: the 1:1 zoom of the
 * source times the step's scale, held to the viewer's ceiling. Null for a step that is not
 * larger than the source, which 1:1 already shows.
 */
export function resultZoom(image: Size, fitted: Size, scale: number): number | null {
  if (!(scale > 1)) return null;
  const limits = zoomLimits(image, fitted);
  return Math.min(limits.max, limits.actual * scale);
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

/** The canvas lies wholly inside the square: no edge of its frame is in view. */
export function viewInsideFrame(frame: ScreenRect, canvas: Size): boolean {
  return (
    frame.left < 0 && frame.top < 0 && frame.right > canvas.width && frame.bottom > canvas.height
  );
}

/** Positions snap to 16 px and stay inside the picture. */
export function snapRegion(
  region: Pick<PatchRegion, 'x' | 'y'> & Partial<PatchRegion>,
  image: Size,
): PatchRegion {
  const side = sideFor(image);
  return {
    x: snapAxis(region.x, side, image.width),
    y: snapAxis(region.y, side, image.height),
    width: side,
    height: side,
  };
}

/** The square centred on a point of the picture (source pixels), snapped and kept inside. */
export function placeRegion(point: { x: number; y: number }, image: Size): PatchRegion {
  const side = sideFor(image);
  return snapRegion({ x: point.x - side / 2, y: point.y - side / 2 }, image);
}

export function centreRegion(image: Size): PatchRegion {
  const side = sideFor(image);
  return snapRegion({ x: (image.width - side) / 2, y: (image.height - side) / 2 }, image);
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
export function pickPatchRegion(pixels: PatchPixels | null, image: Size): PatchRegion {
  const centre = centreRegion(image);
  if (!pixels || pixels.width < 2 || pixels.height < 2 || !image.width || !image.height) {
    return centre;
  }
  const side = sideFor(image);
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
  );
}

export type PatchArrow = 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown';

/** An arrow key moves the patch by 32 px, with Shift by 128 px, and keeps it in the picture. */
export function movePatch(
  region: PatchRegion,
  key: PatchArrow,
  shift: boolean,
  image: Size,
): PatchRegion {
  const step = shift ? STEP_SHIFT : STEP;
  const dx = key === 'ArrowLeft' ? -step : key === 'ArrowRight' ? step : 0;
  const dy = key === 'ArrowUp' ? -step : key === 'ArrowDown' ? step : 0;
  return snapRegion({ x: region.x + dx, y: region.y + dy }, image);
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
  const kept = stages.filter((stage) => !VIDEO_ONLY_KINDS.has(stage.kind));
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

export interface PatchChip {
  /** `original`, or the step's key. */
  id: string;
  /** Index into the state's steps; -1 for Original. */
  index: number;
  label: string;
  state: 'original' | PatchStep['state'];
  disabled: boolean;
  title: string;
}

function seconds(value: number): string {
  return value < 10 ? value.toFixed(1) : String(Math.round(value));
}

/** What the running slot text reads while a step runs, with window count above 1. */
export function runningText(
  step: Pick<PatchStep, 'done' | 'total'> | null | undefined,
  name: string,
  elapsedSeconds: number,
): string {
  const count = step?.total && step.total > 1 ? ` ${step.done ?? 0}/${step.total}` : '';
  return `${name}${count} · ${elapsedSeconds} s`;
}

/**
 * `Original` and one chip per plan step. The state fills in what the host reports; a step the
 * host has not reported yet is waiting.
 */
export function patchChips(
  state: PatchState | null | undefined,
  plan: PatchPlanEntry[],
): PatchChip[] {
  const chips: PatchChip[] = [
    { id: 'original', index: -1, label: 'Original', state: 'original', disabled: false, title: '' },
  ];
  const steps = matchedSteps(state, plan);
  plan.forEach((entry, index) => {
    const step = steps[index];
    const id = patchStepKey(step) || `step-${index}`;
    const stepState = step.state;
    let label = entry.name;
    let title = '';
    if (stepState === 'missing') {
      label = `↓ ${entry.name}`;
      title = `${entry.modelName ?? entry.name} is not downloaded.`;
    } else if (stepState === 'skipped') {
      title = step.note;
    } else if (stepState === 'done') {
      if (step.note) title = step.note;
      else if (step.seconds) title = `After ${entry.name} · ${seconds(step.seconds)} s`;
    }
    chips.push({
      id,
      index,
      label,
      state: stepState,
      disabled: stepState === 'skipped',
      title,
    });
  });
  return chips;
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
    const sameModel = !entry.modelId || !step?.model_id || step.model_id === entry.modelId;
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
): string {
  if (!state || state.state === 'idle' || state.state === 'running' || state.state === 'busy') {
    return '';
  }
  if (state.state === 'failed') return 'The preview failed.';
  const missing = state.steps.find((step) => step.state === 'missing');
  if (missing) {
    const name = missing.model_id ? modelName(missing.model_id) : '';
    return `${name || missing.fix || missing.kind || 'A model'} is not downloaded.`;
  }
  if (state.state === 'stale') return 'Waits for Update preview.';
  if (pending) return 'Made with earlier settings.';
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
  if (state.region.x !== region.x || state.region.y !== region.y) return false;
  return state.steps[stageLimit - 1]?.state === 'done';
}
