import { available, comingSoon } from './comingSoon';
import { REMOVE_STEP, REPAIR_STEP } from './fixRows';
import { translate, type Translator } from './i18n';
import { displayName, optionalStepModel, type PlanStage, servesStep } from './plan';
import { STEPS, type StepDefinition } from './steps';
import type { CatalogModel, ScanChoice, StepStageSelection, UiSettings } from './types';

export type { ScanChoice } from './types';

/** Stored `model_id` when the user picks Standard over a preset-eligible step model. */
export const STANDARD_STEP_MODEL = 'standard';

/** Help tips for optional step-model selectors (docs/design/080-ui.md, W-02). */
export const STEP_MODEL_TIPS = {
  temporal_denoise:
    'Standard compares frames with optical flow and needs no download. A model reads several frames at once and keeps more fine detail.',
  deflicker:
    'Standard evens out brightness from frame to frame. A model also steadies the shimmer that frame-by-frame upscaling leaves in fine detail.',
  repair:
    'Standard finds small specks and hairs by their shape. A model also finds stains and long scratches.',
  text: 'Standard rebuilds each detected line of text from the photo with a sharp resize. A model redraws small lettering.',
  deinterlace:
    'Standard weaves the two fields with motion in mind. A model rebuilds the missing lines and removes more combing on fast motion.',
} as const;

export function stepModelTip(
  step: keyof typeof STEP_MODEL_TIPS,
  tr: Translator = translate,
): string {
  switch (step) {
    case 'temporal_denoise':
      return tr('enhance.stepModel.tip.temporalDenoise');
    case 'deflicker':
      return tr('enhance.stepModel.tip.deflicker');
    case 'repair':
      return tr('enhance.stepModel.tip.repair');
    case 'text':
      return tr('enhance.stepModel.tip.text');
    case 'deinterlace':
      return tr('enhance.stepModel.tip.deinterlace');
  }
}

/**
 * Catalog models serving a step's `model_task`: available models by display name,
 * then coming-soon stand-ins by display name.
 */
export function stepModels(
  step: string,
  models: readonly CatalogModel[],
  steps: readonly StepDefinition[] = STEPS,
): CatalogModel[] {
  const def = steps.find((candidate) => candidate.id === step);
  if (!def?.model_task) return [];
  const task = def.model_task;
  const matching = models.filter((model) => model.purposes.includes(task));
  const byName = (left: CatalogModel, right: CatalogModel) =>
    displayName(left).localeCompare(displayName(right));
  return [...available(matching).sort(byName), ...comingSoon(matching).sort(byName)];
}

/** The catalog default for a step when a model is marked `preset_eligible` for its task. */
export function stepDefaultModel(
  step: string,
  models: readonly CatalogModel[],
  steps: readonly StepDefinition[] = STEPS,
): CatalogModel | undefined {
  return available(stepModels(step, models, steps)).find((model) => model.preset_eligible === true);
}

/**
 * Active model id for an optional-model step, or `''` for Standard.
 * A stored id that is missing or a coming-soon stand-in reads as Standard (`''`)
 * without altering the stored setting until the user chooses.
 */
export function stepModelValue(
  settings: Pick<UiSettings, 'step_stages'>,
  step: string,
  models: readonly CatalogModel[],
  steps: readonly StepDefinition[] = STEPS,
): string {
  const usable = available(stepModels(step, models, steps));
  const stored = (settings.step_stages ?? []).find(
    (selection) => selection.step === step,
  )?.model_id;
  if (stored === STANDARD_STEP_MODEL) return '';
  if (stored) {
    return usable.some((model) => model.model_id === stored) ? stored : '';
  }
  return stepDefaultModel(step, models, steps)?.model_id ?? '';
}

/**
 * Updated `step_stages` after choosing `modelId` (`''` or `'standard'` for Standard)
 * for an optional-model step. Refuses unknown or coming-soon ids.
 */
export function stepModelSelection(
  settings: Pick<UiSettings, 'step_stages'>,
  step: string,
  modelId: string,
  models: readonly CatalogModel[],
  steps: readonly StepDefinition[] = STEPS,
): StepStageSelection[] {
  const existing = (settings.step_stages ?? []).find((selection) => selection.step === step);
  const hasPresetDefault = stepDefaultModel(step, models, steps) !== undefined;
  if (!modelId || modelId === STANDARD_STEP_MODEL) {
    if (hasPresetDefault) {
      const entry: StepStageSelection = existing
        ? { ...existing, model_id: STANDARD_STEP_MODEL }
        : { step, model_id: STANDARD_STEP_MODEL };
      return withStepStage(settings.step_stages, step, entry);
    }
    if (!existing) return [...(settings.step_stages ?? [])];
    const { model_id: dropped, ...rest } = existing;
    void dropped;
    if ((step === 'deflicker' || step === SCAN_STEP) && !rest.params && !rest.mask_path) {
      return withStepStage(settings.step_stages, step, null);
    }
    return withStepStage(settings.step_stages, step, rest);
  }
  const usable = available(stepModels(step, models, steps));
  if (!usable.some((model) => model.model_id === modelId)) {
    return [...(settings.step_stages ?? [])];
  }
  const entry: StepStageSelection = existing
    ? { ...existing, model_id: modelId }
    : { step, model_id: modelId };
  return withStepStage(settings.step_stages, step, entry);
}

/** The registry id of the step the Backgr. row stores. */
export const BACKGROUND_STEP = 'remove_background';

/** Storage key for step parameters remembered across untick/tick cycles. */
export const STEP_PARAMS_KEY = 'localsr.stepParams.v1';

function readStepParamsMap(): Record<string, Record<string, unknown>> {
  if (typeof localStorage === 'undefined') return {};
  try {
    const raw = localStorage.getItem(STEP_PARAMS_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    const result: Record<string, Record<string, unknown>> = {};
    for (const [key, value] of Object.entries(parsed)) {
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        result[key] = value as Record<string, unknown>;
      }
    }
    return result;
  } catch {
    return {};
  }
}

/** Remember a step stage's parameters when unticked so re-ticking restores them. */
export function rememberStepParams(
  step: string,
  params: Record<string, unknown> | undefined,
): void {
  if (!params || Object.keys(params).length === 0) return;
  if (typeof localStorage === 'undefined') return;
  try {
    const map = readStepParamsMap();
    map[step] = { ...params };
    localStorage.setItem(STEP_PARAMS_KEY, JSON.stringify(map));
  } catch {
    /* Defaults still work without storage. */
  }
}

/** Last remembered parameters for `step`, or undefined when none were stored. */
export function recalledStepParams(step: string): Record<string, unknown> | undefined {
  const stored = readStepParamsMap()[step];
  return stored ? { ...stored } : undefined;
}

/** `stages` with the entry of `step` replaced by `entry`, appended, or removed (`null`). */
export function withStepStage(
  stages: readonly StepStageSelection[] | undefined,
  step: string,
  entry: StepStageSelection | null,
): StepStageSelection[] {
  const current = stages ?? [];
  const index = current.findIndex((selection) => selection.step === step);
  if (index < 0) return entry ? [...current, entry] : [...current];
  if (!entry) return current.filter((_, at) => at !== index);
  return current.map((selection, at) => (at === index ? entry : selection));
}

/** The model the Backgr. row chooses: the first catalog model that serves the step. */
export function backgroundModel(models: readonly CatalogModel[]): CatalogModel | undefined {
  const step = STEPS.find((candidate) => candidate.id === BACKGROUND_STEP);
  return step ? available(models).find((model) => servesStep(model, step)) : undefined;
}

/** Whether the background is set to be removed. */
export function backgroundRemoved(settings: Pick<UiSettings, 'step_stages'>): boolean {
  return (settings.step_stages ?? []).some((selection) => selection.step === BACKGROUND_STEP);
}

/** Whether the Backgr. row is drawn: a photo task, the engine feature and a model, or a stored choice. */
export function backgroundRowShown(o: {
  task: UiSettings['task'];
  features: readonly string[];
  model: CatalogModel | undefined;
  removed: boolean;
}): boolean {
  if (o.task !== 'upscale' && o.task !== 'denoise') return false;
  if (o.removed) return true;
  return o.features.includes('image_background_removal') && o.model !== undefined;
}

/** The registry id of the step the Scan row stores. */
export const SCAN_STEP = 'deinterlace';

/** `mode:parity` of the stored step; `auto` is no step at all (the decoder's own behaviour). */

/** The engine lists inverse telecine and the scan check (`video_inverse_telecine`). */
export const SCAN_FILM_FEATURE = 'video_inverse_telecine';

/** Whether a video runs at 29.97 or 30 fps, within 0.1 %: the only rates Film can bring back. */
function isFilmRate(fps: number): boolean {
  return [29.97, 30].some((rate) => fps > 0 && Math.abs(fps / rate - 1) <= 0.001);
}

const SCAN_CHOICES: ReadonlySet<string> = new Set([
  'field:auto',
  'frame:auto',
  'frame:tff',
  'field:tff',
  'frame:bff',
  'field:bff',
  'film:auto',
  'detect:auto',
]);

export function scanChoice(settings: Pick<UiSettings, 'step_stages'>): ScanChoice {
  const stored = (settings.step_stages ?? []).find((selection) => selection.step === SCAN_STEP);
  if (!stored) return 'auto';
  if (!stored.params?.mode && !stored.params?.parity) return 'auto';
  const stored_mode = stored.params?.mode;
  const mode =
    stored_mode === 'field' || stored_mode === 'film' || stored_mode === 'detect'
      ? stored_mode
      : 'frame';
  const parity = stored.params?.parity;
  const choice = `${mode}:${parity === 'tff' || parity === 'bff' ? parity : 'auto'}`;
  return SCAN_CHOICES.has(choice) ? (choice as ScanChoice) : 'auto';
}

/** The entry to store: both parameters are written, as the registry lists them. */
export function scanStage(choice: ScanChoice): StepStageSelection | null {
  if (choice === 'auto') return null;
  const [mode, parity] = choice.split(':');
  return { step: SCAN_STEP, params: { mode, parity } };
}

/** False only for parity auto on a file that says progressive (video_pipeline.py:360-362). */
export function scanApplies(choice: ScanChoice, fieldOrder: string | undefined): boolean {
  if (choice === 'auto') return false;
  // Film and the scan check run whatever the file says.
  if (choice === 'film:auto' || choice === 'detect:auto') return true;
  return !(choice.endsWith(':auto') && fieldOrder === 'progressive');
}

/** True when this clip will be deinterlaced: explicit `scanApplies`, or Automatic on an interlaced clip. */
export function deinterlaceApplies(choice: ScanChoice, fieldOrder: string | undefined): boolean {
  return (
    scanApplies(choice, fieldOrder) ||
    (choice === 'auto' && (fieldOrder === 'tff' || fieldOrder === 'bff'))
  );
}

/**
 * The rate after Scan: twice `fps` for a `field` choice that applies, four fifths of it for
 * Film (23.976 for 29.97), else `fps`. What Find out when it starts finds is known after the job.
 */
export function scanRate(choice: ScanChoice, fieldOrder: string | undefined, fps: number): number {
  if (choice === 'film:auto') return (fps * 4) / 5;
  return choice.startsWith('field:') && scanApplies(choice, fieldOrder) ? fps * 2 : fps;
}

/** Whether the Scan row is drawn: the file says interlaced or says nothing, or a choice is stored. */
export function scanRowShown(o: {
  task: UiSettings['task'];
  usingTemporalVideo: boolean;
  features: readonly string[];
  fieldOrder: string | undefined;
  choice: ScanChoice;
}): boolean {
  if (o.task !== 'video' || o.usingTemporalVideo) return false;
  if (o.choice !== 'auto') return true;
  return (
    o.features.includes('video_deinterlace') &&
    (o.fieldOrder === 'tff' || o.fieldOrder === 'bff' || o.fieldOrder === 'unknown')
  );
}

/** At most three decimals, no trailing zeros: `25`, `59.94`. */
export function formatRate(fps: number): string {
  return String(Number(fps.toFixed(3)));
}

/** The plan line's name of the step; without a known rate a doubled rate reads `2×`. */
export function deinterlaceName(
  choice: ScanChoice,
  fps: number | undefined,
  tr: Translator = translate,
): string {
  if (choice === 'film:auto') return tr('enhance.stepRows.inverseTelecine');
  if (!choice.startsWith('field:')) return tr('modelCatalog.step.deinterlace');
  return fps && fps > 0
    ? tr('enhance.stepRows.deinterlaceToFps', { fps: formatRate(fps * 2) })
    : tr('enhance.stepRows.deinterlace2x');
}

export interface ScanOption {
  value: ScanChoice;
  label: string;
  group: '' | 'hand';
}

export function scanOptions(
  fieldOrder: string | undefined,
  fps: number,
  choice: ScanChoice,
  features: readonly string[] = [],
  tr: Translator = translate,
): ScanOption[] {
  const known = fps > 0;
  const at = (rate: number) => (known ? ` · ${formatRate(rate)} fps` : '');
  const options: ScanOption[] = [
    {
      value: 'auto',
      label:
        fieldOrder === 'tff' || fieldOrder === 'bff'
          ? tr('enhance.stepRows.scan.autoInterlaced')
          : tr('settings.general.previewPatch.auto'),
      group: '',
    },
    {
      value: 'field:auto',
      label:
        fieldOrder === 'progressive' || !known
          ? tr('enhance.stepRows.scan.doubleRate')
          : tr('enhance.stepRows.scan.doubleRateFps', { fps: formatRate(fps * 2) }),
      group: '',
    },
  ];
  // Film puts the frames of cinema material back together; it needs 29.97 or 30 fps. A stored
  // choice stays listed whatever the engine and the file say.
  const listed = features.includes(SCAN_FILM_FEATURE);
  if ((listed && isFilmRate(fps)) || choice === 'film:auto') {
    options.push({
      value: 'film:auto',
      label: isFilmRate(fps)
        ? tr('enhance.stepRows.scan.filmFps', { fps: formatRate((fps * 4) / 5) })
        : tr('enhance.stepRows.scan.film'),
      group: '',
    });
  }
  if (listed || choice === 'detect:auto') {
    options.push({ value: 'detect:auto', label: tr('enhance.stepRows.scan.findOut'), group: '' });
  }
  for (const [parity, name] of [
    ['tff', tr('enhance.stepRows.scan.topFieldFirst')],
    ['bff', tr('enhance.stepRows.scan.bottomFieldFirst')],
  ] as const) {
    options.push(
      { value: `frame:${parity}`, label: `${name}${at(fps)}`, group: 'hand' },
      {
        value: `field:${parity}`,
        label: known
          ? `${name}${at(fps * 2)}`
          : tr('enhance.stepRows.scan.parityDoubleRate', { name }),
        group: 'hand',
      },
    );
  }
  if (choice === 'frame:auto') {
    options.push({
      value: choice,
      label: `${tr('modelCatalog.step.deinterlace')}${at(fps)}`,
      group: '',
    });
  }
  return options;
}

/**
 * The model Dust & scratches fills wider marks with (MI-GAN): the catalog model that serves the
 * step, when the engine lists `image_repair_model`. Undefined for an older engine or catalog:
 * the row and its copy are then what they were before the model.
 */
export function repairModel(
  models: readonly CatalogModel[],
  features: readonly string[],
): CatalogModel | undefined {
  const step = STEPS.find((candidate) => candidate.id === REPAIR_STEP);
  return step ? optionalStepModel(models, step, features) : undefined;
}

/** The model the GAN fill of Remove objects uses (MI-GAN), when the engine lists it. */
export function removeFillModel(
  models: readonly CatalogModel[],
  features: readonly string[],
): CatalogModel | undefined {
  const step = STEPS.find((candidate) => candidate.id === REMOVE_STEP);
  return step ? optionalStepModel(models, step, features) : undefined;
}

/**
 * The plan row that asks for the Dust & scratches model when the open photo has no marks but
 * another photo of the start has: the plan lists the step only for the open photo, and the
 * download is asked once for every painted photo. Undefined when it is not needed.
 */
export function startRepairStage(
  o: {
    model: CatalogModel | undefined;
    ticked: boolean;
    /** A photo that Start would send has marks. */
    startMarked: boolean;
    plan: readonly PlanStage[];
  },
  tr: Translator = translate,
): PlanStage | undefined {
  const { model } = o;
  if (!model || model.installed || !o.ticked || !o.startMarked) return undefined;
  if (o.plan.some((stage) => stage.kind === REPAIR_STEP)) return undefined;
  return {
    kind: 'repair',
    role: 'step',
    remembered: false,
    label: tr('modelCatalog.step.repair'),
    model,
    installed: false,
    canDownload: model.automated_download_allowed,
    needsFile: !model.automated_download_allowed,
    sizeBytes: model.size_bytes,
  };
}

/** The engine lists image sequences as video input (`video_sequence_input`). */
export const SEQUENCE_INPUT_FEATURE = 'video_sequence_input';

const SEQUENCE_RATES = [23.976, 24, 25, 29.97, 30, 50, 59.94, 60];

export interface SequenceRateOption {
  /** The rate to set, or null for the sequence's own. */
  value: number | null;
  label: string;
}

/**
 * The Source rate list of an image sequence: its own rate (the probe's `fps`), the usual rates,
 * and a stored rate that is not one of them, listed as itself in its place.
 */
export function sequenceRateOptions(
  fps: number,
  override: number | null | undefined,
  tr: Translator = translate,
): SequenceRateOption[] {
  const stored = override != null && override > 0 ? override : null;
  const near = (rate: number, other: number) => Math.abs(rate - other) < 0.0005;
  const rates = [...SEQUENCE_RATES];
  if (stored !== null && !rates.some((rate) => near(rate, stored))) {
    rates.push(stored);
    rates.sort((left, right) => left - right);
  }
  return [
    {
      value: null,
      label:
        stored === null && fps > 0
          ? tr('enhance.stepRows.sequence.fromSequenceFps', { fps: formatRate(fps) })
          : tr('enhance.stepRows.sequence.fromSequence'),
    },
    ...rates.map((rate) => ({ value: rate, label: `${formatRate(rate)} fps` })),
  ];
}
