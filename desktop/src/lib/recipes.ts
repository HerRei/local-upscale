import { available, isComingSoon } from './comingSoon';
import { translate, type Translator } from './i18n';
import { strengthOf, withStrength } from './fixRows';
import { chooseFixModel, fixStageKind } from './fixStages';
import { settingsPhotoBitDepth, type PhotoBitDepth } from './outputFormats';
import {
  CREATIVITY_DEFAULT,
  CREATIVITY_MAX,
  CREATIVITY_MIN,
  CREATIVITY_PARAM,
  creativityOf,
} from './photoBundles';
import { NO_PICKS, withPick, type SessionPicks } from './picks';
import {
  activeStepStages,
  choosePresetModel,
  fixesOf,
  isRestoreTask,
  photoModelRunsAt1x,
  slowMotionApplies,
} from './plan';
import { isFixStageKind, isVideoOrUpscalePrimaryKind } from './steps';
import type {
  AppSnapshot,
  CatalogVideoModel,
  DeviceInfo,
  EditSpeed,
  FixKind,
  FixStageSelection,
  Quality,
  Recipe,
  StepStageSelection,
  TargetSizeSetting,
  TaskKind,
  UiSettings,
} from './types';

/** The menu and library cut an Edit recipe's instruction after this many characters. */
const EDIT_LINE_CHARACTERS = 48;

/**
 * The second line of an Edit recipe: `Edit · ` and the instruction on one line, cut with `…`
 * (`uncut`: the whole instruction, for a tooltip).
 */
export function editRecipeLine(
  recipe: Pick<Recipe, 'edit_prompt'>,
  tr: Translator = translate,
  uncut = false,
): string {
  const text = (recipe.edit_prompt ?? '').replace(/\s+/g, ' ').trim();
  const characters = Array.from(text);
  const prompt =
    !uncut && characters.length > EDIT_LINE_CHARACTERS
      ? `${characters.slice(0, EDIT_LINE_CHARACTERS).join('').trimEnd()}…`
      : text;
  return tr('recipes.plan.editLine', { prompt });
}

/**
 * What applying an Edit recipe sets: the task, the model (when this LocalSR still lists the
 * bundle, or has your own files), Steps, the saved Edit size, the Seed and Quality when stored.
 * The instruction is set by the window; the Expert settings, Save to and hardware stay.
 */
function editRecipePatch(
  recipe: Recipe,
  snapshot: Partial<Pick<AppSnapshot, 'edit'>>,
): Partial<UiSettings> {
  const modelId = recipe.edit_model_id ?? '';
  const known =
    modelId === '__custom__'
      ? Boolean(snapshot.edit?.custom_model)
      : available(snapshot.edit?.models ?? []).some((model) => model.model_id === modelId);
  return {
    task: 'edit',
    ...(known ? { edit_model_id: modelId } : {}),
    ...(recipe.edit_steps !== undefined ? { edit_steps: recipe.edit_steps } : {}),
    ...(recipe.edit_max_dimension !== undefined
      ? { edit_max_dimension: recipe.edit_max_dimension }
      : {}),
    ...(recipe.edit_seed !== undefined ? { edit_seed: recipe.edit_seed } : {}),
    ...(recipe.edit_speed ? { edit_speed: recipe.edit_speed } : {}),
  };
}

function supportsSixteenBitFormat(format: UiSettings['output_format']): boolean {
  return format === 'png' || format === 'tif' || format === 'dng' || format === 'fits';
}

/**
 * Photo bit depth recorded on a recipe: `photo_bit_depth` when present, legacy
 * `output_bit_depth: 16` as `'16'`, `output_bit_depth: 8` as `'auto'`, or `undefined` on older
 * recipes that did not record depth.
 */
export function recipePhotoBitDepth(
  recipe: Pick<Recipe, 'photo_bit_depth' | 'output_bit_depth'>,
): PhotoBitDepth | undefined {
  if (
    recipe.photo_bit_depth === 'auto' ||
    recipe.photo_bit_depth === '8' ||
    recipe.photo_bit_depth === '16'
  ) {
    return recipe.photo_bit_depth;
  }
  if (recipe.output_bit_depth === 16) return '16';
  if (recipe.output_bit_depth === 8) return 'auto';
  return undefined;
}

/** Build the UiSettings patch applied when activating a saved recipe. */
export function recipeSettingsPatch(
  recipe: Recipe,
  snapshot: Pick<AppSnapshot, 'catalog'> & Partial<Pick<AppSnapshot, 'edit'>>,
  current: UiSettings,
): Partial<UiSettings> {
  if (recipe.task === 'edit') return editRecipePatch(recipe, snapshot);
  const comingSoonIds = new Set(
    [
      ...snapshot.catalog.models,
      ...(snapshot.catalog.photo_models ?? []),
      ...(snapshot.catalog.video_models ?? []),
      ...(snapshot.catalog.audio_models ?? []),
    ]
      .filter((entry) => isComingSoon(entry))
      .map((entry) => entry.model_id),
  );
  const fix_stages = recipeFixStages(recipe, snapshot.catalog);
  const step_stages = recipeStepStages(recipe, comingSoonIds);
  const recipeModel = available(snapshot.catalog.models).find(
    (model) => model.model_id === recipe.model_id,
  );
  const usableModelId = comingSoonIds.has(recipe.model_id) ? '' : recipe.model_id;
  const targetRestoring = isRestoreRecipe(recipe, snapshot.catalog);
  const targetTask: TaskKind =
    recipe.task === 'upscale' && targetRestoring ? 'denoise' : recipe.task;
  const targetVideoTask =
    targetTask === 'video' ? (targetRestoring ? 'denoise' : 'upscale') : 'upscale';
  const migratedFromUpscale1x =
    targetRestoring &&
    recipe.task !== 'denoise' &&
    !(recipe.task === 'video' && recipe.video_task === 'denoise');
  const recipeQuality = qualitySlot(recipe.quality);
  const targetModelId = migratedFromUpscale1x
    ? (fix_stages.at(-1)?.model_id ??
      (targetTask === 'video'
        ? ''
        : recipeModel?.native_scale === 1
          ? usableModelId
          : (choosePresetModel(
              snapshot as AppSnapshot,
              'denoise',
              recipeQuality,
              recipe.content || current.content,
              current.preset_pins,
            )?.model_id ?? '')))
    : usableModelId;

  const recipeTarget =
    targetTask === 'upscale' && !targetRestoring ? (recipe.target_size ?? null) : null;
  const outputFormat = recipe.output_format ?? current.output_format;
  const recipeDepth = recipePhotoBitDepth(recipe);
  return {
    task: targetTask,
    ...(targetTask === 'video' ? { video_task: targetVideoTask } : {}),
    selected_model_id: targetModelId,
    selected_video_model_id:
      targetRestoring || !recipe.video_model_id || comingSoonIds.has(recipe.video_model_id)
        ? 'frame_by_frame'
        : recipe.video_model_id,
    fix_stages,
    step_stages,
    custom_model_path: recipe.custom_model_path ?? '',
    output_scale: targetRestoring
      ? 1
      : Math.min(recipeModel?.native_scale ?? recipe.output_scale, recipe.output_scale),
    // A photo's output size (a recipe without one clears the current one); the factor above
    // stays for when it is cleared.
    ...(recipeTarget || current.target_size ? { target_size: recipeTarget } : {}),
    output_format: outputFormat,
    output_bit_depth:
      recipeDepth === '16' && supportsSixteenBitFormat(outputFormat)
        ? 16
        : recipeDepth !== undefined
          ? 8
          : current.output_bit_depth,
    ...(recipeDepth !== undefined
      ? { photo_bit_depth: recipeDepth }
      : current.photo_bit_depth !== undefined
        ? { photo_bit_depth: current.photo_bit_depth }
        : {}),
    preserve_metadata: recipe.preserve_metadata ?? current.preserve_metadata,
    jpeg_quality: recipe.jpeg_quality ?? current.jpeg_quality,
    tile_size: recipe.tile_size,
    halo: recipe.halo,
    precision: recipe.precision,
    safe_memory: recipe.safe_memory,
    deflicker: recipe.deflicker ?? current.deflicker,
    deflicker_window: recipe.deflicker_window ?? current.deflicker_window,
    video_container: recipe.video_container || current.video_container,
    video_codec: recipe.video_codec || current.video_codec || 'auto',
    external_ffmpeg_path: current.external_ffmpeg_path ?? '',
    video_hdr_mode: recipe.video_hdr_mode ?? 'tone_map',
    video_target_resolution: recipe.video_target_resolution ?? 0,
    video_low_memory: recipe.video_low_memory ?? true,
    video_crf: recipe.video_crf ?? current.video_crf,
    // Recipes saved before 0.3.7 carry no interpolation, so they run without it.
    video_interpolation: recipe.video_interpolation || 'off',
    video_interpolation_order: recipe.video_interpolation_order || 'after_upscale',
    video_slow_motion: recipe.video_slow_motion ?? false,
    video_clean_audio: recipe.video_clean_audio ?? false,
    video_audio_model:
      recipe.video_audio_model && !comingSoonIds.has(recipe.video_audio_model)
        ? recipe.video_audio_model
        : '',
    allow_unsafe_pickle_model: false,
    quality: recipe.quality || 'custom',
    content: recipe.content || current.content,
    fixes: fix_stages.map((selection) => selection.fix),
    ...recipeCreativityPatch(recipe, current),
  };
}

/** The creativity a recipe's upscale stage holds, when it is a whole number from 0 to 8. */
export function recipeCreativity(recipe: Recipe): number | undefined {
  const value = recipe.stages?.find((stage) => stage.kind === 'upscale')?.params?.[
    CREATIVITY_PARAM
  ];
  return typeof value === 'number' &&
    Number.isInteger(value) &&
    value >= CREATIVITY_MIN &&
    value <= CREATIVITY_MAX
    ? value
    : undefined;
}

/** `primary_params` with the recipe's creativity; the other keys stay, and a recipe without
 * one leaves them as they are. */
function recipeCreativityPatch(recipe: Recipe, current: UiSettings): Partial<UiSettings> {
  const creativity = recipeCreativity(recipe);
  return creativity === undefined
    ? {}
    : { primary_params: { ...current.primary_params, [CREATIVITY_PARAM]: creativity } };
}

/** True when a recipe runs Restore (including old non-Restore recipes saved at 1×). */
export function isRestoreRecipe(
  recipe: Pick<Recipe, 'task' | 'video_task' | 'output_scale'> & Partial<Pick<Recipe, 'model_id'>>,
  catalog?: Pick<AppSnapshot['catalog'], 'photo_models'>,
): boolean {
  // A photo bundle (Kandinsky ImageSR) has a mode of its own at the same size: Upscale at 1×.
  if (
    recipe.task === 'upscale' &&
    recipe.output_scale === 1 &&
    photoModelRunsAt1x(
      available(catalog?.photo_models ?? []).find((model) => model.model_id === recipe.model_id),
    )
  )
    return false;
  return (
    recipe.task === 'denoise' ||
    (recipe.task === 'video' && recipe.video_task === 'denoise') ||
    ((recipe.task === 'upscale' || recipe.task === 'video') && recipe.output_scale === 1)
  );
}

/** A recipe stage keeps a fix's strength only when it is under Full. */
export function strengthParams(selection: FixStageSelection): { params?: { strength: number } } {
  const strength = strengthOf(selection);
  return strength < 1 ? { params: { strength } } : {};
}

/** Preset slot for a quality value (`'quick'` or `'best'`; custom/unset defaults to `'best'`). */
export function qualitySlot(quality: Quality | '' | undefined): 'quick' | 'best' {
  return quality === 'quick' || quality === 'best' ? quality : 'best';
}

interface BuildEditRecipeInput {
  id: string;
  name: string;
  settings: Pick<UiSettings, 'edit_model_id' | 'edit_steps' | 'edit_max_dimension' | 'edit_seed'>;
  editPrompt: string;
  editSpeedNow: EditSpeed | null;
}

/** An Edit recipe: the six settings that decide the picture, never Expert, Save to or hardware. */
export function buildEditRecipe({
  id,
  name,
  settings,
  editPrompt,
  editSpeedNow,
}: BuildEditRecipeInput): Recipe {
  return {
    id,
    name,
    task: 'edit',
    // Read only by LocalSR 0.6 and earlier, which apply and save them when the recipe is
    // chosen there: a new install's values, with FP32 as they know no `auto`. The host stores
    // these whatever is sent.
    model_id: '',
    output_scale: 4,
    tile_size: 256,
    halo: 32,
    precision: 'fp32',
    safe_memory: false,
    output_format: 'png',
    edit_prompt: editPrompt.trim(),
    edit_model_id: settings.edit_model_id,
    ...(editSpeedNow ? { edit_speed: editSpeedNow } : {}),
    edit_steps: settings.edit_steps,
    edit_max_dimension: settings.edit_max_dimension,
    edit_seed: settings.edit_seed,
  };
}

interface BuildRecipeInput {
  id: string;
  name: string;
  settings: UiSettings;
  catalog: Pick<AppSnapshot['catalog'], 'models'>;
  videoTask: 'upscale' | 'denoise';
  restoring: boolean;
  usingTemporalVideo: boolean;
  imageFixes: readonly FixStageSelection[];
  activeQuality: Quality;
  noRestoreModel: boolean;
  chosenPhotoModel?: CatalogVideoModel;
  editPrompt?: string;
  editSpeedNow?: EditSpeed | null;
}

/** Build a saved recipe snapshot from the active UI state. */
export function buildRecipe({
  id,
  name,
  settings,
  catalog,
  videoTask,
  restoring,
  usingTemporalVideo,
  imageFixes,
  activeQuality,
  noRestoreModel,
  chosenPhotoModel,
  editPrompt = '',
  editSpeedNow = null,
}: BuildRecipeInput): Recipe | undefined {
  if (!settings.task) return undefined;
  if (settings.task === 'edit') {
    return buildEditRecipe({ id, name, settings, editPrompt, editSpeedNow });
  }
  // The fixes that run before the model; a fix without a model has nothing to keep.
  const recipeFixPrefix = (
    usingTemporalVideo ? [] : restoring ? imageFixes.slice(0, -1) : imageFixes
  ).filter((selection) => selection.model_id);
  const recipeStepStages = activeStepStages(settings, usingTemporalVideo).map(({ selection }) => ({
    step: selection.step,
    ...(selection.model_id ? { model_id: selection.model_id } : {}),
    ...(selection.params && Object.keys(selection.params).length > 0
      ? { params: structuredClone(selection.params) }
      : {}),
  }));
  const photoBitDepth = settingsPhotoBitDepth(settings);
  return {
    id,
    name,
    task: settings.task,
    ...(settings.task === 'video' ? { video_task: videoTask } : {}),
    model_id: settings.selected_model_id,
    output_scale: restoring ? 1 : settings.output_scale,
    ...(settings.task === 'upscale' && !restoring && settings.target_size
      ? { target_size: settings.target_size }
      : {}),
    tile_size: settings.tile_size,
    halo: settings.halo,
    precision: settings.precision,
    safe_memory: settings.safe_memory,
    video_model_id: settings.selected_video_model_id,
    custom_model_path:
      settings.selected_model_id === '__custom__' &&
      settings.custom_model_path.toLowerCase().endsWith('.safetensors')
        ? settings.custom_model_path
        : '',
    output_format: settings.output_format,
    output_bit_depth:
      photoBitDepth === '16' && supportsSixteenBitFormat(settings.output_format) ? 16 : 8,
    ...(photoBitDepth !== 'auto' ? { photo_bit_depth: photoBitDepth } : {}),
    preserve_metadata: settings.preserve_metadata,
    jpeg_quality: settings.jpeg_quality,
    deflicker: settings.deflicker,
    deflicker_window: settings.deflicker_window,
    video_container: settings.video_container,
    video_codec: settings.video_codec ?? 'auto',
    video_hdr_mode: settings.video_hdr_mode ?? 'tone_map',
    video_target_resolution: settings.video_target_resolution ?? 0,
    video_low_memory: settings.video_low_memory ?? true,
    video_crf: settings.video_crf,
    video_interpolation: settings.video_interpolation ?? 'off',
    video_interpolation_order: settings.video_interpolation_order ?? 'after_upscale',
    video_slow_motion: slowMotionApplies(settings, usingTemporalVideo),
    video_clean_audio: Boolean(settings.video_clean_audio),
    video_audio_model: settings.video_audio_model ?? '',
    quality: activeQuality,
    content: settings.content,
    fixes: settings.fixes.filter((fix) => fix !== 'faces'),
    ...(recipeStepStages.length > 0 ? { step_stages: recipeStepStages } : {}),
    stages: noRestoreModel
      ? []
      : [
          ...recipeFixPrefix.map((selection) => ({
            kind: fixStageKind(
              catalog.models.find((model) => model.model_id === selection.model_id),
              selection.fix,
            ),
            model_id: selection.model_id,
            fix: selection.fix,
            ...strengthParams(selection),
          })),
          {
            kind: restoring
              ? ('restore' as const)
              : settings.task === 'video'
                ? ('video' as const)
                : ('upscale' as const),
            model_id:
              settings.task === 'video' && usingTemporalVideo
                ? settings.selected_video_model_id
                : settings.selected_model_id,
            // Kandinsky ImageSR's creativity is saved with the model, at every level.
            ...(chosenPhotoModel
              ? { params: { [CREATIVITY_PARAM]: creativityOf(settings.primary_params) } }
              : {}),
            // Restore's model is its last fix.
            ...(restoring && imageFixes.length
              ? {
                  fix: imageFixes[imageFixes.length - 1].fix,
                  ...strengthParams(imageFixes[imageFixes.length - 1]),
                }
              : {}),
          },
        ],
  };
}

interface PicksOfRecipeInput {
  applied: UiSettings;
  snapshot: AppSnapshot;
  presetDevice?: DeviceInfo;
}

/**
 * The models of a recipe that differ from what its quality chooses here, with the saved
 * pins, become picks: they hold through later ticks, are counted and Reset removes them.
 */
export function picksOfRecipe({
  applied,
  snapshot,
  presetDevice,
}: PicksOfRecipeInput): SessionPicks {
  const quality = applied.quality;
  if ((quality !== 'quick' && quality !== 'best') || !applied.task || applied.task === 'edit') {
    return NO_PICKS;
  }
  let picks = NO_PICKS;
  for (const stage of applied.fix_stages) {
    const preset = chooseFixModel(snapshot, stage.fix, quality, applied.preset_pins, presetDevice);
    if (stage.model_id && preset?.model_id !== stage.model_id) {
      picks = withPick(picks, stage.fix, stage.model_id);
    }
  }
  if (!isRestoreTask(applied) && applied.selected_model_id) {
    const preset = choosePresetModel(
      snapshot,
      applied.task,
      quality,
      applied.content,
      applied.preset_pins,
      applied.video_task === 'denoise' ? 'denoise' : 'upscale',
      presetDevice,
    );
    if (preset && preset.model_id !== applied.selected_model_id) {
      picks = withPick(picks, 'upscaler', applied.selected_model_id);
    }
  }
  return picks;
}

/** Resolve recipe fix stages in order, including recipes that name fixes only in chips. */
export function recipeFixStages(
  recipe: Recipe,
  catalog: AppSnapshot['catalog'],
): FixStageSelection[] {
  if (recipe.task !== 'upscale' && recipe.task !== 'denoise' && recipe.task !== 'video') return [];
  const stages = recipe.stages ?? [];
  const chip = recipe.fixes?.find((fix): fix is Exclude<FixKind, 'faces'> => fix !== 'faces');
  const restoring = isRestoreRecipe(recipe, catalog);
  const primary = restoring
    ? stages.length - 1
    : stages.findIndex((stage) => isVideoOrUpscalePrimaryKind(stage.kind));
  const result: FixStageSelection[] = [];
  stages.forEach((stage, index) => {
    if (!isFixStageKind(stage.kind)) return;
    if (index > primary) return;
    const rawModel = catalog.models.find((entry) => entry.model_id === stage.model_id);
    const model = rawModel && !isComingSoon(rawModel) ? rawModel : undefined;
    const fixes = rawModel
      ? fixesOf(rawModel).filter((fix): fix is Exclude<FixKind, 'faces'> => fix !== 'faces')
      : [];
    const fix = stage.fix ?? (chip && (!rawModel || fixes.includes(chip)) ? chip : fixes[0]);
    if (fix && !result.some((selection) => selection.fix === fix)) {
      const entry: FixStageSelection = {
        fix,
        model_id: rawModel && isComingSoon(rawModel) ? '' : stage.model_id,
      };
      const strength = stage.params?.strength;
      result.push(
        typeof strength === 'number' && strength >= 0 && strength < 1
          ? withStrength(entry, strength)
          : entry,
      );
    }
  });
  return result;
}

/** Whether two target sizes ask for the same output (none and none are the same). */
export function sameTargetSize(
  left: TargetSizeSetting | null | undefined,
  right: TargetSizeSetting | null | undefined,
): boolean {
  if (!left || !right) return !left && !right;
  return (
    left.kind === right.kind &&
    (left.pixels ?? 0) === (right.pixels ?? 0) &&
    (left.width ?? 0) === (right.width ?? 0) &&
    (left.height ?? 0) === (right.height ?? 0) &&
    (left.unit ?? '') === (right.unit ?? '') &&
    (left.ppi ?? null) === (right.ppi ?? null)
  );
}

/** Resolve a recipe's added steps in canonical run order, without per-photo masks. */
export function recipeStepStages(
  recipe: Recipe,
  comingSoonIds?: ReadonlySet<string>,
): StepStageSelection[] {
  if (recipe.task !== 'upscale' && recipe.task !== 'denoise' && recipe.task !== 'video') return [];
  const usingTemporalVideo =
    recipe.task === 'video' &&
    Boolean(recipe.video_model_id) &&
    recipe.video_model_id !== 'frame_by_frame';
  return activeStepStages(
    { task: recipe.task, step_stages: recipe.step_stages ?? [] },
    usingTemporalVideo,
  ).map(({ selection }) => {
    const modelId =
      selection.model_id && !comingSoonIds?.has(selection.model_id) ? selection.model_id : '';
    return {
      step: selection.step,
      ...(modelId ? { model_id: modelId } : {}),
      ...(selection.params && Object.keys(selection.params).length > 0
        ? { params: structuredClone(selection.params) }
        : {}),
    };
  });
}

function sameStepParams(
  left: Record<string, unknown> | undefined,
  right: Record<string, unknown> | undefined,
): boolean {
  const leftKeys = left ? Object.keys(left).sort() : [];
  const rightKeys = right ? Object.keys(right).sort() : [];
  return (
    leftKeys.length === rightKeys.length &&
    leftKeys.every((key, index) => key === rightKeys[index] && left![key] === right![key])
  );
}

function sameStepStages(
  left: readonly StepStageSelection[],
  right: readonly StepStageSelection[],
): boolean {
  return (
    left.length === right.length &&
    left.every(
      (selection, index) =>
        selection.step === right[index].step &&
        (selection.model_id ?? '') === (right[index].model_id ?? '') &&
        sameStepParams(selection.params, right[index].params),
    )
  );
}

export function sameFixStages(left: FixStageSelection[], right: FixStageSelection[]): boolean {
  return (
    left.length === right.length &&
    left.every(
      (selection, index) =>
        selection.fix === right[index].fix &&
        selection.model_id === right[index].model_id &&
        strengthOf(selection) === strengthOf(right[index]),
    )
  );
}

/**
 * A saved recipe is selected while the current settings match what it applies. An Edit recipe
 * also needs the instruction in the field (`prompt`), which the settings do not hold.
 */
export function recipeMatches(
  recipe: Recipe,
  current: UiSettings,
  catalog: AppSnapshot['catalog'],
  prompt = '',
  options?: { itemScoped?: boolean },
): boolean {
  if (recipe.task === 'edit') {
    return (
      current.task === 'edit' &&
      prompt.trim() === (recipe.edit_prompt ?? '').trim() &&
      current.edit_model_id === recipe.edit_model_id &&
      current.edit_steps === recipe.edit_steps &&
      current.edit_max_dimension === recipe.edit_max_dimension &&
      current.edit_seed === recipe.edit_seed &&
      (recipe.edit_speed === undefined || current.edit_speed === recipe.edit_speed)
    );
  }
  const comingSoonIds = new Set(
    [
      ...catalog.models,
      ...(catalog.photo_models ?? []),
      ...(catalog.video_models ?? []),
      ...(catalog.audio_models ?? []),
    ]
      .filter((entry) => isComingSoon(entry))
      .map((entry) => entry.model_id),
  );
  if (
    comingSoonIds.has(recipe.model_id) ||
    (recipe.video_model_id && comingSoonIds.has(recipe.video_model_id)) ||
    (recipe.video_audio_model && comingSoonIds.has(recipe.video_audio_model)) ||
    (recipe.stages ?? []).some((stage) => comingSoonIds.has(stage.model_id)) ||
    (recipe.step_stages ?? []).some((stage) => stage.model_id && comingSoonIds.has(stage.model_id))
  )
    return false;
  const restoring = isRestoreRecipe(recipe, catalog);
  const effectiveTask = recipe.task === 'upscale' && restoring ? 'denoise' : recipe.task;
  if (current.task !== effectiveTask) return false;
  if (
    effectiveTask === 'video' &&
    ((restoring ? 'denoise' : recipe.video_task || 'upscale') !==
      (current.video_task || 'upscale') ||
      (restoring ? 'frame_by_frame' : recipe.video_model_id || 'frame_by_frame') !==
        current.selected_video_model_id)
  )
    return false;
  const recipeModel = available(catalog.models).find((model) => model.model_id === recipe.model_id);
  const scale = restoring
    ? 1
    : Math.min(recipeModel?.native_scale ?? recipe.output_scale, recipe.output_scale);
  const fixes = recipeFixStages(recipe, catalog);
  const migratedFromUpscale1x =
    restoring &&
    recipe.task !== 'denoise' &&
    !(recipe.task === 'video' && recipe.video_task === 'denoise');
  const expectedModelId = migratedFromUpscale1x
    ? (fixes.at(-1)?.model_id ??
      (effectiveTask === 'video'
        ? ''
        : recipeModel?.native_scale === 1
          ? recipe.model_id
          : current.selected_model_id))
    : recipe.model_id;
  const defaultAudioId = available(catalog.audio_models ?? [])[0]?.model_id ?? '';
  // A photo bundle's creativity is part of the recipe: a recipe saved at one level loses its
  // tick at another.
  const bundleRecipe = available(catalog.photo_models ?? []).some(
    (model) => model.model_id === recipe.model_id,
  );
  const usingTemporalVideo =
    effectiveTask === 'video' &&
    !restoring &&
    Boolean(recipe.video_model_id) &&
    recipe.video_model_id !== 'frame_by_frame';
  const currentSteps = activeStepStages(current, usingTemporalVideo).map(
    ({ selection }) => selection,
  );
  const expectedSteps = recipeStepStages(recipe);
  const expectedDepth = recipePhotoBitDepth(recipe);
  const itemScoped = Boolean(options?.itemScoped);
  return (
    current.selected_model_id === expectedModelId &&
    (!bundleRecipe ||
      creativityOf(current.primary_params) === (recipeCreativity(recipe) ?? CREATIVITY_DEFAULT)) &&
    current.output_scale === scale &&
    sameTargetSize(current.target_size, restoring ? null : recipe.target_size) &&
    (itemScoped ||
      (current.precision === recipe.precision &&
        current.tile_size === recipe.tile_size &&
        current.halo === recipe.halo &&
        current.safe_memory === recipe.safe_memory &&
        // Older recipes did not record the output; they match whatever it is.
        (!recipe.output_format || current.output_format === recipe.output_format) &&
        (expectedDepth === undefined || settingsPhotoBitDepth(current) === expectedDepth))) &&
    sameFixStages(current.fix_stages, fixes) &&
    sameStepStages(currentSteps, expectedSteps) &&
    (current.quality || 'custom') === (recipe.quality || 'custom') &&
    (effectiveTask !== 'video' ||
      (Boolean(current.deflicker) === Boolean(recipe.deflicker ?? current.deflicker) &&
        (current.video_interpolation || 'off') === (recipe.video_interpolation || 'off') &&
        (current.video_interpolation_order || 'after_upscale') ===
          (recipe.video_interpolation_order || 'after_upscale') &&
        Boolean(current.video_slow_motion) === Boolean(recipe.video_slow_motion) &&
        Boolean(current.video_clean_audio) === Boolean(recipe.video_clean_audio) &&
        (!recipe.video_clean_audio ||
          (current.video_audio_model || defaultAudioId) ===
            (recipe.video_audio_model || defaultAudioId))))
  );
}
