/**
 * What the window decides around Generative Expand (Labs, issue #270) besides the geometry in
 * `expand.ts`: which add-on and models can expand, the plan stage that carries the add-on's
 * download, the words of the status bar and the view round the photo. Pure functions.
 */
import { available } from './comingSoon';
import { newSize, SIDE_SHARE_LIMIT, type Sides, type Size } from './expand';
import type { PlanStage } from './plan';
import type { EditModel } from './types';

export const EXPAND_FEATURE = 'edit_expand';
/** The only edit family the Expand add-on is trained for (the engine refuses the others). */
export const EXPAND_FAMILY = 'flux2-klein-4b';

/** The Expand add-on of the catalogue, while the engine can use it. */
export function expandAddonOf(
  addons: readonly EditModel[] | undefined,
  features: readonly string[] | undefined,
): EditModel | undefined {
  if (!features?.includes(EXPAND_FEATURE)) return undefined;
  return available(addons ?? []).find(
    (addon) => addon.kind === 'task_addon' && addon.task === 'expand',
  );
}

/** LocalSR Photo S: the engine enlarges Expand's new area with it when it is installed. */
export const EXPAND_PHOTO_MODEL_ID = 'localsr_quick_x4_v1';

/** The catalogue lists Photo S but it is not installed: the new area is enlarged bicubic. */
export function expandPhotoModelMissing(
  models: readonly { model_id: string; installed: boolean }[],
): boolean {
  return (
    models.length > 0 &&
    !models.some((model) => model.model_id === EXPAND_PHOTO_MODEL_ID && model.installed)
  );
}

export function modelCanExpand(model: Pick<EditModel, 'family'> | undefined): boolean {
  return model?.family === EXPAND_FAMILY;
}

/**
 * The memory check of a candidate that will expand: the host then adds LocalSR Photo S's path
 * when it is installed, and the engine counts what the photo model needs.
 */
export function expandPreviewFlag(
  expanding: boolean,
  model: Pick<EditModel, 'family'>,
): { expand?: true } {
  return expanding && modelCanExpand(model) ? { expand: true } : {};
}

/** The chosen model cannot expand: the foot says which one can. */
export function expandCannotLine(model: Pick<EditModel, 'family'> | undefined): boolean {
  return Boolean(model) && !modelCanExpand(model);
}

/**
 * The plan of an expand: Quick's file is not used (Expand has its own speed), the add-on's file
 * is. The stage is read by the download code only; the Model list leaves it out, like Quick's.
 */
export function withExpandStage(stages: PlanStage[], addon: EditModel | undefined): PlanStage[] {
  if (!addon || !stages.some((stage) => stage.kind === 'edit')) return stages;
  const rest = stages.filter((stage) => stage.kind !== 'edit_addon');
  return [
    ...rest,
    {
      kind: 'expand_addon',
      role: 'step',
      label: 'Expand',
      editModel: addon,
      installed: addon.installed,
      canDownload: !addon.installed && addon.automated_download_allowed,
      needsFile: !addon.installed && !addon.automated_download_allowed,
      sizeBytes: addon.installed ? 0 : addon.total_size_bytes,
    },
  ];
}

export function expandSizeLine(
  photo: Size,
  sides: Sides,
): { width: number; height: number; newWidth: number; newHeight: number } {
  const size = newSize(photo, sides);
  return { width: photo.width, height: photo.height, newWidth: size.width, newHeight: size.height };
}

/** What `Try another` compares: the expansion, the prompt and the model (not the seed). */
export function expandRunKey(run: {
  sides: Sides;
  prompt: string;
  modelId: string;
  seed: number;
}): string {
  const { left, top, right, bottom } = run.sides;
  return JSON.stringify([left, top, right, bottom, run.prompt.trim(), run.modelId]);
}

export function tryAnotherOffered(
  last: { key: string; finished: boolean } | undefined,
  now: string,
): boolean {
  return Boolean(last?.finished && last.key === now);
}

/** A side beyond this share of the photo shows half of the photo round it instead of a quarter. */
const WIDE_SIDE_SHARE = 0.2;

/** The part of the photo's size the viewer keeps visible round it while the bar is open. */
export function viewMargin(photo: Size, sides: Sides): number {
  const wide =
    sides.left > photo.width * WIDE_SIDE_SHARE ||
    sides.right > photo.width * WIDE_SIDE_SHARE ||
    sides.top > photo.height * WIDE_SIDE_SHARE ||
    sides.bottom > photo.height * WIDE_SIDE_SHARE;
  return wide ? SIDE_SHARE_LIMIT : 0.25;
}

/** How much larger than the photo the viewer's fit must be so the whole new size is in view. */
export function plannedRoom(photo: Size, sides: Sides): number {
  const size = newSize(photo, sides);
  return Math.max(1, size.width / photo.width, size.height / photo.height);
}
