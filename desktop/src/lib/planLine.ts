import { lowLightName, lowLightStrength, strengthLabel, strengthOf } from './fixRows';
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
): string | null {
  if (!settings.video_slow_motion) return null;
  if (settings.video_interpolation === 'x2') return 'Slow motion 2×';
  if (settings.video_interpolation === 'x4') return 'Slow motion 4×';
  return null;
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
  fps?: number,
): string {
  if (stage.role === 'fix' || (stage.role === 'primary' && stage.fix)) {
    if (stage.fix) {
      const name =
        stage.fix === 'jpeg'
          ? isVideo
            ? 'Compression'
            : 'JPEG'
          : (PLAN_FIX_NAMES[stage.fix] ?? stage.label);
      const strength = amounts
        ? strengthOf(settings.fix_stages?.find((entry) => entry.fix === stage.fix))
        : 1;
      return strength < 1 ? `${name} (${strengthLabel(strength).toLowerCase()})` : name;
    }
    return stage.label;
  }
  if (stage.role === 'primary' && (stage.kind === 'upscale' || stage.kind === 'video')) {
    if (stage.kind === 'video' && settings.video_target_resolution) {
      return `Upscale to ${settings.video_target_resolution} px`;
    }
    // A target size names itself: its row says the size, and the scale one photo gets.
    const targeted = settings.task === 'upscale' && Boolean(settings.target_size);
    if (stage.photoModel) {
      // Kandinsky ImageSR: its own word at the same size, and a level other than the default.
      const note = amounts ? creativityNote(settings.primary_params) : '';
      const name = targeted
        ? stage.label
        : settings.output_scale === 1
          ? 'Enhance'
          : `Upscale ${settings.output_scale}×`;
      return note ? `${name} (${note})` : name;
    }
    return targeted ? stage.label : `Upscale ${settings.output_scale}×`;
  }
  if (stage.role === 'primary' && stage.kind === 'restore') {
    return 'Fix';
  }
  if (stage.kind === 'edit') return 'Edit';
  if (stage.kind === 'deflicker') return 'De-flicker';
  if (stage.kind === 'interpolate') {
    const slow = slowMotionName(settings);
    if (slow) return slow;
    const target = settings.video_interpolation;
    if (target && target !== 'off' && INTERPOLATION_BY_TARGET[target]) {
      return INTERPOLATION_BY_TARGET[target];
    }
    return INTERPOLATION_BY_LABEL[stage.label] ?? stage.label;
  }
  if (stage.kind === 'audio_denoise') return 'Audio noise';
  if (stage.kind === 'remove_background') return 'Background';
  if (stage.kind === 'deinterlace') return deinterlaceName(scanChoice(settings), fps);
  if (stage.kind === 'stabilise') return 'Stabilise';
  if (stage.kind === 'analog_cleanup') return 'VHS clean-up';
  if (stage.kind === 'repair') return 'Dust & scratches';
  if (stage.kind === 'dereflect') return 'Reflections';
  if (stage.kind === 'lowlight') {
    return amounts
      ? lowLightName(lowLightStrength(settings.step_stages?.find((s) => s.step === 'lowlight')))
      : 'Low light';
  }
  return stage.label;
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
): string[] {
  const isVideo = media?.kind === 'video' || settings.task === 'video';
  const amounts = options.amounts ?? true;
  return stages
    .filter((stage) => !stage.skipped_before_start)
    .map((stage) => stageStepName(stage, settings, isVideo, amounts, media?.fps));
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
): string {
  const names = activeStepStages(settings, usingTemporalVideo, steps)
    .filter(({ step }) => step.requires_mask && !maskedSteps.includes(step.id))
    .map(({ step }) => step.label);
  if (names.length === 0) return '';
  if (names.length === 1) {
    return `${names[0]} needs a painted area and is skipped without one.`;
  }
  return `${names.join(' and ')} need a painted area and are skipped without one.`;
}

/**
 * Plain notice when the selected photo has several frames or pages (animated GIF/WebP,
 * multi-page TIFF): LocalSR processes only the first one.
 */
export function multiFramePhotoNote(
  media: Pick<MediaItem, 'kind' | 'name' | 'frame_count' | 'probe_status'> | undefined,
): string {
  if (
    !media ||
    media.kind !== 'image' ||
    media.probe_status !== 'ready' ||
    !(media.frame_count > 1)
  ) {
    return '';
  }
  return `${media.name} has ${media.frame_count} frames or pages; only the first one is used.`;
}
