import { withListedDevice } from './neuralEngine';
import {
  activeStepStages,
  effectiveVideoTask,
  isRestoreTask,
  outputBitDepthFor,
  outputFormatKeepingAlpha,
  slowMotionApplies,
} from './plan';
import { recipeMatches } from './recipes';
import type { StepDefinition } from './steps';
import { hidesVideoSteps, takesTuning } from './videoEngines';
import type {
  CapabilityInfo,
  CatalogManifest,
  FixStageSelection,
  Recipe,
  StartBatchInput,
  TaskKind,
  UiSettings,
  VideoRange,
} from './types';

export interface StartInputFlags {
  videoTask: 'upscale' | 'denoise';
  restoring: boolean;
  usingTemporalVideo: boolean;
  imageFixes: FixStageSelection[];
  noRestoreModel: boolean;
  audioDisabled: boolean;
}

/** Pure derivation of the start flags that App.svelte reacts on before queuing a batch. */
export function deriveStartFlags(settings: UiSettings, hasAudio = true): StartInputFlags {
  const videoTask = effectiveVideoTask(settings);
  const restoring = isRestoreTask(settings);
  const usingTemporalVideo =
    settings.task === 'video' &&
    !restoring &&
    settings.selected_video_model_id !== 'frame_by_frame';
  const imageFixes =
    !usingTemporalVideo && settings.task !== 'edit' && Boolean(settings.task)
      ? settings.fix_stages
      : [];
  const noRestoreModel =
    restoring && imageFixes.length === 0 && settings.selected_model_id !== '__custom__';
  const audioDisabled = settings.task === 'video' && !hasAudio;
  return {
    videoTask,
    restoring,
    usingTemporalVideo,
    imageFixes,
    noRestoreModel,
    audioDisabled,
  };
}

export interface BuildStartInputOptions {
  mediaIds: string[];
  task: TaskKind | '';
  batchMode: boolean;
  hasAudio?: boolean;
  recipeName?: string;
  recipes?: Recipe[];
  catalog?: CatalogManifest;
  capabilities?: CapabilityInfo;
  /** The step registry; tests add steps that exist only in them. */
  steps?: readonly StepDefinition[];
  /** Run only this part of the one video (the section preview); Start sends none. */
  videoRange?: VideoRange | null;
}

/** Pure builder for the `StartBatchInput` payload sent to `start_jobs`. */
export function buildStartInput(
  rawSettings: UiSettings,
  options: BuildStartInputOptions,
): StartBatchInput {
  const settings = options.capabilities
    ? withListedDevice(rawSettings, options.capabilities)
    : rawSettings;
  const { videoTask, usingTemporalVideo, imageFixes, noRestoreModel, audioDisabled } =
    deriveStartFlags(settings, options.hasAudio !== false);
  const videoModel = options.catalog?.video_models?.find(
    (model) => model.model_id === settings.selected_video_model_id,
  );
  const hidesSteps = hidesVideoSteps(usingTemporalVideo, videoModel);
  const effectiveFixes =
    !hidesSteps && settings.task !== 'edit' && Boolean(settings.task)
      ? settings.fix_stages
      : imageFixes;
  const stepStages = activeStepStages(settings, hidesSteps, options.steps).map(
    ({ selection }) => selection,
  );
  const recipeName =
    options.recipeName ??
    (options.recipes && options.catalog
      ? (options.recipes.find((recipe) => recipeMatches(recipe, settings, options.catalog!))
          ?.name ?? '')
      : '');
  const primaryParams =
    settings.task === 'upscale'
      ? settings.primary_params && Object.keys(settings.primary_params).length > 0
        ? { ...settings.primary_params }
        : undefined
      : settings.task === 'video' &&
          usingTemporalVideo &&
          takesTuning(videoModel) &&
          settings.primary_params
        ? (() => {
            const entries = Object.entries(settings.primary_params).filter(([key]) =>
              key.startsWith('vsr_'),
            );
            return entries.length > 0 ? Object.fromEntries(entries) : undefined;
          })()
        : undefined;
  return {
    media_ids: options.mediaIds,
    // What the plan card showed, kept with the job for the result history.
    ui: {
      quality: settings.quality,
      content: settings.content,
      recipe_name: recipeName,
      fixes: [...settings.fixes],
    },
    batch_mode: options.batchMode,
    task: options.task as TaskKind,
    video_task: videoTask,
    model_id: noRestoreModel ? '' : settings.selected_model_id,
    video_model_id: settings.selected_video_model_id,
    fix_stages: hidesSteps ? [] : effectiveFixes,
    // Omitted when empty, as the host writes it, so older start inputs stay the same.
    ...(stepStages.length > 0 ? { step_stages: stepStages } : {}),
    // Upscale and tuned video; the host keeps the ones the model declares (creativity or vsr_tuning).
    ...(primaryParams ? { primary_params: primaryParams } : {}),
    // Only the section preview sends it, for a single video.
    ...(options.videoRange ? { video_range: { ...options.videoRange } } : {}),
    custom_model_path: settings.custom_model_path,
    output_directory: settings.output_directory,
    output_format: outputFormatKeepingAlpha(stepStages, settings.output_format, options.steps),
    output_scale: settings.output_scale,
    // Photos only; omitted when empty, as the host writes it.
    ...(settings.task === 'upscale' && settings.target_size
      ? { target_size: { ...settings.target_size } }
      : {}),
    preserve_metadata: settings.preserve_metadata,
    jpeg_quality: settings.jpeg_quality,
    device: settings.device_id,
    tile_size: settings.tile_size,
    halo: settings.halo,
    precision: settings.precision,
    safe_memory: settings.safe_memory,
    neural_engine: settings.neural_engine ?? true,
    deflicker: hidesSteps ? false : settings.deflicker,
    deflicker_window: settings.deflicker_window,
    video_container: settings.video_container,
    video_codec: settings.video_codec ?? 'auto',
    // Output's Bit depth row, for the frame-by-frame engine; H.264 and ProRes 422 are 8-bit.
    video_bit_depth:
      settings.task === 'video' &&
      !hidesSteps &&
      settings.video_bit_depth === 10 &&
      !['h264', 'prores'].includes(settings.video_codec ?? 'auto')
        ? 10
        : 8,
    ...(settings.task === 'video' &&
    !hidesSteps &&
    Boolean(settings.video_av1_film_grain) &&
    stepStages.some((stage) => stage.step === 'grain')
      ? { video_av1_film_grain: true }
      : {}),
    external_ffmpeg_path: settings.external_ffmpeg_path ?? '',
    video_hdr_mode: hidesSteps ? 'tone_map' : (settings.video_hdr_mode ?? 'tone_map'),
    video_target_resolution: settings.video_target_resolution ?? 0,
    video_low_memory: settings.video_low_memory ?? true,
    video_crf: settings.video_crf,
    enable_live_preview: settings.enable_live_preview,
    allow_unsafe_pickle_model: settings.allow_unsafe_pickle_model,
    // Frame interpolation is a frame-by-frame (or keeps_steps) video stage.
    video_interpolation:
      settings.task === 'video' && !hidesSteps ? (settings.video_interpolation ?? 'off') : 'off',
    video_interpolation_order: settings.video_interpolation_order ?? 'after_upscale',
    video_slow_motion: slowMotionApplies(settings, hidesSteps),
    video_clean_audio:
      settings.task === 'video' &&
      !audioDisabled &&
      !slowMotionApplies(settings, hidesSteps) &&
      Boolean(settings.video_clean_audio),
    video_audio_model: settings.video_audio_model ?? '',
    output_bit_depth: outputBitDepthFor(
      settings.output_format,
      outputFormatKeepingAlpha(stepStages, settings.output_format, options.steps),
      settings.output_bit_depth ?? 8,
    ),
    ...(settings.photo_bit_depth && settings.photo_bit_depth !== 'auto'
      ? { photo_bit_depth: settings.photo_bit_depth }
      : {}),
  };
}
