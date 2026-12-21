import { lowLightName, lowLightStrength, strengthLabel, strengthOf } from './fixRows';
import { formatList, formatNumber, translate, type Translator } from './i18n';
import { stepLabel } from './modelCopy';
import { creativityNote } from './photoBundles';
import { activeStepStages, type PlanStage } from './plan';
import { STEPS, type StepDefinition } from './steps';
import { deinterlaceName, scanChoice } from './stepRows';
import type { FixKind, InterpolationTarget, MediaItem, UiSettings } from './types';

export const PLAN_FIX_NAMES: Record<Exclude<FixKind, 'faces'>, string> = {
  blur: 'Blur',
  jpeg: 'JPEG',
  noise: 'Noise',
  colour: 'Colour',
};

export const INTERPOLATION_BY_TARGET: Record<Exclude<InterpolationTarget, 'off'>, string> = {
  x2: '2× frames',
  x4: '4× frames',
  fps60: '60 fps',
  fps120: '120 fps',
};

const INTERPOLATION_BY_LABEL: Record<string, string> = {
  'Interpolate 2×': '2× frames',
  'Interpolate 4×': '4× frames',
  'Interpolate to 60 fps': '60 fps',
  'Interpolate to 120 fps': '120 fps',
};

/** `Slow motion 2×` for added frames played at the clip's own rate; null for every other setting. */
export function slowMotionName(
  settings: Pick<UiSettings, 'video_interpolation' | 'video_slow_motion'>,
  tr: Translator = translate,
): string | null {
  if (!settings.video_slow_motion) return null;
  if (settings.video_interpolation === 'x2') {
    return tr('recipes.plan.slowMotionScale', {
      scale: formatNumber(2, { useGrouping: false }),
    });
  }
  if (settings.video_interpolation === 'x4') {
    return tr('recipes.plan.slowMotionScale', {
      scale: formatNumber(4, { useGrouping: false }),
    });
  }
  return null;
}

function planFixName(fix: Exclude<FixKind, 'faces'>, isVideo: boolean, tr: Translator): string {
  switch (fix) {
    case 'blur':
      return tr('benchmark.role.blur');
    case 'colour':
      return tr('benchmark.role.colour');
    case 'noise':
      return tr('benchmark.role.noise');
    case 'jpeg':
      return isVideo ? tr('modelCatalog.step.compression') : 'JPEG';
  }
}

function interpolationTargetName(
  target: Exclude<InterpolationTarget, 'off'>,
  tr: Translator,
): string {
  if (target === 'x2') {
    return tr('recipes.plan.framesScale', { scale: formatNumber(2, { useGrouping: false }) });
  }
  if (target === 'x4') {
    return tr('recipes.plan.framesScale', { scale: formatNumber(4, { useGrouping: false }) });
  }
  return INTERPOLATION_BY_TARGET[target];
}

type PlanLineSettings = Pick<
  UiSettings,
  | 'task'
  | 'output_scale'
  | 'video_target_resolution'
  | 'video_interpolation'
  | 'video_slow_motion'
  | 'step_stages'
  | 'primary_params'
> &
  Partial<Pick<UiSettings, 'fix_stages' | 'target_size'>>;

function stageStepName(
  stage: PlanStage,
  settings: PlanLineSettings,
  isVideo: boolean,
  amounts: boolean,
  fps: number | undefined,
  tr: Translator,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (stage.role === 'fix' || (stage.role === 'primary' && stage.fix)) {
    if (stage.fix) {
      const name = planFixName(stage.fix, isVideo, tr);
      const strength = amounts
        ? strengthOf(settings.fix_stages?.find((entry) => entry.fix === stage.fix))
        : 1;
      return strength < 1 ? `${name} (${strengthLabel(strength, tr).toLowerCase()})` : name;
    }
    return stage.label;
  }
  if (stage.role === 'primary' && (stage.kind === 'upscale' || stage.kind === 'video')) {
    if (stage.kind === 'video' && settings.video_target_resolution) {
      return tr('recipes.plan.upscaleToPx', { px: fmtInt(settings.video_target_resolution) });
    }
    // A target size names itself: its row says the size, and the scale one photo gets.
    const targeted = settings.task === 'upscale' && Boolean(settings.target_size);
    if (stage.photoModel) {
      // Kandinsky ImageSR: its own word at the same size, and a level other than the default.
      const note = amounts ? creativityNote(settings.primary_params, tr) : '';
      const name = targeted
        ? stage.label
        : settings.output_scale === 1
          ? tr('shell.toolbar.enhance')
          : tr('recipes.plan.upscaleScale', { scale: fmtInt(settings.output_scale) });
      return note ? `${name} (${note})` : name;
    }
    return targeted
      ? stage.label
      : tr('recipes.plan.upscaleScale', { scale: fmtInt(settings.output_scale) });
  }
  if (stage.role === 'primary' && stage.kind === 'restore') {
    return tr('recipes.plan.fix');
  }
  if (stage.kind === 'edit') return tr('statusBar.action.edit');
  if (stage.kind === 'deflicker') return tr('modelCatalog.step.deflicker');
  if (stage.kind === 'interpolate') {
    const slow = slowMotionName(settings, tr);
    if (slow) return slow;
    const target = settings.video_interpolation;
    if (target && target !== 'off' && INTERPOLATION_BY_TARGET[target]) {
      return interpolationTargetName(target, tr);
    }
    if (stage.label === 'Interpolate 2×') return interpolationTargetName('x2', tr);
    if (stage.label === 'Interpolate 4×') return interpolationTargetName('x4', tr);
    return INTERPOLATION_BY_LABEL[stage.label] ?? stage.label;
  }
  if (stage.kind === 'audio_denoise') return tr('modelCatalog.step.audioNoise');
  if (stage.kind === 'remove_background') return tr('modelCatalog.step.background');
  if (stage.kind === 'deinterlace') return deinterlaceName(scanChoice(settings), fps, tr);
  if (stage.kind === 'stabilise') return tr('modelCatalog.step.stabilise');
  if (stage.kind === 'analog_cleanup') return tr('modelCatalog.step.analogCleanup');
  if (stage.kind === 'repair') return tr('modelCatalog.step.repair');
  if (stage.kind === 'dereflect') return tr('modelCatalog.step.dereflect');
  if (stage.kind === 'lowlight') {
    return amounts
      ? lowLightName(lowLightStrength(settings.step_stages?.find((s) => s.step === 'lowlight')), tr)
      : tr('modelCatalog.step.lowlight');
  }
  return stepLabel(stage.kind, tr) || stage.label;
}

/**
 * Prepend a Deinterlace display stage when Scan is on "Automatic · interlaced" (a flagged
 * interlaced clip with no explicit deinterlace step), right after any audio cleanup.
 */
export function withAutoDeinterlace(
  stages: PlanStage[],
  settings: Pick<UiSettings, 'task' | 'step_stages'>,
  media: Pick<MediaItem, 'kind' | 'field_order'> | undefined,
  usingTemporalVideo: boolean,
): PlanStage[] {
  if (
    settings.task !== 'video' ||
    usingTemporalVideo ||
    stages.length === 0 ||
    scanChoice(settings) !== 'auto' ||
    (media?.field_order !== 'tff' && media?.field_order !== 'bff') ||
    stages.some((stage) => stage.kind === 'deinterlace')
  ) {
    return stages;
  }
  const deinterlace: PlanStage = {
    kind: 'deinterlace',
    role: 'step',
    label: 'Deinterlace',
    installed: true,
    canDownload: false,
    needsFile: false,
    sizeBytes: 0,
  };
  const insertAt = stages[0]?.kind === 'audio_denoise' ? 1 : 0;
  return [...stages.slice(0, insertAt), deinterlace, ...stages.slice(insertAt)];
}

/** Short step names for the foot's plan line, keeping the host's stage order. */
export function planLine(
  stages: readonly (PlanStage & { skipped_before_start?: boolean })[],
  settings: PlanLineSettings,
  media?: Pick<MediaItem, 'kind'> & Partial<Pick<MediaItem, 'fps'>>,
  options: { amounts?: boolean } = {},
  tr: Translator = translate,
): string[] {
  const isVideo = media?.kind === 'video' || settings.task === 'video';
  const amounts = options.amounts ?? true;
  return stages
    .filter((stage) => !stage.skipped_before_start)
    .map((stage) => stageStepName(stage, settings, isVideo, amounts, media?.fps, tr));
}

/**
 * Plain notice for ticked steps that require a painted area (Dust & scratches, Remove objects)
 * when the photo has none yet: they are skipped without blocking Start.
 */
export function unpaintedStepsNote(
  settings: Pick<UiSettings, 'task' | 'step_stages'>,
  usingTemporalVideo: boolean,
  maskedSteps: readonly string[],
  steps: readonly StepDefinition[] = STEPS,
  tr: Translator = translate,
): string {
  const names = activeStepStages(settings, usingTemporalVideo, steps)
    .filter(({ step }) => step.requires_mask && !maskedSteps.includes(step.id))
    .map(({ step }) => stepLabel(step.id, tr) || step.label);
  if (names.length === 0) return '';
  if (names.length === 1) {
    return tr('plan.unpaintedOne', { name: names[0] });
  }
  return tr('plan.unpaintedMany', { names: formatList(names) });
}

/**
 * Plain notice when the selected photo has several frames or pages (animated GIF/WebP,
 * multi-page TIFF): LocalSR processes only the first one.
 */
export function multiFramePhotoNote(
  media: Pick<MediaItem, 'kind' | 'name' | 'frame_count' | 'probe_status'> | undefined,
  tr: Translator = translate,
): string {
  if (
    !media ||
    media.kind !== 'image' ||
    media.probe_status !== 'ready' ||
    !(media.frame_count > 1)
  ) {
    return '';
  }
  return tr('plan.multiFramePhoto', { name: media.name, count: media.frame_count });
}
