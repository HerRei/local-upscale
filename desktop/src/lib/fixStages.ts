import { available } from './comingSoon';
import { rankFixesForHardware } from './hardwarePreset';
import { translate, type Translator } from './i18n';

const FIX_SHORT_NAME_KEYS = {
  jpeg: 'plan.sheet.fixName.jpeg',
  noise: 'plan.sheet.fixName.noise',
  blur: 'plan.sheet.fixName.blur',
  colour: 'plan.sheet.fixName.colour',
} as const;

export function fixShortName(fix: Exclude<FixKind, 'faces'>, tr: Translator = translate): string {
  return tr(FIX_SHORT_NAME_KEYS[fix]);
}
import {
  displayName,
  fitFor,
  fixesOf,
  presetMayPick,
  rankForQuality,
  rightsAllowPreset,
} from './plan';
import { DEFAULT_FIX_ORDER, FIX_ROW_LABELS, fixDefaultStageKind } from './steps';
import type {
  AppSnapshot,
  CatalogModel,
  ContentKind,
  DeviceInfo,
  FixKind,
  FixStageSelection,
  Quality,
} from './types';
/**
 * Architectures whose output the engine checks before it clips it, and rejects when it is
 * unstable (`validate_raw` in `src/localsr/core/inference.py`; fixStages.test.ts reads the
 * engine's list). A fix before the upscale that is rejected is skipped, with a note.
 */
export const UNSTABLE_FIX_ARCHITECTURES = new Set(['NAFNet', 'SPAN']);

/** A fix model that can produce unstable results, by the architecture the engine checks. */
export function mayBeUnstable(model: Pick<CatalogModel, 'architecture' | 'native_scale'>): boolean {
  return model.native_scale === 1 && UNSTABLE_FIX_ARCHITECTURES.has(model.architecture);
}

export { DEFAULT_FIX_ORDER, FIX_ROW_LABELS };

/**
 * Where the user's own fix model is remembered. One choice per problem and quality,
 * shared by Upscale and Restore and by Photo and Illustration; it cannot collide with
 * `presetSlot`, whose first part is a task.
 */
export function fixSlot(fix: Exclude<FixKind, 'faces'>, quality: 'quick' | 'best'): string {
  return `fix/${fix}/${quality}`;
}

/** The quality whose fix a job uses. A hand-picked upscaler uses Best's. */
export function fixQuality(quality: Quality | ''): 'quick' | 'best' {
  return quality === 'quick' ? 'quick' : 'best';
}

/** A 1× model that fixes this problem; the host accepts nothing else as a fix. */
export function fitsFix(model: CatalogModel, fix: Exclude<FixKind, 'faces'>): boolean {
  return (
    model.native_scale === 1 &&
    !model.purposes.includes('face') &&
    !model.purposes.includes('background') &&
    fixesOf(model).includes(fix)
  );
}

/**
 * Turn a fix off, or on at its place in the default order: before the first fix that
 * comes after it there, so an order the user changed stays as it is. A new fix has no
 * model yet; resolving the recipe gives it one.
 */
export function toggleFixStage(
  stages: FixStageSelection[],
  fix: Exclude<FixKind, 'faces'>,
): FixStageSelection[] {
  if (stages.some((stage) => stage.fix === fix)) return stages.filter((stage) => stage.fix !== fix);
  const rank = DEFAULT_FIX_ORDER.indexOf(fix);
  const at = stages.findIndex((stage) => DEFAULT_FIX_ORDER.indexOf(stage.fix) > rank);
  const next = [...stages];
  next.splice(at < 0 ? next.length : at, 0, { fix, model_id: '' });
  return next;
}

/** Swap a fix with its neighbour; the same list comes back when it cannot move. */
export function moveFixStage(
  stages: FixStageSelection[],
  fix: Exclude<FixKind, 'faces'>,
  offset: -1 | 1,
): FixStageSelection[] {
  const index = stages.findIndex((stage) => stage.fix === fix);
  const other = index + offset;
  if (index < 0 || other < 0 || other >= stages.length) return stages;
  const next = [...stages];
  [next[index], next[other]] = [next[other], next[index]];
  return next;
}

/** How a fix stage is named in the plan, the recipe and the job (the host agrees). */
export function fixStageKind(
  model: CatalogModel | undefined,
  fix: Exclude<FixKind, 'faces'>,
): 'deblock' | 'restore' {
  return model?.stage === 'deblock' ? 'deblock' : fixDefaultStageKind(fix);
}

/**
 * The remembered fix model, checked on every read: a pin left behind by a catalog
 * change, edited by hand, or too heavy for `device` is skipped for this job while
 * staying saved in `pins`.
 */
export function rememberedFixModel(
  snapshot: AppSnapshot,
  fix: Exclude<FixKind, 'faces'>,
  quality: 'quick' | 'best',
  pins: Record<string, string> = {},
  device?: DeviceInfo,
): CatalogModel | undefined {
  const id = pins[fixSlot(fix, quality)];
  const model = id
    ? available(snapshot.catalog.models).find((entry) => entry.model_id === id)
    : undefined;
  return model &&
    fitsFix(model, fix) &&
    rightsAllowPreset(model) &&
    fitFor(model, device) !== 'too_heavy'
    ? model
    : undefined;
}

/** True when a catalog model is dedicated solely to astrophotography (`content: ['astro']`). */
export function isAstroOnlyModel(model: Pick<CatalogModel, 'content'>): boolean {
  return Boolean(model.content?.length && model.content.every((kind) => kind === 'astro'));
}

/** The 1× checkpoint a Fix chip resolves to: the user's own choice, else by quality and hardware. */
export function chooseFixModel(
  snapshot: AppSnapshot,
  fix: Exclude<FixKind, 'faces'>,
  quality: 'quick' | 'best',
  pins: Record<string, string> = {},
  device?: DeviceInfo,
  content?: ContentKind,
): CatalogModel | undefined {
  const remembered = rememberedFixModel(snapshot, fix, quality, pins, device);
  if (remembered) return remembered;
  const usable = available(snapshot.catalog.models);
  const fitsDevice = (model: CatalogModel) => !device || fitFor(model, device) !== 'too_heavy';
  const npuArchs = snapshot.capabilities?.npu_architectures ?? undefined;
  if (content === 'astro' && (fix === 'blur' || fix === 'noise')) {
    const astroCandidates = usable.filter(
      (model) =>
        fitsFix(model, fix) &&
        model.content?.includes('astro') &&
        rightsAllowPreset(model) &&
        fitsDevice(model),
    );
    const pool =
      astroCandidates.length > 0
        ? astroCandidates
        : usable.filter(
            (model) => fitsFix(model, fix) && model.content?.includes('astro') && fitsDevice(model),
          );
    if (pool.length > 0) {
      return (
        device
          ? rankFixesForHardware(pool, quality, device, npuArchs)
          : rankForQuality(pool, quality)
      )[0];
    }
  }
  const candidates = usable.filter(
    (model) =>
      fitsFix(model, fix) && presetMayPick(model) && !isAstroOnlyModel(model) && fitsDevice(model),
  );
  if (candidates.length === 0) return undefined;
  return (
    device
      ? rankFixesForHardware(candidates, quality, device, npuArchs)
      : rankForQuality(candidates, quality)
  )[0];
}

/** SPEC §11: Notice when a remembered fix pin won't fit this machine and is skipped for this job. */
export function skippedFixPinNotice(
  snapshot: AppSnapshot,
  fix: Exclude<FixKind, 'faces'>,
  quality: 'quick' | 'best',
  pins: Record<string, string> = {},
  device?: DeviceInfo,
  content?: ContentKind,
  tr: Translator = translate,
): string | undefined {
  if (!device) return undefined;
  const remembered = rememberedFixModel(snapshot, fix, quality, pins);
  if (!remembered || fitFor(remembered, device) !== 'too_heavy') return undefined;
  const replacement = chooseFixModel(snapshot, fix, quality, pins, device, content);
  if (!replacement || replacement.model_id === remembered.model_id) return undefined;
  return tr('enhance.fix.skippedPinNotice', {
    remembered: displayName(remembered),
    replacement: displayName(replacement),
  });
}
