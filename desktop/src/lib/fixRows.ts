import { available } from './comingSoon';
import { customModels } from './customModels';
import { fitsFix } from './fixStages';
import { formatBytes } from './format';
import { formatNumber, translate, type Translator } from './i18n';
import { displayName, fitFor, servesStep, type Fit, type PlanStage } from './plan';
import { PHASES, STEPS, type FixStageKind, type StepDefinition } from './steps';
import type {
  CatalogModel,
  ContentKind,
  DeviceInfo,
  ModelDownloadStatus,
  RemoveGenerativeLimit,
  StepStageSelection,
  UiSettings,
} from './types';

export interface RowChoice {
  /** The parameter it writes and the radiogroup's accessible name. */
  param: 'strength' | 'smoothing';
  name: 'Strength' | 'Smoothing';
  options: readonly { value: number | string; label: string; title: string }[];
  /** The value of an entry that does not name the parameter. */
  fallback: number | string;
}

/**
 * A row whose value is an amount: its popover shows a slider. Percent on screen; `perUnit` is
 * how many percent one stored unit is: 100 for a stored 0..1 (Low light), 1 for a stored 0..100
 * (Temporal denoise).
 */
export interface RowAmount {
  param: string;
  name: 'Strength';
  min: number;
  max: number;
  step: number;
  fallback: number;
  perUnit: 1 | 100;
}

export interface FixRow {
  id: string;
  /** `step_stage`: an entry of `settings.step_stages`. */
  source: 'fix_stage' | 'setting' | 'step_stage';
  label: string;
  title: string;
  tip?: string;
  tag: '' | 'Labs';
  common: boolean;
  /** The row's value is this choice; its popover shows it as segments. */
  choice?: RowChoice;
  /** The row's value opens painting in the viewer, not a popover. */
  paints?: boolean;
  /** The row's value is this amount; its popover shows a slider. */
  amount?: RowAmount;
  /** The row's value is its model; its popover chooses among the model's sizes. */
  sizes?: true;
}

export const STRENGTH_FEATURE = 'fix_strength';
export const STRENGTH_STOPS = [
  { value: 0.4, label: 'Light', title: '40 % of the fix' },
  { value: 0.7, label: 'Medium', title: '70 % of the fix' },
  { value: 1, label: 'Full', title: 'The whole fix' },
] as const;

/** The entry's strength: its `params.strength` when that is a number from 0 to 1, else 1. */
export function strengthOf(entry: { params?: Record<string, unknown> } | undefined): number {
  const value = entry?.params?.strength;
  return typeof value === 'number' && value >= 0 && value <= 1 ? value : 1;
}

/** The entry with that strength. At 1 the key goes, and `params` with it when it is empty. */
export function withStrength<T extends { params?: Record<string, unknown> }>(
  entry: T,
  value: number,
): T {
  const { params, ...rest } = entry;
  const next: Record<string, unknown> = { ...params };
  delete next.strength;
  if (value < 1) next.strength = value;
  return (Object.keys(next).length > 0 ? { ...rest, params: next } : rest) as T;
}

/** `Light`, `Medium`, `Full`; `55%` for an amount more than 0.005 from every stop. */
export function strengthLabel(value: number): string {
  const stop = STRENGTH_STOPS.find((entry) => Math.abs(entry.value - value) <= 0.005);
  return stop ? stop.label : `${Math.round(value * 100)}%`;
}

export const BLUR_AMOUNT_PARAM = 'amount';
export const BLUR_AMOUNT_DEFAULT = 0.5;

/** Whether a catalog fix model takes a continuous `amount` parameter (e.g. AstroDeconv). */
export function takesAmount(model: Pick<CatalogModel, 'parameters'> | undefined): boolean {
  return Boolean(model?.parameters?.includes(BLUR_AMOUNT_PARAM));
}

/** The entry's continuous amount (0 to 1, default 0.5). */
export function amountOf(entry: { params?: Record<string, unknown> } | undefined): number {
  const value = entry?.params?.[BLUR_AMOUNT_PARAM];
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1
    ? value
    : BLUR_AMOUNT_DEFAULT;
}

/** The entry with `params.amount` set to a clamped 0..1 value. */
export function withAmount<T extends { params?: Record<string, unknown> }>(
  entry: T,
  value: number,
): T {
  const clamped = Math.min(1, Math.max(0, Math.round(value * 100) / 100));
  return { ...entry, params: { ...entry.params, [BLUR_AMOUNT_PARAM]: clamped } };
}

/** `50%`. */
export function amountLabel(value: number): string {
  return `${Math.round(value * 100)}%`;
}

/** The step declares `strength` (steps.json). */
export function takesStrength(stepId: string, steps: readonly StepDefinition[] = STEPS): boolean {
  return Boolean(
    steps.find((step) => step.id === stepId)?.parameters.some((param) => param.name === 'strength'),
  );
}

/** The row's choice is on show: the engine lists it, or the entry already stores a strength. */
export function choiceShown(
  row: FixRow,
  features: readonly string[],
  entry: { params?: Record<string, unknown> } | undefined,
): boolean {
  return Boolean(row.choice) && (features.includes(STRENGTH_FEATURE) || strengthOf(entry) < 1);
}

/** Steps whose Fix row is ticked by an entry in `settings.step_stages`. */
export const STEP_ROWS = new Set<string>([
  'stabilise',
  'raw_denoise',
  'remove',
  'repair',
  'dereflect',
  'lowlight',
  'temporal_denoise',
  'analog_cleanup',
]);

export const TEMPORAL_STEP = 'temporal_denoise';
export const TEMPORAL_FEATURE = 'video_temporal_denoise';
export const TEMPORAL_DEFAULT = 75;
export const ANALOG_CLEANUP_STEP = 'analog_cleanup';
export const ANALOG_CLEANUP_DEFAULT = 0.7;

/** Fallback definition used when `steps.json` does not yet declare `analog_cleanup` (W-06). */
export const ANALOG_CLEANUP_DEF: StepDefinition = {
  id: ANALOG_CLEANUP_STEP,
  media: ['video'],
  phase: 'cleanup',
  order: 8,
  needs_model: true,
  supports_mask: false,
  requires_mask: false,
  stage_kind: null,
  role: null,
  fix_kind: null,
  is_fix_stage: false,
  fix_chip_order: null,
  in_image_pipeline: true,
  in_recipe_stages: false,
  label: 'VHS clean-up',
  row_label: 'VHS clean-up',
  short_name: 'VHS clean-up',
  stage_label: 'Cleaning tape noise',
  required_feature: null,
  dev_only: false,
  model_task: ANALOG_CLEANUP_STEP,
  output_alpha: false,
  parameters: [
    {
      name: 'strength',
      kind: 'number',
      default: ANALOG_CLEANUP_DEFAULT,
      minimum: 0,
      maximum: 1,
      choices: [],
      int_choices: [],
      ui_minimum: null,
      ui_maximum: null,
      ui_default: null,
      nullable: false,
      required: false,
    },
  ],
};

/** The available catalog model serving `analog_cleanup` (VHS clean-up), if any. */
export function analogCleanupModel(models: readonly CatalogModel[]): CatalogModel | undefined {
  return available(models).find((model) => model.purposes.includes(ANALOG_CLEANUP_STEP));
}

export const STABILISE_STEP = 'stabilise';
export const REPAIR_STEP = 'repair';
export const REMOVE_STEP = 'remove';
export const REMOVE_FEATURE = 'image_remove_objects';
export const LOWLIGHT_STEP = 'lowlight';
export const LOWLIGHT_FEATURE = 'image_lowlight';
export const LOWLIGHT_PARAM = 'lowlight_strength';
export const LOWLIGHT_DEFAULT = 0.5;
export const RAW_DENOISE_STEP = 'raw_denoise';
/**
 * The Bayer model RAW denoise ticks at Quick and at Best (TreeNet, RawForge's ShadowWeightedL1).
 * The engine takes TreeNet X-Trans from the same folder for Fujifilm X-Trans files.
 */
export const RAW_DENOISE_MODEL = 'rawdenoise_treenet';

/** The catalog model RAW denoise's row ticks: TreeNet, when the catalog has it. */
export function rawDenoiseModel(models: readonly CatalogModel[]): CatalogModel | undefined {
  return available(models).find((model) => model.model_id === RAW_DENOISE_MODEL);
}

/** The catalog model that serves the Low light step (purpose `lowlight`). */
export function lowLightModel(models: readonly CatalogModel[]): CatalogModel | undefined {
  const step = STEPS.find((candidate) => candidate.id === LOWLIGHT_STEP);
  return step ? available(models).find((model) => servesStep(model, step)) : undefined;
}

/** The entry's strength: `params.lowlight_strength` when that is a number from 0 to 1, else 0.5. */
export function lowLightStrength(entry: { params?: Record<string, unknown> } | undefined): number {
  const value = entry?.params?.[LOWLIGHT_PARAM];
  return typeof value === 'number' && value >= 0 && value <= 1 ? value : LOWLIGHT_DEFAULT;
}

/** The entry to store; the model and the parameter are always written. */
export function lowLightStage(model: CatalogModel, strength: number): StepStageSelection {
  return {
    step: LOWLIGHT_STEP,
    model_id: model.model_id,
    params: { [LOWLIGHT_PARAM]: strength },
  };
}

/** `50%`. */
export function lowLightPercent(strength: number): string {
  return `${Math.round(strength * 100)}%`;
}

/** `Low light`, or `Low light (80%)` when the strength is more than 0.005 from 0.5. */
export function lowLightName(strength: number): string {
  return Math.abs(strength - LOWLIGHT_DEFAULT) > 0.005
    ? `Low light (${lowLightPercent(strength)})`
    : 'Low light';
}

/** Device ids whose runs put HVI-CIDNet on the CPU (`model_device` in lowlight.py). */
const LOWLIGHT_CPU_ROUTES = ['directml:', 'openvino:', 'qnn'];

/**
 * The CPU peak for the lighter Low light analysis (1.333 MP × 3.67 GB/MP, measured 2026-11-29).
 * Matches `CPU_LIGHT_PEAK_BYTES` in `lowlight.py`.
 */
export const LOWLIGHT_CPU_PEAK_BYTES = 3.67e9 * 1.333;

/**
 * The system memory Low light needs on the CPU. Its model peaked at about 3.67 GB per analysed
 * megapixel there (measured 2026-11-29); the lighter analysis (1333 × 1000 pixels) then takes
 * 4.9 GB, and the engine gives the step half the system memory (`CPU_MEMORY_SHARE` in
 * lowlight.py): about 10 GB. Kept on Windows pending a measured 8 GB Windows CPU run.
 */
export const LOWLIGHT_CPU_MEMORY = LOWLIGHT_CPU_PEAK_BYTES / 0.5;

/** Lighter-analysis GPU peak (4.5 GiB) and discrete CUDA/ROCm headroom (90 %; `lowlight.py`). */
export const LOWLIGHT_LIGHT_GPU_BYTES = 4.5 * 1024 ** 3;
export const LOWLIGHT_GPU_HEADROOM = 0.9;
/** Discrete CUDA/ROCm floor: 4.5 GiB / 0.90 = 5.0 GiB (6 GB cards run lighter analysis). */
export const LOWLIGHT_DISCRETE_GPU_MEMORY = LOWLIGHT_LIGHT_GPU_BYTES / LOWLIGHT_GPU_HEADROOM;
/** Analysis budget above which Low light uses full 1600×1200 analysis (`FULL_ANALYSIS_BUDGET`). */
export const LOWLIGHT_FULL_ANALYSIS_BUDGET = 7e9;

export const LOWLIGHT_LIGHTER_LABEL = 'Low light · lighter analysis';
export const LOWLIGHT_LIGHTER_DETAIL = 'Checks a smaller copy and applies the result at full size.';

/** A Mac reports about two thirds of its memory to its GPU: the catalog need is a 16 GB Mac. */
const LOWLIGHT_MAC_MEMORY = '16 GB';

function isDiscreteCudaOrRocm(device: DeviceInfo | undefined): boolean {
  return device?.type === 'cuda' || device?.type === 'rocm';
}

/**
 * The device Low light runs on for the run's device: the CPU entry for a DirectML, OpenVINO or
 * NPU device, which runs the model there; the device itself otherwise.
 */
export function lowLightDevice(
  device: DeviceInfo | undefined,
  devices: readonly DeviceInfo[],
): DeviceInfo | undefined {
  if (!device || !LOWLIGHT_CPU_ROUTES.some((route) => device.id.startsWith(route))) return device;
  return devices.find((entry) => entry.type === 'cpu');
}

/**
 * Whether Low light uses the lighter analysis (`SMALL_ANALYSIS_PIXELS`) on `device`, matching
 * `lowlight.py:analysis_budget` and `pixels_for`.
 */
export function lowLightUsesLighterAnalysis(
  device: DeviceInfo | undefined,
  safeMemory = false,
): boolean {
  if (!device?.total_memory) return false;
  let budget: number;
  if (device.type === 'cpu') {
    budget = device.total_memory * 0.5;
  } else if (device.type === 'mps') {
    budget = device.total_memory * (safeMemory ? 0.52 : 0.62);
  } else if (device.type === 'cuda' || device.type === 'rocm' || device.type === 'xpu') {
    budget = device.total_memory * (safeMemory ? 0.8 : LOWLIGHT_GPU_HEADROOM);
  } else {
    budget = device.total_memory;
  }
  return budget < LOWLIGHT_FULL_ANALYSIS_BUDGET;
}

/**
 * How Low light fits the device it runs on (`lowLightDevice`), matching `lowlight.py:plan_lowlight`:
 * - CPU (and DirectML/OpenVINO/QNN routed to CPU): total >= `LOWLIGHT_CPU_MEMORY` and free >= `LOWLIGHT_CPU_PEAK_BYTES`.
 * - Discrete CUDA/ROCm: total and free >= `LOWLIGHT_DISCRETE_GPU_MEMORY` (5 GiB, so 6 GB cards run lighter analysis).
 * - Apple Silicon (`mps`): catalog need (`vram_estimate_mb = 7450`, keeping 8 GB Macs blocked) and free >= 4.5 GiB.
 * - Intel XPU / other GPUs: catalog need (`fitFor`), never `heavy`.
 */
export function lowLightFit(model: CatalogModel | undefined, device: DeviceInfo | undefined): Fit {
  if (!model || !device?.total_memory) return 'unknown';
  if (device.type === 'cpu') {
    if (device.total_memory < LOWLIGHT_CPU_MEMORY) return 'too_heavy';
    if (
      device.free_memory &&
      device.free_memory > 0 &&
      device.free_memory < LOWLIGHT_CPU_PEAK_BYTES
    ) {
      return 'too_heavy';
    }
    return 'runs';
  }
  if (isDiscreteCudaOrRocm(device)) {
    if (device.total_memory < LOWLIGHT_DISCRETE_GPU_MEMORY) return 'too_heavy';
    if (
      device.free_memory &&
      device.free_memory > 0 &&
      device.free_memory < LOWLIGHT_DISCRETE_GPU_MEMORY
    ) {
      return 'too_heavy';
    }
    return 'runs';
  }
  const fit = fitFor(model, device);
  if (fit === 'too_heavy') return 'too_heavy';
  if (
    device.type === 'mps' &&
    device.free_memory &&
    device.free_memory > 0 &&
    device.free_memory < LOWLIGHT_LIGHT_GPU_BYTES
  ) {
    return 'too_heavy';
  }
  return fit === 'heavy' ? 'runs' : fit;
}

/** False only when Low light is too heavy for the device it runs on (`lowLightFit`). */
export function lowLightFits(
  model: CatalogModel | undefined,
  device: DeviceInfo | undefined,
): boolean {
  return lowLightFit(model, device) !== 'too_heavy';
}

/** Whether the model is Low light's (its catalog `purposes` name the step's task). */
export function isLowLightModel(model: Pick<CatalogModel, 'purposes'>): boolean {
  return model.purposes.includes(LOWLIGHT_STEP);
}

/**
 * The fit the Plan sheet and the library mark a model with: `lowLightFit` on the device it runs
 * on for Low light's model (never `heavy`), `fitFor` for every other model.
 */
export function shownFit(
  model: CatalogModel,
  device: DeviceInfo | undefined,
  devices: readonly DeviceInfo[],
): Fit {
  return isLowLightModel(model)
    ? lowLightFit(model, lowLightDevice(device, devices))
    : fitFor(model, device);
}

/**
 * Where Low light cannot run and what it needs there, for the row's title and the Fix tip:
 * `this Mac` and `16 GB of memory` on a Mac; on the CPU `about 10 GB of memory`; on discrete
 * CUDA/ROCm `6 GB of graphics memory`; on another GPU (such as XPU) the catalog's need,
 * `about 7.8 GB of graphics memory`. ``device`` is the device it runs on.
 */
export function lowLightNeed(
  model: CatalogModel | undefined,
  device: DeviceInfo | undefined,
): { where: string; need: string } {
  if (device?.type === 'mps')
    return { where: 'this Mac', need: `${LOWLIGHT_MAC_MEMORY} of memory` };
  if (device?.type === 'cpu') {
    return {
      where: 'this device',
      need: `about ${Math.round(LOWLIGHT_CPU_MEMORY / 1e9)} GB of memory`,
    };
  }
  if (isDiscreteCudaOrRocm(device)) {
    return {
      where: 'this device',
      need: '6 GB of graphics memory',
    };
  }
  return {
    where: 'this device',
    need: model?.vram_estimate_mb
      ? `about ${formatBytes(model.vram_estimate_mb * 1024 * 1024)} of graphics memory`
      : 'more graphics memory',
  };
}

/** Refusal wording with next action when Low light cannot run on `device` (SPEC §10). */
export function lowLightBlockedReason(device: DeviceInfo | undefined): string {
  if (device?.type === 'mps') {
    return `Low light needs ${LOWLIGHT_MAC_MEMORY} of memory on this Mac. Continue without Low light.`;
  }
  if (device?.type === 'cpu') {
    return 'Low light needs more RAM. Continue without Low light.';
  }
  return 'Low light needs more GPU memory. Continue without Low light.';
}

/** Whether at least one available catalog model for `fix` fits `device` (never `too_heavy`). */
export function fixRowFits(
  fix: FixStageKind,
  models: readonly CatalogModel[],
  device: DeviceInfo | undefined,
): boolean {
  if (!device?.total_memory) return true;
  const candidates = available(models).filter((model) => fitsFix(model, fix));
  if (candidates.length === 0) return true;
  return candidates.some((model) => fitFor(model, device) !== 'too_heavy');
}

/** Refusal copy with next action when no model for `fix` fits `device` (SPEC §11). */
export function fixRowBlockedReason(fix: FixStageKind, device: DeviceInfo | undefined): string {
  const memoryKind = device?.type === 'cpu' || device?.type === 'mps' ? 'memory' : 'GPU memory';
  switch (fix) {
    case 'jpeg':
      return `Fix JPEG needs more ${memoryKind}. Continue without Fix JPEG.`;
    case 'noise':
      return `Fix noise needs more ${memoryKind}. Continue without Fix noise.`;
    case 'blur':
      return `Fix blur needs more ${memoryKind}. Continue without Fix blur.`;
    case 'colour':
      return `Colour needs more ${memoryKind}. Continue without Colour.`;
  }
}
export type Smoothing = 'light' | 'medium' | 'strong';

/** The crop is the engine's (`SMOOTHING` levels in stabilise.py): a fraction of each edge. */
export const SMOOTHING_STOPS = [
  {
    value: 'light',
    label: 'Light',
    title: "Evens out the camera's path over half a second · cuts 3 % off each edge",
    crop: 0.03,
  },
  {
    value: 'medium',
    label: 'Medium',
    title: "Evens out the camera's path over one second · cuts 5 % off each edge",
    crop: 0.05,
  },
  {
    value: 'strong',
    label: 'Strong',
    title: "Evens out the camera's path over two seconds · cuts 8 % off each edge",
    crop: 0.08,
  },
] as const;

/** The entry's smoothing; an entry that names none (or an unknown one) reads as Medium. */
export function smoothingOf(entry: { params?: Record<string, unknown> } | undefined): Smoothing {
  const value = entry?.params?.smoothing;
  return value === 'light' || value === 'strong' ? value : 'medium';
}

export function smoothingStop(smoothing: Smoothing): (typeof SMOOTHING_STOPS)[number] {
  return SMOOTHING_STOPS.find((stop) => stop.value === smoothing) ?? SMOOTHING_STOPS[1];
}

/** `Medium · cuts 5 % off each edge`: the Plan sheet's note for the step. */
export function smoothingNote(smoothing: Smoothing): string {
  const stop = smoothingStop(smoothing);
  return `${stop.label} · ${stop.title.split(' · ')[1]}`;
}

/** What the Dust & scratches row knows of the queue: the open photo's marks and how many are painted. */
export interface MediaFacts {
  marks: number;
  marked: number;
  photos: number;
  /** A photo is open in the viewer. */
  open: boolean;
}

/** The value of a ticked Dust & scratches row: `Nothing to fix`, `1 mark`, `3 marks`. */
export function marksValue(marks: number): string {
  return marks > 0 ? `${marks} ${marks === 1 ? 'mark' : 'marks'}` : 'Nothing to fix';
}

/** The value's `title`; with several photos it adds how many have marks. */
export function marksTitle(facts: MediaFacts): string {
  const own =
    facts.marks > 0
      ? `${marksValue(facts.marks)} on this photo. Click to change them.`
      : 'Paint over the marks on this photo';
  if (facts.photos < 2) return own;
  const queue = `${facts.marked} of ${facts.photos} photos ${facts.marked === 1 ? 'has' : 'have'} marks.`;
  return facts.marks > 0 ? `${own} ${queue}` : `${own}. ${queue}`;
}

/** The value of a ticked Remove objects row: `Paint…`, `1 area`, `3 areas`. */
export function areasValue(areas: number): string {
  return areas > 0 ? `${areas} ${areas === 1 ? 'area' : 'areas'}` : 'Paint…';
}

/** The value's `title`; with several photos it adds how many have areas. */
export function areasTitle(facts: MediaFacts): string {
  const own =
    facts.marks > 0
      ? `${areasValue(facts.marks)} on this photo. Click to change them.`
      : 'Paint over what should go';
  if (facts.photos < 2) return own;
  const queue = `${facts.marked} of ${facts.photos} photos ${facts.marked === 1 ? 'has' : 'have'} areas.`;
  return facts.marks > 0 ? `${own} ${queue}` : `${own}. ${queue}`;
}

/** The steps a photo has paint for, as the plan lists them (`masked_steps`). */
export function paintedSteps(media: { repair_marks?: number; remove_marks?: number }): string[] {
  return [
    ...((media.repair_marks ?? 0) > 0 ? [REPAIR_STEP] : []),
    ...((media.remove_marks ?? 0) > 0 ? [REMOVE_STEP] : []),
  ];
}

export type RemoveMethod = 'auto' | 'classic' | 'gan' | 'generative';

/** How a painted place is filled (the `remove_method` of the step), with the bar's wording. */
export const REMOVE_METHODS: readonly { value: RemoveMethod; label: string; title: string }[] = [
  {
    value: 'auto',
    label: 'Automatic',
    title: 'Thin objects from the photo itself, thicker ones with a model',
  },
  {
    value: 'classic',
    label: 'Classic',
    title:
      'From the photo itself, at full resolution. Best for cables and small things on even ground.',
  },
  {
    value: 'gan',
    label: 'MI-GAN',
    title: 'A small model continues the surroundings into the gap.',
  },
  {
    value: 'generative',
    label: 'Generative',
    title: 'A large model redraws the place. Slow, and the result can differ each time.',
  },
];

export function removeMethods(
  tr: Translator = translate,
): readonly { value: RemoveMethod; label: string; title: string }[] {
  return [
    {
      value: 'auto',
      label: tr('settings.general.previewPatch.auto'),
      title: tr('paint.removeFill.method.autoTitle'),
    },
    {
      value: 'classic',
      label: tr('paint.removeFill.method.classic'),
      title: tr('paint.removeFill.method.classicTitle'),
    },
    {
      value: 'gan',
      label: 'MI-GAN',
      title: tr('paint.removeFill.method.ganTitle'),
    },
    {
      value: 'generative',
      label: tr('paint.removeFill.method.generative'),
      title: tr('paint.removeFill.method.generativeTitle'),
    },
  ];
}

/** The stored method, `auto` when the entry names none or an unknown one. */
export function removeMethodOf(
  entry: { params?: Record<string, unknown> } | undefined,
): RemoveMethod {
  const value = entry?.params?.remove_method;
  return REMOVE_METHODS.some((method) => method.value === value) ? (value as RemoveMethod) : 'auto';
}

export const REMOVE_MODEL_FEATURE = `${REMOVE_FEATURE}_model`;
export const REMOVE_GENERATIVE_FEATURE = `${REMOVE_FEATURE}_generative`;
/** Default maximum connected painted share for Generative fill (matches `repair_mask.rs`). */
export const REMOVE_GENERATIVE_LIMIT = 0.15;

/** Whole-number percentage for the painted share, rounded up. */
export function generativeSharePercent(share: number): number {
  return Math.ceil(share * 100 - 1e-9);
}

/** Whole-number percentage for the Generative limit, rounded down. */
export function generativeLimitPercent(limit: number): number {
  return Math.floor(limit * 100 + 1e-9);
}

/** Tooltip and Start block title when one painted object exceeds the Generative fill limit. */
export function generativeTooLargeTitle(
  over: RemoveGenerativeLimit,
  tr: Translator = translate,
): string {
  const share = formatNumber(generativeSharePercent(over.share), { useGrouping: false });
  const limit = formatNumber(generativeLimitPercent(over.limit), { useGrouping: false });
  return tr('paint.removeFill.generativeTooLarge', { share, limit, model: 'MI-GAN' });
}

/** Why a fill method cannot be chosen, or ''. */
export function fillBlock(
  method: RemoveMethod,
  context: {
    features: readonly string[];
    /** The catalog model of the GAN fill (MI-GAN). */
    ganModel: CatalogModel | undefined;
    /** A generative fill model of the library is installed. */
    generativeInstalled: boolean;
    /** Set when the open photo's largest painted object exceeds the Generative limit (C12). */
    generativeTooLarge?: RemoveGenerativeLimit | null;
  },
): string {
  if (method === 'gan') {
    return context.features.includes(REMOVE_MODEL_FEATURE) && context.ganModel
      ? ''
      : 'Not available in this engine.';
  }
  if (method === 'generative') {
    if (!context.features.includes(REMOVE_GENERATIVE_FEATURE))
      return 'Not available in this engine.';
    if (!context.generativeInstalled) return 'Needs a fill model from the library.';
    return context.generativeTooLarge ? generativeTooLargeTitle(context.generativeTooLarge) : '';
  }
  return '';
}

export const AUDIO_STEP = 'audio_denoise';

export const SETTING_ROWS: Record<string, keyof UiSettings> = {
  deflicker: 'deflicker',
  [AUDIO_STEP]: 'video_clean_audio',
};

export const LABS_ROWS = new Set<string>(['deflicker', 'dereflect', 'lowlight', 'raw_denoise']);

const COMMON_ROWS = new Set<string>([
  'blur',
  'jpeg',
  'noise',
  'deflicker',
  'audio_denoise',
  'stabilise',
  'repair',
  'dereflect',
  'lowlight',
]);

interface RowCopy {
  label: string;
  title: string;
  tip: string;
}

function copyForRow(
  step: StepDefinition,
  media: 'image' | 'video',
  modelled: boolean,
  content: ContentKind = 'photo',
): RowCopy {
  switch (step.id) {
    case 'blur':
      if (content === 'astro') {
        return {
          label: 'Blur',
          title: 'Sharpens stars and fine detail blurred by the air and by tracking.',
          tip: 'Takes out the blur of the atmosphere and of tracking errors, so stars get smaller and rounder. High amounts can ring around bright stars.',
        };
      }
      return {
        label: 'Blur',
        title:
          'Reduces straight motion blur. For soft photos or mild defocus, use Natural sharpen.',
        tip: 'Reduces straight camera motion blur at the original size before enlarging. For soft photos, mild defocus, or mild hand shake, Natural sharpen works better; avoid Blur on sharp photos.',
      };
    case 'jpeg':
      return media === 'video'
        ? {
            label: 'Compression',
            title: 'Removes blocks and ringing left by video compression.',
            tip: 'Cleans blockiness and edge ringing from heavy video compression at the original size before enlarging, and Light or Medium keeps more fine texture.',
          }
        : {
            label: 'JPEG artifacts',
            title: 'Removes blocks and ringing left by JPEG compression.',
            tip: 'Cleans 8×8 blocks and edge ringing from JPEG compression at the original size before enlarging, and Light or Medium keeps more fine texture.',
          };
    case 'noise':
      if (content === 'astro') {
        return {
          label: 'Noise',
          title: 'Removes the grain of a stacked picture and keeps faint stars.',
          tip: 'Removes sensor noise and grain at the original size before enlarging. Medium keeps fine texture on light and moderate noise; use Full for heavy noise.',
        };
      }
      return {
        label: 'Noise',
        title: 'Removes grain and sensor noise.',
        tip: 'Removes sensor noise and grain at the original size before enlarging. Medium keeps fine texture on light and moderate noise; use Full for heavy noise.',
      };
    case 'colour':
      return {
        label: 'Colour',
        title: `Adds colour to black-and-white ${media === 'video' ? 'videos' : 'photos'}`,
        tip:
          media === 'video'
            ? "Adds colour to black-and-white videos, where the colours are the model's guess and carry from frame to frame so they stay steady."
            : 'Adds guessed colour to black-and-white or near-grey photos. Do not use on faded colour photos: it replaces any remaining colour.',
      };
    case 'stabilise':
      return {
        label: 'Stabilise',
        title:
          'Steadies shaky handheld video. The picture is enlarged a little so its moving edges stay out of view.',
        tip: 'Steadies shaky handheld video and crops the moving edges out slightly so the frame stays full. Rolling-shutter wobble stays.',
      };
    case 'raw_denoise':
      return {
        label: 'RAW noise',
        title: 'Cleans the sensor data of a camera RAW file before the photo is developed.',
        tip: 'Cleans sensor noise before a camera RAW file is developed, helping preserve shadow detail.',
      };
    case 'remove':
      return {
        label: 'Remove objects',
        title:
          'Takes out what you paint over, such as a person, a sign or a cable, and fills the place from its surroundings.',
        tip: 'Removes people, cables, or signs that you paint over and fills the gap from the surroundings, where large objects over detailed backgrounds can look invented.',
      };
    case 'repair':
      return {
        label: 'Dust & scratches',
        // With the model for wider marks the row no longer fails on blotches and stains.
        title: modelled
          ? 'Repairs marks that you paint over: dust, scratches, spots, stains.'
          : 'Repairs small marks that you paint over: dust, scratches, spots.',
        tip: modelled
          ? 'Fills dust, scratches, spots, and stains that you paint over, or specks found with Find marks. Find marks misses long thin scratches, so paint those by hand.'
          : 'Fills small dust specks, scratches, and spots that you paint over from the pixels right beside them. Wide marks smear.',
      };
    case 'dereflect':
      return {
        label: 'Reflections',
        title:
          'Removes reflections from a photo taken through glass: a shop window, a car window, a museum case, a picture frame.',
        tip: 'Removes window or glass reflections from a photo taken through a pane before other fixes run, which can shift brightness a bit. Mirror reflections stay.',
      };
    case 'lowlight':
      return {
        label: 'Low light',
        title:
          'Brightens photos taken in too little light. A photo that is already bright changes little.',
        tip: 'Lifts dark shadows before other fixes run. Keep 50% for night scenes, or raise toward 100% for underexposed daylight photos, and follow with Noise if brightening brings out grain.',
      };
    case 'temporal_denoise':
      return {
        label: 'Temporal denoise',
        title:
          'Takes out noise that changes from frame to frame by comparing each frame with its neighbours.',
        tip: 'Compares each frame with neighbouring frames to remove shifting video noise before other fixes run, following cuts and motion. Works with Noise too.',
      };
    case 'analog_cleanup':
      return {
        label: 'VHS clean-up',
        title:
          'Cleans up video from tape and DVD: colour bleeding, drop-out lines, ringing and tape noise.',
        tip: 'For captures from VHS, Video8 and old DVDs. Reads several frames at once, before the upscaler. Clean digital video needs none of it.',
      };
    case 'deflicker':
      return {
        label: 'De-flicker',
        title:
          'Evens out brightness flicker in the original video and the shimmer that frame-by-frame upscaling adds in still areas. It decides from the original, so motion, cuts and real light changes pass through. Adds about 40 ms per frame. Off by default.',
        tip: 'Evens out brightness flicker and frame-by-frame shimmer in still areas after upscaling, where motion, scene cuts, and real light changes pass through.',
      };
    case 'audio_denoise':
      return {
        label: 'Audio noise',
        title: 'Removes background hum, wind, and hiss from speech. Music can sound worse.',
        tip: 'Removes background hum, wind, and hiss from speech. Music can sound worse.',
      };
    default:
      return { label: step.label, title: '', tip: '' };
  }
}

function isFixListStep(step: StepDefinition): boolean {
  return step.is_fix_stage || Object.hasOwn(SETTING_ROWS, step.id) || STEP_ROWS.has(step.id);
}

/** Order of Fix rows in the panel, by registry phase and order (sound comes after the picture rows). */
export function fixRowOrder(
  steps: readonly StepDefinition[] = STEPS,
  phases: readonly string[] = PHASES,
): string[] {
  const phaseIndex = (step: StepDefinition) => {
    if (step.id === AUDIO_STEP) return Number.MAX_SAFE_INTEGER;
    const index = phases.indexOf(step.phase);
    return index === -1 ? Number.MAX_SAFE_INTEGER : index;
  };
  return [...steps]
    .filter(isFixListStep)
    .sort(
      (left, right) =>
        phaseIndex(left) - phaseIndex(right) ||
        left.order - right.order ||
        left.id.localeCompare(right.id),
    )
    .map((step) => step.id);
}

/**
 * Fix rows offered for this media kind and engine feature set, in `fixRowOrder`. A step stored in
 * `stored` keeps its row whatever the engine lists, so it can still be unticked.
 */
export function fixRows(
  media: 'image' | 'video',
  features: readonly string[],
  steps: readonly StepDefinition[] = STEPS,
  phases: readonly string[] = PHASES,
  stored: readonly string[] = [],
  /** Steps a catalog model serves in this build: their rows say so (Dust & scratches). */
  modelled: readonly string[] = [],
  content: ContentKind = 'photo',
): FixRow[] {
  const allSteps =
    media === 'video' &&
    !steps.some((step) => step.id === ANALOG_CLEANUP_STEP) &&
    (modelled.includes(ANALOG_CLEANUP_STEP) || stored.includes(ANALOG_CLEANUP_STEP))
      ? [...steps, ANALOG_CLEANUP_DEF]
      : steps;
  const order = fixRowOrder(allSteps, phases);
  const rank = new Map(order.map((id, index) => [id, index]));
  return allSteps
    .filter(
      (step) =>
        isFixListStep(step) &&
        step.media.includes(media) &&
        ((!step.required_feature &&
          (!step.needs_model || !STEP_ROWS.has(step.id) || modelled.includes(step.id))) ||
          Object.hasOwn(SETTING_ROWS, step.id) ||
          (Boolean(step.required_feature) &&
            features.includes(step.required_feature!) &&
            // A step that needs a model is offered only when the catalog has one.
            (!step.needs_model || !STEP_ROWS.has(step.id) || modelled.includes(step.id))) ||
          (STEP_ROWS.has(step.id) && stored.includes(step.id))),
    )
    .sort(
      (left, right) =>
        (rank.get(left.id) ?? Number.MAX_SAFE_INTEGER) -
        (rank.get(right.id) ?? Number.MAX_SAFE_INTEGER),
    )
    .map((step) => {
      const copy = copyForRow(step, media, modelled.includes(step.id), content);
      return {
        id: step.id,
        source: STEP_ROWS.has(step.id)
          ? 'step_stage'
          : Object.hasOwn(SETTING_ROWS, step.id)
            ? 'setting'
            : 'fix_stage',
        label: copy.label,
        title: copy.title,
        tip: copy.tip,
        tag: LABS_ROWS.has(step.id) ? 'Labs' : '',
        common: COMMON_ROWS.has(step.id),
        ...(step.id === REPAIR_STEP || step.id === REMOVE_STEP ? { paints: true } : {}),
        ...(step.native_bundle ? { sizes: true as const } : {}),
        ...(step.id === LOWLIGHT_STEP
          ? {
              amount: {
                param: LOWLIGHT_PARAM,
                name: 'Strength' as const,
                min: 10,
                max: 100,
                step: 5,
                fallback: LOWLIGHT_DEFAULT,
                perUnit: 100 as const,
              },
            }
          : {}),
        ...(step.id === TEMPORAL_STEP
          ? {
              amount: {
                param: 'strength',
                name: 'Strength' as const,
                min: 5,
                max: 100,
                step: 5,
                fallback: TEMPORAL_DEFAULT,
                perUnit: 1 as const,
              },
            }
          : {}),
        ...(step.id === STABILISE_STEP
          ? {
              choice: {
                param: 'smoothing' as const,
                name: 'Smoothing' as const,
                options: SMOOTHING_STOPS,
                fallback: 'medium',
              },
            }
          : {}),
        ...(step.id === ANALOG_CLEANUP_STEP
          ? {
              choice: {
                param: 'strength' as const,
                name: 'Strength' as const,
                options: STRENGTH_STOPS,
                fallback: ANALOG_CLEANUP_DEFAULT,
              },
            }
          : {}),
        ...(step.is_fix_stage && takesStrength(step.id, allSteps)
          ? {
              choice: {
                param: 'strength' as const,
                name: 'Strength' as const,
                options: STRENGTH_STOPS,
                fallback: 1,
              },
            }
          : {}),
      };
    });
}

/** Hide non-common unticked rows behind `More fixes (n)` only when 2 or more would be hidden. */
export function splitFixRows(
  rows: readonly FixRow[],
  isTicked: (row: FixRow) => boolean,
  expanded: boolean,
): { shown: FixRow[]; hiddenCount: number } {
  const hiddenCount = rows.filter((row) => !row.common && !isTicked(row)).length;
  if (hiddenCount < 2) {
    return { shown: [...rows], hiddenCount: 0 };
  }
  return {
    shown: expanded ? [...rows] : rows.filter((row) => row.common || isTicked(row)),
    hiddenCount,
  };
}

/** What the right of a ticked `fix_stage` row shows: the model's name, then its strength when it is not Full. */
interface FixRowValue {
  /** The model's name, or `Needs your file` / `No model for this fix`. */
  name: string;
  /** `Light`, `Medium` or `55%`; empty at Full and wherever the row takes no strength. */
  strength: string;
  /** The two joined: `RealPLKSR Denoise · Light`. */
  text: string;
}

function rowValue(name: string, strength: string): FixRowValue {
  return { name, strength, text: strength ? `${name} · ${strength}` : name };
}

/** The value of a ticked `fix_stage` row in two parts, so the name can shorten and the strength never does. */
export function fixRowValueParts(
  row: FixRow,
  plan: readonly PlanStage[],
  settings: UiSettings,
  models: readonly CatalogModel[],
  downloadMap: Map<string, ModelDownloadStatus>,
  showChoice = false,
): FixRowValue {
  const rowId = row.id;
  const selection = settings.fix_stages.find((entry) => entry.fix === rowId);
  const strengthText = (name: string) => {
    if (!showChoice || !row.choice || !name) return '';
    const label = strengthLabel(strengthOf(selection));
    // A stored amount that rounds to the Full stop reads as Full, which a row never prints.
    return label === 'Full' ? '' : label;
  };
  const stage = plan.find((entry) => entry.fix === rowId);
  if (stage) {
    if (stage.missing) return rowValue('No model for this fix', '');
    const name = stage.model
      ? displayName(stage.model)
      : stage.custom !== undefined
        ? (customModels(settings).find((model) => model.path === settings.custom_model_path)
            ?.name ?? 'Checkpoint')
        : '';
    const stageDownload = stage.model ? downloadMap.get(stage.model.model_id) : undefined;
    if (!stageDownload && stage.needsFile && !stage.installed) {
      return rowValue('Needs your file', '');
    }
    if (rowId === 'blur' && takesAmount(stage.model) && name) {
      return rowValue(name, amountLabel(amountOf(selection)));
    }
    return rowValue(name, strengthText(name));
  }

  if (!selection?.model_id) return rowValue('', '');
  const resolvedModel =
    selection.model_id === '__custom__'
      ? undefined
      : models.find((entry) => entry.model_id === selection.model_id);
  const name =
    selection.model_id === '__custom__'
      ? (customModels(settings).find((model) => model.path === settings.custom_model_path)?.name ??
        'Checkpoint')
      : resolvedModel
        ? displayName(resolvedModel)
        : '';
  if (rowId === 'blur' && takesAmount(resolvedModel) && name) {
    return rowValue(name, amountLabel(amountOf(selection)));
  }
  return rowValue(name, strengthText(name));
}

/** The value shown on the right of a ticked `fix_stage` row. */
export function fixRowValue(
  row: FixRow,
  plan: readonly PlanStage[],
  settings: UiSettings,
  models: readonly CatalogModel[],
  downloadMap: Map<string, ModelDownloadStatus>,
  showChoice = false,
): string {
  return fixRowValueParts(row, plan, settings, models, downloadMap, showChoice).text;
}
