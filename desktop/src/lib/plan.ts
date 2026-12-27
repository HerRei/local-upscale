import { available, engineSupportsImageModel, isComingSoon } from './comingSoon';
import { editSpeed } from './editing';
import { ANALOG_CLEANUP_DEF, ANALOG_CLEANUP_STEP, TEMPORAL_DEFAULT } from './fixRows';
import { formatBytes } from './format';
import { rankUpscalersForHardware } from './hardwarePreset';
import { translate, type MessageKey, type Translator } from './i18n';
import { hidesVideoSteps } from './videoEngines';
import { targetLabel, targetOnlyResizes } from './targetSize';
import {
  FIX_ROW_LABELS,
  chooseFixModel,
  fixQuality,
  fixStageKind,
  fitsFix,
  rememberedFixModel,
} from './fixStages';
import {
  FIX_LABELS,
  PHASES,
  STEPS,
  stepStage,
  type StepDefinition,
  type StepPlacement,
} from './steps';
import type {
  AppSnapshot,
  CatalogModel,
  CatalogVideoModel,
  ContentKind,
  DeviceInfo,
  EditModel,
  FixKind,
  InterpolationTarget,
  Quality,
  StepStageSelection,
  TaskKind,
  UiSettings,
} from './types';
export { FIX_LABELS };

/** Catalog name without its role suffix, with `4x` written `×4`. */
export function displayName(model: { name: string; display_name?: string }): string {
  if (model.display_name) return model.display_name;
  return model.name
    .split(' — ')[0]
    .replace(' 4x ', ' ×4 ')
    .replace(' 2x ', ' ×2 ')
    .replace(' 1x ', ' ×1 ');
}

/** Problems a 1× checkpoint fixes, derived from purposes when the catalog omits it. */
export function fixesOf(model: CatalogModel): FixKind[] {
  if (model.fixes?.length) return model.fixes;
  if (model.native_scale !== 1 || model.purposes.includes('face')) return [];
  const found: FixKind[] = [];
  if (model.purposes.includes('denoise')) found.push('noise');
  if (model.purposes.includes('deblur')) found.push('blur');
  if (model.purposes.includes('colorize')) found.push('colour');
  if (model.purposes.includes('restoration') && !found.length) found.push('jpeg');
  return found;
}

/**
 * Mirrors `presets.py`: Quick and Best never pick a checkpoint whose rights are
 * unresolved or non-commercial. Labs is a separate axis (validation), so a Labs
 * model with verified rights stays eligible.
 */
export function rightsAllowPreset(model: CatalogModel): boolean {
  return model.commercial_use_allowed === true;
}

/** Mirrors `presets.py`: a slow specialist or coming-soon stand-in is never picked by a preset. */
export function presetMayPick(model: CatalogModel): boolean {
  return !isComingSoon(model) && rightsAllowPreset(model) && model.preset_eligible !== false;
}

function contentMatch(model: CatalogModel, content: ContentKind): number {
  if (content === 'illustration') {
    if (model.purposes.includes('illustration') || model.purposes.includes('anime')) return 2;
    return model.purposes.includes('general') ? 1 : 0;
  }
  if (content === 'film' || content === 'old_video') {
    if (model.purposes.includes(content)) return 2;
    return model.purposes.includes('photo') || model.purposes.includes('general') ? 1 : 0;
  }
  if (model.purposes.includes('photo')) return 2;
  return model.purposes.includes('general') ? 1 : 0;
}

export function rankForQuality(models: CatalogModel[], quality: 'quick' | 'best'): CatalogModel[] {
  return [...models].sort((left, right) => {
    if (quality === 'quick') {
      return (
        right.speed_tier - left.speed_tier ||
        right.speed_factor - left.speed_factor ||
        left.memory_factor - right.memory_factor ||
        left.size_bytes - right.size_bytes ||
        left.model_id.localeCompare(right.model_id)
      );
    }
    return (
      right.quality_tier - left.quality_tier ||
      right.size_bytes - left.size_bytes ||
      right.speed_tier - left.speed_tier ||
      left.model_id.localeCompare(right.model_id)
    );
  });
}

export function presetSlot(task: TaskKind, content: ContentKind, quality: Quality): string {
  return `${task}/${content}/${quality}`;
}

export function effectiveVideoTask(
  settings: Pick<UiSettings, 'video_task'>,
): 'upscale' | 'denoise' {
  return settings.video_task === 'denoise' ? 'denoise' : 'upscale';
}

export function isRestoreTask(settings: Pick<UiSettings, 'task' | 'video_task'>): boolean {
  return (
    settings.task === 'denoise' || (settings.task === 'video' && settings.video_task === 'denoise')
  );
}

/** Whether `output_scale` asks for more than `maxScale` (a photo `target_size` resizes any upscaler's output). */
export function exceedsModelScale(
  settings: Pick<UiSettings, 'task' | 'video_task' | 'output_scale' | 'target_size'>,
  maxScale: number,
): boolean {
  if (isRestoreTask(settings)) return false;
  if (settings.task === 'upscale' && settings.target_size) return false;
  return settings.output_scale > maxScale;
}

/** Upscale always starts at 2×; kept for caller compatibility. */
export function skipsUpscaleModel(
  _settings: Pick<
    UiSettings,
    'task' | 'video_task' | 'output_scale' | 'selected_video_model_id' | 'video_target_resolution'
  >,
): boolean {
  return false;
}
export type Fit = 'runs' | 'heavy' | 'too_heavy' | 'unknown';

/**
 * Hardware fit from the catalog's memory estimate against the device's total
 * memory: below two-thirds runs well, above it needs safe-memory mode, above
 * the total it will not fit. Shared Apple memory includes the OS, so this is
 * deliberately conservative.
 */
export function fitFor(model: { vram_estimate_mb: number }, device?: DeviceInfo): Fit {
  if (!device || !device.total_memory || !model.vram_estimate_mb) return 'unknown';
  const needed = model.vram_estimate_mb * 1024 * 1024;
  if (needed > device.total_memory) return 'too_heavy';
  if (needed > (device.total_memory * 2) / 3) return 'heavy';
  return 'runs';
}

export const FIT_LABELS: Record<Fit, string> = {
  runs: 'Runs well here',
  heavy: 'Heavy here · Safe memory mode helps',
  too_heavy: 'Too heavy for this device',
  unknown: '',
};

const FIT_LABEL_KEYS: Partial<Record<Fit, MessageKey>> = {
  runs: 'modelLibrary.fit.runs',
  heavy: 'modelLibrary.fit.heavy',
  too_heavy: 'modelLibrary.fit.tooHeavy',
};

export function fitLabel(fit: Fit, tr: Translator = translate): string {
  const key = FIT_LABEL_KEYS[fit];
  return key ? tr(key) : '';
}

export interface PlanStage {
  kind:
    | 'deblock'
    | 'restore'
    | 'upscale'
    | 'video'
    | 'edit'
    | 'edit_addon'
    | 'expand_addon'
    | 'deflicker'
    | 'interpolate'
    | 'audio_denoise'
    | 'grain'
    | 'remove_background'
    | 'remove'
    | 'repair'
    | 'dereflect'
    | 'lowlight'
    | 'raw_denoise'
    | 'deinterlace'
    | 'stabilise'
    | 'sdr_to_hdr'
    | 'dehalo'
    | 'sharpen'
    | 'text'
    | 'temporal_denoise'
    | 'analog_cleanup'
    | 'faces';
  /**
   * What the row's Change opens: the fix before the upscaler, the main model, or Faces.
   * Frame interpolation and audio cleanup are set directly and have no Change.
   */
  role: 'fix' | 'primary' | 'face' | 'step' | 'interpolate' | 'audio_denoise';
  /** The problem this row's model fixes, when it fixes one. */
  fix?: Exclude<FixKind, 'faces'>;
  /** The model is the user's remembered choice for that problem and quality. */
  remembered?: boolean;
  /** A fix no catalog model resolves to: the row stays and Start waits for a choice. */
  missing?: boolean;
  label: string;
  /** Extra detail shown on the plan sheet row (e.g. Temporal denoise amount and method). */
  detail?: string;
  model?: CatalogModel;
  videoModel?: CatalogVideoModel;
  interpolationModel?: CatalogVideoModel;
  audioModel?: CatalogVideoModel;
  /** The main model when it is a photo bundle (Kandinsky ImageSR). */
  photoModel?: CatalogVideoModel;
  editModel?: EditModel;
  /** Detectors listed on `StepDefinition.downloads` that this stage still needs. */
  downloads?: CatalogModel[];
  custom?: string;
  installed: boolean;
  /** Missing, and the catalog allows LocalSR to fetch it. */
  canDownload: boolean;
  /** Missing, and only a user-supplied copy is accepted. */
  needsFile: boolean;
  sizeBytes: number;
}

/** The media a task's step stages run on: photos, or frame-by-frame video frames. */
function stepStageMedia(task: UiSettings['task'], usingTemporalVideo: boolean): string | null {
  if (task === 'upscale' || task === 'denoise') return 'image';
  if (task === 'video' && !usingTemporalVideo) return 'video';
  return null;
}

/**
 * The step stages that run for these settings, in their order, with where each runs.
 * Steps this version does not know and steps for another media are left out. With
 * `maskedSteps`, a step that needs paint stays only when it is listed (the plan of one photo);
 * without, every step stays (a start, where the host checks each photo).
 */
export function activeStepStages(
  settings: Pick<UiSettings, 'task' | 'step_stages'>,
  usingTemporalVideo: boolean,
  steps: readonly StepDefinition[] = STEPS,
  maskedSteps?: readonly string[],
): { selection: StepStageSelection; step: StepDefinition; placement: StepPlacement }[] {
  const media = stepStageMedia(settings.task, usingTemporalVideo);
  if (!media) return [];
  const active = (settings.step_stages ?? []).flatMap((selection) => {
    const found =
      stepStage(selection.step, steps) ??
      (selection.step === ANALOG_CLEANUP_STEP
        ? { step: ANALOG_CLEANUP_DEF, placement: 'before_fixes' as const }
        : undefined);
    if (!found || !found.step.media.includes(media)) return [];
    if (found.step.requires_mask && maskedSteps && !maskedSteps.includes(found.step.id)) return [];
    return [{ selection, ...found }];
  });
  // Run order, not the order they were ticked in: Dust & scratches ahead of the background.
  return active.sort(
    (a, b) =>
      PHASES.indexOf(a.step.phase) - PHASES.indexOf(b.step.phase) || a.step.order - b.step.order,
  );
}

/** Whether a catalog model is one of the models a step stage takes (its `model_task`). */
export function servesStep(model: CatalogModel, step: StepDefinition): boolean {
  return (
    !isComingSoon(model) && step.model_task !== null && model.purposes.includes(step.model_task)
  );
}

/**
 * The catalog model a step that runs without a model may use (Dust & scratches fills wider marks
 * with MI-GAN): the one that serves the step's task, when the engine lists the step's feature
 * with `_model` appended (`image_repair_model`). Mirrors `optional_step_model` in job_plan.rs.
 */
export function optionalStepModel(
  models: readonly CatalogModel[],
  step: StepDefinition,
  features: readonly string[],
): CatalogModel | undefined {
  if (step.needs_model || step.model_task === null || step.required_feature === null) {
    return undefined;
  }
  if (!features.includes(`${step.required_feature}_model`)) return undefined;
  return available(models).find((model) => servesStep(model, step));
}

/** The catalog model a step stage runs: the chosen one, when it serves the step's task. */
export function stepStageModel(
  models: CatalogModel[],
  step: StepDefinition,
  selection: StepStageSelection,
): CatalogModel | undefined {
  if (!selection.model_id) return undefined;
  return available(models).find(
    (model) => model.model_id === selection.model_id && servesStep(model, step),
  );
}

/**
 * The step model a native-bundle step's entry names (Reflections' size), from the editing
 * catalog's step models. Mirrors `step_bundle` in job_plan.rs.
 */
export function stepBundle(
  stepModels: readonly EditModel[],
  step: StepDefinition,
  selection: StepStageSelection,
): EditModel | undefined {
  if (!step.native_bundle || step.model_task === null || !selection.model_id) return undefined;
  return available(stepModels).find(
    (model) =>
      model.kind === 'step_model' &&
      model.task === step.model_task &&
      model.model_id === selection.model_id,
  );
}

/** Whether every step row of a plan is ready: a step with a model waits for it as a fix does. */
export function stepStagesReady(stages: readonly PlanStage[]): boolean {
  return stages.every((stage) => stage.role !== 'step' || stage.installed);
}

/** What the output line adds when a step's transparent background forces PNG. */
export const ALPHA_FORMAT_NOTE = 'Saved as PNG to keep the transparent background.';

export function alphaFormatNote(tr: Translator = translate): string {
  return tr('plan.alphaFormatNote');
}

/**
 * The format a job saves in: one that keeps the alpha a step sets (PNG, TIFF, WebP), or
 * PNG in place of any other.
 */
export function outputFormatKeepingAlpha(
  stepStages: readonly StepStageSelection[],
  format: UiSettings['output_format'],
  steps: readonly StepDefinition[] = STEPS,
): UiSettings['output_format'] {
  const setsAlpha = stepStages.some(
    (selection) => stepStage(selection.step, steps)?.step.output_alpha === true,
  );
  return setsAlpha && !['png', 'tif', 'webp'].includes(format) ? 'png' : format;
}

/** The format a photo that is not a camera RAW saves in when DNG is chosen. Mirrors `NOT_RAW_FORMAT` in job_plan.rs. */
export const NOT_RAW_FORMAT: UiSettings['output_format'] = 'tif';

/**
 * The bit depth a job saves at: a DNG is always 16-bit, a DNG that became another format (a
 * step that sets alpha) stays 16-bit, and any other format keeps the chosen depth.
 * Mirrors `output_bit_depth_for` in job_plan.rs.
 */
export function outputBitDepthFor(
  chosen: UiSettings['output_format'],
  saved: UiSettings['output_format'],
  setting: 8 | 16,
): 8 | 16 {
  return saved === 'dng' || chosen === 'dng' || saved === 'fits' || chosen === 'fits'
    ? 16
    : setting;
}

/** Detail line for Temporal denoise in the plan sheet: `{amount}% · Standard` or `{amount}% · {model}`. */
export function temporalDenoiseDetail(
  selection: StepStageSelection | undefined,
  model?: CatalogModel,
  tr: Translator = translate,
): string {
  const raw = selection?.params?.strength;
  const amount =
    typeof raw === 'number' && Number.isFinite(raw)
      ? Math.min(100, Math.max(5, Math.round(raw)))
      : TEMPORAL_DEFAULT;
  return `${amount}% · ${model ? displayName(model) : tr('enhance.stepModel.standard')}`;
}

/**
 * The stages the current settings will run, in order. This reads what is
 * selected (it never re-resolves), so the plan card always tells the truth
 * about the next Start.
 */
export function resolvePlan(
  snapshot: AppSnapshot,
  settings: UiSettings,
  options: {
    usingTemporalVideo: boolean;
    selectedVideoModel?: CatalogVideoModel;
    editModel?: EditModel;
    /** The speed add-on Quick would use with `editModel` (`editSpeedAddon`). */
    editAddon?: EditModel;
    hasAudio?: boolean;
    /** Steps that need paint, which the open photo has; a step that needs it runs only then. */
    maskedSteps?: readonly string[];
    /** The engine's features: a step with an optional model gets it only when the engine lists it. */
    features?: readonly string[];
    /** The editing catalog's step models (`snapshot.edit.step_models`) for native-bundle steps. */
    stepModels?: readonly EditModel[];
    /** The step registry; tests add steps that exist only in them. */
    steps?: readonly StepDefinition[];
    /**
     * The pixels of the photos the job is for. A target size is resolved from them: the Upscale
     * row names the scale one photo gets, and is a model-less resize when no photo is enlarged.
     */
    sourceSizes?: readonly (readonly [number, number])[];
  },
): PlanStage[] {
  const stages: PlanStage[] = [];
  // The Upscale row of a photo: its factor, or its target size.
  const upscaleLabel = (resizeOnly = false): string =>
    settings.task === 'upscale' && settings.target_size
      ? targetLabel(settings.target_size, options.sourceSizes ?? [], resizeOnly)
      : `Upscale ×${settings.output_scale}`;
  if (settings.task === 'edit') {
    // One native Qwen pass; the bundle is a set of files that download together.
    const model = isComingSoon(options.editModel) ? undefined : options.editModel;
    if (model) {
      stages.push({
        kind: 'edit',
        role: 'primary',
        label: 'Edit',
        editModel: model,
        installed: model.installed,
        canDownload: !model.installed && model.automated_download_allowed,
        needsFile: !model.installed && !model.automated_download_allowed,
        sizeBytes: model.installed ? 0 : model.total_size_bytes,
      });
      // Quick runs the add-on too: a stage only the download code reads, so a missing file
      // is fetched with the model. The Model list leaves it out.
      const addon = isComingSoon(options.editAddon) ? undefined : options.editAddon;
      if (addon && editSpeed(settings, model, addon) === 'lightning') {
        stages.push({
          kind: 'edit_addon',
          role: 'step',
          label: 'Quick',
          editModel: addon,
          installed: addon.installed,
          canDownload: !addon.installed && addon.automated_download_allowed,
          needsFile: !addon.installed && !addon.automated_download_allowed,
          sizeBytes: addon.installed ? 0 : addon.total_size_bytes,
        });
      }
    }
    return stages;
  }
  const byId = (id: string): CatalogModel | undefined =>
    available(snapshot.catalog.models).find((model) => model.model_id === id);
  const remembered = (model: CatalogModel, fix?: Exclude<FixKind, 'faces'>): boolean =>
    Boolean(fix) &&
    rememberedFixModel(snapshot, fix!, fixQuality(settings.quality), settings.preset_pins)
      ?.model_id === model.model_id;
  const stageFor = (
    kind: PlanStage['kind'],
    role: PlanStage['role'],
    label: string,
    model: CatalogModel | undefined,
    fix?: Exclude<FixKind, 'faces'>,
  ): PlanStage | undefined =>
    model && {
      kind,
      role,
      fix,
      remembered: remembered(model, fix),
      label,
      model,
      installed: model.installed,
      canDownload: !model.installed && model.automated_download_allowed,
      needsFile: !model.installed && !model.automated_download_allowed,
      sizeBytes: model.installed ? 0 : model.size_bytes,
    };

  const missingStage = (
    kind: PlanStage['kind'],
    role: PlanStage['role'],
    label: string,
    fix?: Exclude<FixKind, 'faces'>,
  ): PlanStage => ({
    kind,
    role,
    fix,
    label,
    missing: true,
    installed: false,
    canDownload: false,
    needsFile: false,
    sizeBytes: 0,
  });
  const stepDownloadCatalog = snapshot.catalog.step_downloads ?? [];
  const seenDownloads = new Set<string>();
  const attachStepDownloads = (stage: PlanStage, step: StepDefinition): PlanStage => {
    for (const download of step.downloads ?? []) {
      if (seenDownloads.has(download.id)) continue;
      seenDownloads.add(download.id);
      const entry = stepDownloadCatalog.find((item) => item.model_id === download.id);
      if (isComingSoon(entry)) continue;
      if (entry?.installed) continue;
      const model: CatalogModel =
        entry ??
        ({
          model_id: download.id,
          name: download.name,
          filename: '',
          description: '',
          size_bytes: download.size_bytes,
          sha256: '',
          download_url: '',
          architecture: '',
          native_scale: 1,
          purposes: [],
          quality_tier: 2,
          speed_tier: 3,
          recommended_halo: 0,
          source_url: '',
          license_name: '',
          license_url: '',
          author: '',
          memory_factor: 0,
          time_factor: 0,
          speed_factor: 1,
          vram_estimate_mb: 0,
          pair_with: '',
          commercial_use_status: 'allowed',
          commercial_use_allowed: true,
          preset_eligible: false,
          automated_download_allowed: true,
          redistribution_allowed: false,
          attribution_required: false,
          terms_acceptance_required: false,
          engine_id: 'localsr.onnx',
          support_tier: 'supported',
          installed: false,
        } satisfies CatalogModel);
      stage.downloads = [...(stage.downloads ?? []), model];
      stage.installed = false;
      stage.sizeBytes += model.size_bytes;
      if (model.automated_download_allowed) stage.canDownload = true;
      else stage.needsFile = true;
    }
    return stage;
  };
  const stepStageRow = (step: StepDefinition, selection: StepStageSelection): PlanStage => {
    const kind = step.id as PlanStage['kind'];
    if (step.native_bundle) {
      // A bundle of several files that downloads with the start, as Quick's add-on does.
      const bundle = stepBundle(options.stepModels ?? [], step, selection);
      if (!bundle) return attachStepDownloads(missingStage(kind, 'step', step.label), step);
      return attachStepDownloads(
        {
          kind,
          role: 'step',
          label: step.label,
          editModel: bundle,
          installed: bundle.installed,
          canDownload: !bundle.installed && bundle.automated_download_allowed,
          needsFile: !bundle.installed && !bundle.automated_download_allowed,
          sizeBytes: bundle.installed ? 0 : (bundle.missing_size_bytes ?? bundle.total_size_bytes),
        },
        step,
      );
    }
    // Classic removal fills from the photo itself and carries no model, as Start queues it.
    const carriesNoModel = step.id === 'remove' && selection.params?.remove_method === 'classic';
    if (!step.needs_model && step.model_task !== null && step.id !== 'remove') {
      const explicitStandard = selection.model_id === 'standard';
      const chosenModel = explicitStandard
        ? undefined
        : selection.model_id
          ? stepStageModel(snapshot.catalog.models, step, selection)
          : (available(snapshot.catalog.models).find(
              (model) => servesStep(model, step) && model.preset_eligible === true,
            ) ?? optionalStepModel(snapshot.catalog.models, step, options.features ?? []));
      if (chosenModel) {
        const stage =
          stageFor(kind, 'step', step.label, chosenModel) ?? missingStage(kind, 'step', step.label);
        if (step.id === 'temporal_denoise') {
          stage.detail = temporalDenoiseDetail(selection, chosenModel);
        }
        return attachStepDownloads(stage, step);
      }
    }
    const optional =
      carriesNoModel || step.id !== 'remove'
        ? undefined
        : optionalStepModel(snapshot.catalog.models, step, options.features ?? []);
    if (optional) {
      // Runs without it, uses it when named: the row waits for the download like a fix.
      return attachStepDownloads(
        stageFor(kind, 'step', step.label, optional) ?? missingStage(kind, 'step', step.label),
        step,
      );
    }
    if (step.needs_model) {
      // Like a fix: the chosen model's row, or a row that waits for one.
      const model = stepStageModel(snapshot.catalog.models, step, selection);
      const stage =
        stageFor(kind, 'step', step.label, model) ?? missingStage(kind, 'step', step.label);
      const xtrans =
        model?.model_id === 'rawdenoise_treenet' ? byId('rawdenoise_treenet_xtrans') : undefined;
      if (xtrans && !xtrans.installed) {
        // The worker reads the sensor layout from the RAW data. Both graphs must be available.
        stage.downloads = [xtrans];
        stage.sizeBytes += xtrans.size_bytes;
        stage.installed = false;
        stage.canDownload ||= xtrans.automated_download_allowed;
        stage.needsFile ||= !xtrans.automated_download_allowed;
      }
      return attachStepDownloads(stage, step);
    }
    return attachStepDownloads(
      {
        kind,
        role: 'step',
        label: step.label,
        ...(step.id === 'temporal_denoise'
          ? { detail: temporalDenoiseDetail(selection, undefined) }
          : {}),
        installed: true,
        canDownload: false,
        needsFile: false,
        sizeBytes: 0,
      },
      step,
    );
  };

  const hidesSteps = hidesVideoSteps(options.usingTemporalVideo, options.selectedVideoModel);
  const stepStages = activeStepStages(
    settings,
    hidesSteps,
    options.steps,
    options.maskedSteps ?? [],
  );
  for (const { step, selection, placement } of stepStages) {
    if (placement === 'before_fixes') stages.push(stepStageRow(step, selection));
  }
  // Steps ahead of the fixes (Scan) also run ahead of frames added before upscaling.
  const leadingSteps = stages.length;
  const restoring = isRestoreTask(settings);
  const fixStages =
    !hidesSteps && (settings.task === 'upscale' || settings.task === 'video' || restoring)
      ? settings.fix_stages
      : [];
  // Same size's model is its last fix; the ones before it run first, as before an upscale.
  const chip = restoring ? fixStages.at(-1)?.fix : undefined;
  const noRestoreModel = restoring && !chip && settings.selected_model_id !== '__custom__';
  for (const selection of restoring ? fixStages.slice(0, -1) : fixStages) {
    const found = byId(selection.model_id);
    const model = found && fitsFix(found, selection.fix) ? found : undefined;
    const kind = fixStageKind(model, selection.fix);
    const label = FIX_ROW_LABELS[selection.fix];
    stages.push(
      stageFor(kind, 'fix', label, model, selection.fix) ??
        missingStage(kind, 'fix', label, selection.fix),
    );
  }

  if (noRestoreModel) {
    // Same size with no chip selected runs only video options (De-flicker, Frame rate, Clean up audio).
  } else if (
    options.usingTemporalVideo &&
    options.selectedVideoModel &&
    !isComingSoon(options.selectedVideoModel)
  ) {
    const video = options.selectedVideoModel;
    stages.push({
      kind: 'video',
      role: 'primary',
      label: settings.video_target_resolution ? 'Upscale' : `Upscale ×${settings.output_scale}`,
      videoModel: video,
      installed: video.installed,
      canDownload: !video.installed && video.automated_download_allowed,
      needsFile: !video.installed && !video.automated_download_allowed,
      sizeBytes: video.installed ? 0 : (video.missing_size_bytes ?? video.total_size_bytes),
    });
  } else if (
    settings.task === 'upscale' &&
    !options.usingTemporalVideo &&
    settings.target_size &&
    targetOnlyResizes(settings.target_size, options.sourceSizes ?? [])
  ) {
    // Every photo is brought down to the target (or already is): no model is needed.
    stages.push({
      kind: 'upscale',
      role: 'primary',
      label: upscaleLabel(true),
      installed: true,
      canDownload: false,
      needsFile: false,
      sizeBytes: 0,
    });
  } else if (settings.selected_model_id === '__custom__') {
    stages.push({
      kind: restoring ? 'restore' : 'upscale',
      role: 'primary',
      label: restoring ? 'Fix' : upscaleLabel(),
      custom: settings.custom_model_path,
      installed: Boolean(settings.custom_model_path),
      canDownload: false,
      needsFile: !settings.custom_model_path,
      sizeBytes: 0,
    });
  } else if (!restoring && photoModel(snapshot, settings.selected_model_id)) {
    // Kandinsky ImageSR: the bundle's row, downloaded with all its files.
    const bundle = photoModel(snapshot, settings.selected_model_id)!;
    stages.push({
      kind: 'upscale',
      role: 'primary',
      label: upscaleLabel(),
      photoModel: bundle,
      installed: bundle.installed,
      canDownload: !bundle.installed && bundle.automated_download_allowed,
      needsFile: !bundle.installed && !bundle.automated_download_allowed,
      sizeBytes: bundle.installed ? 0 : (bundle.missing_size_bytes ?? bundle.total_size_bytes),
    });
  } else {
    const primary = byId(settings.selected_model_id);
    const restoreLabel = chip
      ? FIX_ROW_LABELS[chip]
      : primary?.purposes.includes('colorize')
        ? FIX_ROW_LABELS.colour
        : 'Fix';
    const stage = stageFor(
      restoring ? 'restore' : 'upscale',
      'primary',
      restoring ? restoreLabel : upscaleLabel(),
      primary,
      restoring && primary && chip && fixesOf(primary).includes(chip) ? chip : undefined,
    );
    if (stage) stages.push(stage);
    else if (chip) stages.push(missingStage('restore', 'primary', FIX_ROW_LABELS[chip], chip));
  }

  if (settings.task === 'video' && !hidesSteps && settings.deflicker) {
    const deflickerStep = (options.steps ?? STEPS).find((step) => step.id === 'deflicker');
    const deflickerSelection = (settings.step_stages ?? []).find(
      (selection) => selection.step === 'deflicker',
    );
    const deflickerModel =
      deflickerStep && deflickerSelection?.model_id !== 'standard'
        ? deflickerSelection?.model_id
          ? stepStageModel(snapshot.catalog.models, deflickerStep, deflickerSelection)
          : available(snapshot.catalog.models).find(
              (model) => servesStep(model, deflickerStep) && model.preset_eligible === true,
            )
        : undefined;
    stages.push(
      stageFor('deflicker', 'step', 'De-flicker', deflickerModel) ?? {
        kind: 'deflicker',
        role: 'step',
        label: 'De-flicker',
        installed: true,
        canDownload: false,
        needsFile: false,
        sizeBytes: 0,
      },
    );
  }

  // Frame interpolation is a frame-by-frame video stage; the plan lists it where it runs.
  const target = settings.video_interpolation ?? 'off';
  const interpolation = available(snapshot.catalog.interpolation_models ?? [])[0];
  if (settings.task === 'video' && !hidesSteps && target !== 'off' && interpolation) {
    const stage: PlanStage = {
      kind: 'interpolate',
      role: 'interpolate',
      label: interpolationLabel(target),
      interpolationModel: interpolation,
      installed: interpolation.installed,
      canDownload: !interpolation.installed && interpolation.automated_download_allowed,
      needsFile: !interpolation.installed && !interpolation.automated_download_allowed,
      sizeBytes: interpolation.installed
        ? 0
        : (interpolation.missing_size_bytes ?? interpolation.total_size_bytes),
    };
    if (settings.video_interpolation_order === 'before_upscale')
      stages.splice(leadingSteps, 0, stage);
    else stages.push(stage);
  }

  for (const { step, selection, placement } of stepStages) {
    if (placement === 'after_primary') stages.push(stepStageRow(step, selection));
  }

  // Audio cleanup runs before video processing when the source has an audio track.
  const audioModel = resolveAudioModel(snapshot.catalog.audio_models, settings.video_audio_model);
  if (
    settings.task === 'video' &&
    settings.video_clean_audio &&
    options.hasAudio !== false &&
    !slowMotionApplies(settings, hidesSteps) &&
    audioModel
  ) {
    stages.unshift({
      kind: 'audio_denoise',
      role: 'audio_denoise',
      label: 'Clean up audio',
      audioModel,
      installed: audioModel.installed,
      canDownload: !audioModel.installed && audioModel.automated_download_allowed,
      needsFile: !audioModel.installed && !audioModel.automated_download_allowed,
      sizeBytes: audioModel.installed
        ? 0
        : (audioModel.missing_size_bytes ?? audioModel.total_size_bytes),
    });
  }
  return stages;
}

/** The photo bundle (Kandinsky ImageSR) named `modelId`, or undefined for any other model. */
export function photoModel(
  snapshot: Pick<AppSnapshot, 'catalog'>,
  modelId: string,
): CatalogVideoModel | undefined {
  return available(snapshot.catalog.photo_models ?? []).find((model) => model.model_id === modelId);
}

/** Whether a photo bundle has a mode of its own at the same size (Kandinsky ImageSR's x1), so
 * Upscale at 1× still runs it. Mirrors `photo_model_runs_at_1x` in catalog.rs. */
export function photoModelRunsAt1x(model: CatalogVideoModel | undefined): boolean {
  return Boolean(model?.scales?.includes(1));
}

/** Slow motion counts only as 2x or 4x added frames on the frame-by-frame engine; the engine
 * leaves out the sound then, so no audio step is planned either. */
export function slowMotionApplies(settings: UiSettings, usingTemporalVideo: boolean): boolean {
  return (
    settings.task === 'video' &&
    !usingTemporalVideo &&
    Boolean(settings.video_slow_motion) &&
    (settings.video_interpolation === 'x2' || settings.video_interpolation === 'x4')
  );
}

/** A finished result at least 1.5 times as long as its original is slow motion: the two cannot
 * be played on one clock, so the viewer shows the result alone. */
export function isSlowMotionResult(
  result: { output_duration_seconds?: number; partial?: boolean } | undefined,
  media: { duration_seconds: number } | undefined,
): boolean {
  const original = media?.duration_seconds ?? 0;
  const length = result?.output_duration_seconds ?? 0;
  return !result?.partial && original > 0 && length >= original * 1.5;
}

/** Selected audio cleanup model, falling back to the catalog default for empty or unknown ids. */
export function resolveAudioModel(
  audioModels: CatalogVideoModel[] | undefined,
  modelId?: string,
): CatalogVideoModel | undefined {
  const usable = available(audioModels ?? []);
  if (!usable.length) return undefined;
  return (modelId ? usable.find((model) => model.model_id === modelId) : undefined) ?? usable[0];
}

const INTERPOLATION_RATES: Record<Exclude<InterpolationTarget, 'off'>, [number, number]> = {
  x2: [2, 0],
  x4: [4, 0],
  fps60: [0, 60],
  fps120: [0, 120],
};

export function resultFps(target: Exclude<InterpolationTarget, 'off'>, fps: number): number | null {
  if (!(fps > 0)) return null;
  const [multiplier, rate] = INTERPOLATION_RATES[target];
  return multiplier ? fps * multiplier : fps >= rate * 0.99 ? fps : rate;
}

/** The plan row's name for an interpolation target. */
export function interpolationLabel(
  target: Exclude<InterpolationTarget, 'off'>,
  tr: Translator = translate,
): string {
  const [multiplier, rate] = INTERPOLATION_RATES[target];
  return multiplier
    ? tr('plan.interpolateScale', { scale: multiplier })
    : tr('plan.interpolateFps', { fps: rate });
}

/**
 * The frame rate a target gives a source, as the worker computes it. A fixed rate
 * at or below the source rate leaves the video unchanged.
 */
export function frameRateChange(
  target: Exclude<InterpolationTarget, 'off'>,
  fps: number,
  tr: Translator = translate,
): string {
  if (!(fps > 0)) return '';
  const [multiplier, rate] = INTERPOLATION_RATES[target];
  const format = (value: number) => String(Number(value.toFixed(3)));
  if (!multiplier && fps >= rate * 0.99) {
    return tr('plan.frameRateKept', { fps: format(fps) });
  }
  return tr('plan.frameRateChange', {
    from: format(fps),
    to: format(multiplier ? fps * multiplier : rate),
  });
}

export interface PendingDownloads {
  stages: PlanStage[];
  /** Bytes still to fetch for all of them. */
  bytes: number;
  /** Bytes still to fetch per model id: its size less a part kept from an earlier try. */
  left: Record<string, number>;
}

export type StageTarget = CatalogModel | CatalogVideoModel | EditModel;

export function stagePrimaryTarget(stage: PlanStage): StageTarget | undefined {
  return (
    stage.model ??
    stage.videoModel ??
    stage.interpolationModel ??
    stage.audioModel ??
    stage.photoModel ??
    stage.editModel
  );
}

export function stageTargets(stage: PlanStage): StageTarget[] {
  const primary = stagePrimaryTarget(stage);
  return [...(primary ? [primary] : []), ...(stage.downloads ?? [])];
}

/**
 * Stages LocalSR can fetch itself before the job, and what is left to fetch for them.
 * `kept` holds the bytes an interrupted or cancelled download left behind per model id;
 * the next download continues from there.
 */
export function pendingDownloads(
  stages: PlanStage[],
  kept: Record<string, number> = {},
): PendingDownloads {
  const left: Record<string, number> = {};
  const pending = stages.filter((stage) => {
    if (!stage.canDownload) return false;
    const downloads = stage.downloads ?? [];
    const primary = stagePrimaryTarget(stage);
    const detectorBytes = downloads.reduce(
      (sum, file) => sum + (file.installed ? 0 : file.size_bytes),
      0,
    );
    let added = false;
    if (primary && !primary.installed && primary.automated_download_allowed) {
      const id = primary.model_id;
      if (!(id in left)) {
        const primaryBytes = Math.max(0, stage.sizeBytes - detectorBytes);
        // Host kept bytes count complete bundle files plus the partial; stage.sizeBytes
        // uses missing_size_bytes which already excludes complete files.
        const alreadyInstalled =
          'total_size_bytes' in primary ? Math.max(0, primary.total_size_bytes - primaryBytes) : 0;
        const partialKept = Math.max(0, Math.max(0, kept[id] ?? 0) - alreadyInstalled);
        left[id] = Math.max(0, primaryBytes - partialKept);
        added = true;
      }
    }
    for (const file of downloads) {
      if (file.installed || !file.automated_download_allowed) continue;
      const id = file.model_id;
      if (id in left) continue;
      left[id] = Math.max(0, file.size_bytes - Math.max(0, kept[id] ?? 0));
      added = true;
    }
    return added;
  });
  const bytes = Object.values(left).reduce((total, size) => total + size, 0);
  return { stages: pending, bytes, left };
}

/**
 * `kept` once a download of `id` has ended with `downloaded` bytes on disk. A completed
 * download sends none and leaves nothing to subtract.
 */
export function withKeptBytes(
  kept: Record<string, number>,
  id: string,
  downloaded: unknown,
): Record<string, number> {
  const bytes = Number(downloaded);
  const next = { ...kept };
  if (Number.isFinite(bytes) && bytes > 0) next[id] = bytes;
  else delete next[id];
  return next;
}

/**
 * A model that only a step uses (background removal, the Dust & scratches fill, Low light, Faces,
 * Photo Check for Suggestions, or RAW denoise): never an upscaler, a fix or Restore's model.
 * Mirrors `validate_model_for_task` in commands.rs.
 */
export function isStepModel(model: CatalogModel): boolean {
  return ['background', 'inpaint', 'lowlight', 'face_recovery', 'diagnosis', 'rawdenoise'].some(
    (purpose) => model.purposes.includes(purpose),
  );
}

export function modelsForTask(
  snapshot: AppSnapshot,
  task: TaskKind | '',
  videoTask: 'upscale' | 'denoise' = 'upscale',
): CatalogModel[] {
  const catalogModels = available(snapshot.catalog.models).filter((model) =>
    engineSupportsImageModel(model, snapshot.engine),
  );
  if (task === 'denoise' || (task === 'video' && videoTask === 'denoise')) {
    return catalogModels.filter(
      (model) =>
        model.native_scale === 1 && !model.purposes.includes('face') && !isStepModel(model),
    );
  }
  if (task === 'upscale' || task === 'video') {
    return catalogModels.filter(
      (model) => model.native_scale > 1 && !model.purposes.includes('face') && !isStepModel(model),
    );
  }
  return [];
}

/** Models shown in the library's initial "For this job" group. */
export function libraryModelsForTask(
  models: CatalogModel[],
  task: TaskKind | '',
  content: ContentKind,
  fix?: Exclude<FixKind, 'faces'>,
  videoTask: 'upscale' | 'denoise' = 'upscale',
  includeSoon = false,
): CatalogModel[] {
  const usable = includeSoon ? models : available(models);
  // A fix stage always chooses among 1× restoration models, whatever the task around it.
  if (task === 'denoise' || (task === 'video' && videoTask === 'denoise') || fix)
    return usable.filter(
      (model) =>
        model.native_scale === 1 &&
        !model.purposes.includes('face') &&
        !isStepModel(model) &&
        (!fix || fixesOf(model).includes(fix)),
    );
  if (task !== 'upscale' && task !== 'video') return [];
  return usable
    .filter((model) => {
      if (model.native_scale <= 1 || model.purposes.includes('face') || isStepModel(model))
        return false;
      if (content === 'illustration') {
        return model.purposes.some((purpose) =>
          ['illustration', 'anime', 'general'].includes(purpose),
        );
      }
      if (content === 'film' || content === 'old_video') {
        return model.purposes.some((purpose) => [content, 'photo', 'general'].includes(purpose));
      }
      return model.purposes.some((purpose) => ['photo', 'general'].includes(purpose));
    })
    .sort((left, right) => {
      return (
        contentMatch(right, content) - contentMatch(left, content) ||
        right.quality_tier - left.quality_tier ||
        right.speed_tier - left.speed_tier
      );
    });
}

/** Count compatible choices beyond the installed current selection. */
export function modelsAvailableBeyondSelection(models: CatalogModel[], selectedId: string): number {
  return available(models).filter((model) => !model.installed || model.model_id !== selectedId)
    .length;
}

/**
 * The checkpoint Quick or Best resolves to for a task and content type.
 *
 * A pin for the slot wins when it names a compatible model. Otherwise models
 * must allow a preset, and the Quick/Best ordering mirrors `presets.py`. For the Restore
 * task the fix chip decides the model instead (see `chooseFixModel`); here it
 * falls back to the first eligible 1× model so a plan always exists.
 */
export function choosePresetModel(
  snapshot: AppSnapshot,
  task: TaskKind,
  quality: 'quick' | 'best',
  content: ContentKind = 'photo',
  pins: Record<string, string> = {},
  videoTask: 'upscale' | 'denoise' = 'upscale',
  device?: DeviceInfo,
): CatalogModel | undefined {
  const restoring = task === 'denoise' || (task === 'video' && videoTask === 'denoise');
  const candidates = modelsForTask(snapshot, task, videoTask);
  const pinned = restoring
    ? undefined
    : candidates.find(
        (model) =>
          model.model_id ===
          (pins[presetSlot(task, content, quality)] ??
            (content === 'astro' ? pins[presetSlot(task, 'photo', quality)] : undefined)),
      );
  // SPEC §11: Skip a saved pin that won't fit this machine for this job while preserving the pin.
  if (pinned && fitFor(pinned, device) !== 'too_heavy') return pinned;
  const eligible = candidates.filter(
    (model) =>
      presetMayPick(model) &&
      (restoring ? !model.purposes.includes('colorize') : contentMatch(model, content) > 0),
  );
  if (task === 'video' && videoTask === 'denoise') return undefined;
  if (restoring) return rankForQuality(eligible, quality)[0];
  const bestMatch = Math.max(0, ...eligible.map((model) => contentMatch(model, content)));
  const topMatched = eligible.filter((model) => contentMatch(model, content) === bestMatch);
  const npuArchs = snapshot.capabilities?.npu_architectures ?? undefined;
  const ranked = device
    ? rankUpscalersForHardware(topMatched, quality, device, npuArchs)
    : rankForQuality(topMatched, quality);
  return ranked[0];
}

/** SPEC §11: Notice when a saved pin fails fit on the current machine and is skipped for this job. */
export function skippedPinNotice(
  snapshot: AppSnapshot,
  task: TaskKind,
  quality: 'quick' | 'best',
  content: ContentKind = 'photo',
  pins: Record<string, string> = {},
  videoTask: 'upscale' | 'denoise' = 'upscale',
  device?: DeviceInfo,
  tr: Translator = translate,
): string | undefined {
  const restoring = task === 'denoise' || (task === 'video' && videoTask === 'denoise');
  if (restoring || !device) return undefined;
  const candidates = modelsForTask(snapshot, task, videoTask);
  const pinned = candidates.find(
    (model) =>
      model.model_id ===
      (pins[presetSlot(task, content, quality)] ??
        (content === 'astro' ? pins[presetSlot(task, 'photo', quality)] : undefined)),
  );
  if (!pinned || fitFor(pinned, device) !== 'too_heavy') return undefined;
  const replacement = choosePresetModel(snapshot, task, quality, content, pins, videoTask, device);
  if (!replacement || replacement.model_id === pinned.model_id) return undefined;
  return tr('plan.skippedPin', {
    pinned: displayName(pinned),
    replacement: displayName(replacement),
  });
}

/** Download size for a preset, counting each model once. */
export function presetDownload(
  quality: 'quick' | 'best',
  current: AppSnapshot,
  ui: UiSettings,
  device?: DeviceInfo,
  tr: Translator = translate,
): string {
  const task = ui.task;
  if (!task || task === 'edit') return '';
  const restoring = isRestoreTask(ui);
  const temporal =
    task === 'video' && !restoring && ui.selected_video_model_id !== 'frame_by_frame';
  const fixes = (
    !temporal && (task === 'upscale' || task === 'video' || restoring) ? ui.fix_stages : []
  ).map((selection) => chooseFixModel(current, selection.fix, quality, ui.preset_pins, device));
  // At Same size no upscaler runs, so only the chosen fixes are counted.
  const primary =
    restoring || skipsUpscaleModel(ui)
      ? undefined
      : choosePresetModel(
          current,
          task,
          quality,
          ui.content,
          ui.preset_pins,
          ui.video_task,
          device,
        );
  const models = new Map(
    [primary, ...fixes]
      .filter((model): model is CatalogModel => model !== undefined)
      .map((model) => [model.model_id, model]),
  );
  const bytes = [...models.values()].reduce(
    (total, model) => total + (model.installed ? 0 : model.size_bytes),
    0,
  );
  return bytes ? tr('enhance.fix.downloadSize', { size: formatBytes(bytes) }) : '';
}

export function supportsHdrPreservation(
  candidate: UiSettings,
  catalog: AppSnapshot['catalog'],
): boolean {
  if (candidate.video_task === 'denoise' || candidate.fix_stages.length > 0) return false;
  if (skipsUpscaleModel(candidate)) return false;
  return (
    candidate.selected_video_model_id === 'frame_by_frame' &&
    (candidate.selected_model_id === '__custom__' ||
      available(catalog.models).some(
        (model) => model.model_id === candidate.selected_model_id && model.architecture === 'HAT',
      ))
  );
}
