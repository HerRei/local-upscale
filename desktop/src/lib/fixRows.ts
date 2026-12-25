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
  name: string;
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
  name: string;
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

export function strengthStops(
  tr: Translator = translate,
): readonly { value: number; label: string; title: string }[] {
  return [
    {
      value: 0.4,
      label: tr('modelCatalog.variant.light'),
      title: tr('enhance.fix.strength.stopLightTitle'),
    },
    {
      value: 0.7,
      label: tr('modelCatalog.variant.medium'),
      title: tr('enhance.fix.strength.stopMediumTitle'),
    },
    {
      value: 1,
      label: tr('enhance.fix.full'),
      title: tr('enhance.fix.strength.stopFullTitle'),
    },
  ];
}

/** `Light`, `Medium`, `Full`; `55%` for an amount more than 0.005 from every stop. */
export function strengthLabel(value: number, tr: Translator = translate): string {
  const stop = strengthStops(tr).find((entry) => Math.abs(entry.value - value) <= 0.005);
  return stop ? stop.label : `${formatNumber(Math.round(value * 100), { useGrouping: false })}%`;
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
export function lowLightName(strength: number, tr: Translator = translate): string {
  return Math.abs(strength - LOWLIGHT_DEFAULT) > 0.005
    ? tr('enhance.fix.lowlight.nameWithPercent', { percent: lowLightPercent(strength) })
    : tr('modelCatalog.step.lowlight');
}

/** Device ids whose runs put HVI-CIDNet on the CPU (`model_device` in lowlight.py). */
const LOWLIGHT_CPU_ROUTES = ['directml:', 'openvino:', 'qnn'];

/** Lighter analysis peaked at 2.72 GiB RSS under an 8 GiB cap; reserve 4 GiB.
 * Matches CPU_LIGHT_PEAK_BYTES in lowlight.py. */
export const LOWLIGHT_CPU_PEAK_BYTES = 4 * 1024 ** 3;

/** Half the installed system memory may be used for CPU analysis. */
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
 * `this Mac` and `16 GB of memory` on a Mac; on the CPU `about 8 GB of memory`; on discrete
 * CUDA/ROCm `6 GB of graphics memory`; on another GPU (such as XPU) the catalog's need,
 * `about 7.8 GB of graphics memory`. ``device`` is the device it runs on. Where the memory is
 * installed but too little of it is free (`lowLightFit`'s free checks), the need names free memory.
 */
export function lowLightNeed(
  model: CatalogModel | undefined,
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): { where: string; need: string } {
  const freeShort = (bytes: number) =>
    Boolean(device?.free_memory && device.free_memory > 0 && device.free_memory < bytes);
  const gb = (bytes: number) => formatNumber(bytes / 1024 ** 3, { maximumFractionDigits: 1 });
  if (
    device?.type === 'mps' &&
    model &&
    fitFor(model, device) !== 'too_heavy' &&
    freeShort(LOWLIGHT_LIGHT_GPU_BYTES)
  ) {
    return {
      where: tr('modelLibrary.dereflect.whereMac'),
      need: tr('enhance.fix.lowlight.needFree', { gb: gb(LOWLIGHT_LIGHT_GPU_BYTES) }),
    };
  }
  if (
    device?.type === 'cpu' &&
    device.total_memory >= LOWLIGHT_CPU_MEMORY &&
    freeShort(LOWLIGHT_CPU_PEAK_BYTES)
  ) {
    return {
      where: tr('modelLibrary.device.thisDevice'),
      need: tr('enhance.fix.lowlight.needFree', { gb: gb(LOWLIGHT_CPU_PEAK_BYTES) }),
    };
  }
  if (
    isDiscreteCudaOrRocm(device) &&
    device!.total_memory >= LOWLIGHT_DISCRETE_GPU_MEMORY &&
    freeShort(LOWLIGHT_DISCRETE_GPU_MEMORY)
  ) {
    return {
      where: tr('modelLibrary.device.thisDevice'),
      need: tr('enhance.fix.lowlight.needFreeGpu', { gb: gb(LOWLIGHT_DISCRETE_GPU_MEMORY) }),
    };
  }
  if (device?.type === 'mps') {
    return {
      where: tr('modelLibrary.dereflect.whereMac'),
      need: tr('enhance.fix.lowlight.needMac', { memory: LOWLIGHT_MAC_MEMORY }),
    };
  }
  if (device?.type === 'cpu') {
    return {
      where: tr('modelLibrary.device.thisDevice'),
      need: tr('enhance.fix.lowlight.needAboutCpu', {
        gb: formatNumber(Math.round(LOWLIGHT_CPU_MEMORY / 1024 ** 3), { useGrouping: false }),
      }),
    };
  }
  if (isDiscreteCudaOrRocm(device)) {
    return {
      where: tr('modelLibrary.device.thisDevice'),
      need: tr('enhance.fix.lowlight.needDiscreteGpu'),
    };
  }
  return {
    where: tr('modelLibrary.device.thisDevice'),
    need: model?.vram_estimate_mb
      ? tr('enhance.fix.lowlight.needAboutGpu', {
          size: formatBytes(model.vram_estimate_mb * 1024 * 1024),
        })
      : tr('enhance.fix.lowlight.needMoreGpu'),
  };
}

/** Refusal wording with next action when Low light cannot run on `device` (SPEC §10). */
export function lowLightBlockedReason(
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): string {
  if (device?.type === 'mps') {
    return tr('enhance.fix.lowlight.blockedMac', { memory: LOWLIGHT_MAC_MEMORY });
  }
  if (device?.type === 'cpu') {
    return tr('enhance.fix.lowlight.blockedCpu');
  }
  return tr('enhance.fix.lowlight.blockedGpu');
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
export function fixRowBlockedReason(
  fix: FixStageKind,
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): string {
  const memoryKind =
    device?.type === 'cpu' || device?.type === 'mps'
      ? tr('enhance.fix.memoryKindSystem')
      : tr('enhance.fix.memoryKindGpu');
  switch (fix) {
    case 'jpeg':
      return tr('enhance.fix.blocked.jpeg', { memoryKind });
    case 'noise':
      return tr('enhance.fix.blocked.noise', { memoryKind });
    case 'blur':
      return tr('enhance.fix.blocked.blur', { memoryKind });
    case 'colour':
      return tr('enhance.fix.blocked.colour', { memoryKind });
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

export function smoothingStops(
  tr: Translator = translate,
): readonly { value: Smoothing; label: string; title: string; crop: number; cropText: string }[] {
  return [
    {
      value: 'light',
      label: tr('modelCatalog.variant.light'),
      title: tr('enhance.fix.smoothing.lightTitle'),
      crop: 0.03,
      cropText: tr('enhance.fix.smoothing.cropLight'),
    },
    {
      value: 'medium',
      label: tr('modelCatalog.variant.medium'),
      title: tr('enhance.fix.smoothing.mediumTitle'),
      crop: 0.05,
      cropText: tr('enhance.fix.smoothing.cropMedium'),
    },
    {
      value: 'strong',
      label: tr('enhance.fix.smoothing.strong'),
      title: tr('enhance.fix.smoothing.strongTitle'),
      crop: 0.08,
      cropText: tr('enhance.fix.smoothing.cropStrong'),
    },
  ];
}

export function smoothingStop(
  smoothing: Smoothing,
  tr: Translator = translate,
): { value: Smoothing; label: string; title: string; crop: number; cropText: string } {
  const list = smoothingStops(tr);
  return list.find((stop) => stop.value === smoothing) ?? list[1];
}

/** `Medium · cuts 5 % off each edge`: the Plan sheet's note for the step. */
export function smoothingNote(smoothing: Smoothing, tr: Translator = translate): string {
  const stop = smoothingStop(smoothing, tr);
  return `${stop.label} · ${stop.cropText}`;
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
export function marksValue(marks: number, tr: Translator = translate): string {
  return marks > 0
    ? tr('enhance.fix.marksCount', {
        count: marks,
      })
    : tr('enhance.fix.nothingToFix');
}

/** The value's `title`; with several photos it adds how many have marks. */
export function marksTitle(facts: MediaFacts, tr: Translator = translate): string {
  const own =
    facts.marks > 0
      ? tr('enhance.fix.marksTitleMarked', { marks: marksValue(facts.marks, tr) })
      : tr('enhance.fix.marksTitleEmpty');
  if (facts.photos < 2) return own;
  const queue = tr('enhance.fix.queueMarks', {
    count: facts.marked,
    marked: formatNumber(facts.marked, { useGrouping: false }),
    photos: formatNumber(facts.photos, { useGrouping: false }),
  });
  return facts.marks > 0 ? `${own} ${queue}` : `${own}. ${queue}`;
}

/** The value of a ticked Remove objects row: `Paint…`, `1 area`, `3 areas`. */
export function areasValue(areas: number, tr: Translator = translate): string {
  return areas > 0
    ? tr('enhance.fix.areasCount', { count: areas })
    : tr('paint.stepArea.paintEllipsis');
}

/** The value's `title`; with several photos it adds how many have areas. */
export function areasTitle(facts: MediaFacts, tr: Translator = translate): string {
  const own =
    facts.marks > 0
      ? tr('enhance.fix.areasTitleMarked', { areas: areasValue(facts.marks, tr) })
      : tr('enhance.fix.areasTitleEmpty');
  if (facts.photos < 2) return own;
  const queue = tr('enhance.fix.queueAreas', {
    count: facts.marked,
    marked: formatNumber(facts.marked, { useGrouping: false }),
    photos: formatNumber(facts.photos, { useGrouping: false }),
  });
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
  tr: Translator = translate,
): string {
  if (method === 'gan') {
    return context.features.includes(REMOVE_MODEL_FEATURE) && context.ganModel
      ? ''
      : tr('enhance.fix.fillBlock.engineUnsupported');
  }
  if (method === 'generative') {
    if (!context.features.includes(REMOVE_GENERATIVE_FEATURE))
      return tr('enhance.fix.fillBlock.engineUnsupported');
    if (!context.generativeInstalled) return tr('enhance.fix.fillBlock.needsLibraryModel');
    return context.generativeTooLarge
      ? generativeTooLargeTitle(context.generativeTooLarge, tr)
      : '';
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
  tr: Translator = translate,
): RowCopy {
  switch (step.id) {
    case 'blur':
      if (content === 'astro') {
        return {
          label: tr('benchmark.role.blur'),
          title: tr('enhance.fix.blur.astroTitle'),
          tip: tr('enhance.fix.blur.astroTip'),
        };
      }
      return {
        label: tr('benchmark.role.blur'),
        title: tr('enhance.fix.blur.title'),
        tip: tr('enhance.fix.blur.tip'),
      };
    case 'jpeg':
      return media === 'video'
        ? {
            label: tr('modelCatalog.step.compression'),
            title: tr('enhance.fix.compression.title'),
            tip: tr('enhance.fix.compression.tip'),
          }
        : {
            label: tr('modelCatalog.fix.jpeg'),
            title: tr('enhance.fix.jpeg.title'),
            tip: tr('enhance.fix.jpeg.tip'),
          };
    case 'noise':
      if (content === 'astro') {
        return {
          label: tr('benchmark.role.noise'),
          title: tr('enhance.fix.noise.astroTitle'),
          tip: tr('enhance.fix.noise.tip'),
        };
      }
      return {
        label: tr('benchmark.role.noise'),
        title: tr('enhance.fix.noise.title'),
        tip: tr('enhance.fix.noise.tip'),
      };
    case 'colour':
      return {
        label: tr('benchmark.role.colour'),
        title:
          media === 'video'
            ? tr('enhance.fix.colour.titleVideo')
            : tr('enhance.fix.colour.titlePhoto'),
        tip:
          media === 'video'
            ? tr('enhance.fix.colour.tipVideo')
            : tr('enhance.fix.colour.notePhoto'),
      };
    case 'stabilise':
      return {
        label: tr('modelCatalog.step.stabilise'),
        title: tr('enhance.fix.stabilise.title'),
        tip: tr('enhance.fix.stabilise.tip'),
      };
    case 'raw_denoise':
      return {
        label: tr('modelCatalog.step.rawDenoise'),
        title: tr('enhance.fix.rawDenoise.title'),
        tip: tr('enhance.fix.rawDenoise.tip'),
      };
    case 'remove':
      return {
        label: tr('modelCatalog.step.remove'),
        title: tr('enhance.fix.remove.title'),
        tip: tr('enhance.fix.remove.tip'),
      };
    case 'repair':
      return {
        label: tr('modelCatalog.step.repair'),
        // With the model for wider marks the row no longer fails on blotches and stains.
        title: modelled
          ? tr('enhance.fix.repair.titleModelled')
          : tr('enhance.fix.repair.titleBasic'),
        tip: modelled ? tr('enhance.fix.repair.tipModelled') : tr('enhance.fix.repair.tipBasic'),
      };
    case 'dereflect':
      return {
        label: tr('modelCatalog.step.dereflect'),
        title: tr('enhance.fix.dereflect.title'),
        tip: tr('enhance.fix.dereflect.tip'),
      };
    case 'lowlight':
      return {
        label: tr('modelCatalog.step.lowlight'),
        title: tr('enhance.fix.lowlight.title'),
        tip: tr('enhance.fix.lowlight.tip'),
      };
    case 'temporal_denoise':
      return {
        label: tr('modelCatalog.step.temporalDenoise'),
        title: tr('enhance.fix.temporalDenoise.title'),
        tip: tr('enhance.fix.temporalDenoise.tip'),
      };
    case 'analog_cleanup':
      return {
        label: tr('modelCatalog.step.analogCleanup'),
        title: tr('enhance.fix.analogCleanup.title'),
        tip: tr('enhance.fix.analogCleanup.tip'),
      };
    case 'deflicker':
      return {
        label: tr('modelCatalog.step.deflicker'),
        title: tr('enhance.fix.deflicker.title'),
        tip: tr('enhance.fix.deflicker.tip'),
      };
    case 'audio_denoise':
      return {
        label: tr('modelCatalog.step.audioNoise'),
        title: tr('enhance.fix.audio.tip'),
        tip: tr('enhance.fix.audio.tip'),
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
  tr: Translator = translate,
): FixRow[] {
  const allSteps =
    media === 'video' &&
    !steps.some((step) => step.id === ANALOG_CLEANUP_STEP) &&
    (modelled.includes(ANALOG_CLEANUP_STEP) || stored.includes(ANALOG_CLEANUP_STEP))
      ? [...steps, ANALOG_CLEANUP_DEF]
      : steps;
  const order = fixRowOrder(allSteps, phases);
  const rank = new Map(order.map((id, index) => [id, index]));
  const localizedStrengthStops = strengthStops(tr);
  const localizedSmoothingStops = smoothingStops(tr);
  const strengthName = tr('enhance.fix.strength');
  const smoothingName = tr('enhance.fix.smoothing');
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
      const copy = copyForRow(step, media, modelled.includes(step.id), content, tr);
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
                name: strengthName,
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
                name: strengthName,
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
                name: smoothingName,
                options: localizedSmoothingStops,
                fallback: 'medium',
              },
            }
          : {}),
        ...(step.id === ANALOG_CLEANUP_STEP
          ? {
              choice: {
                param: 'strength' as const,
                name: strengthName,
                options: localizedStrengthStops,
                fallback: ANALOG_CLEANUP_DEFAULT,
              },
            }
          : {}),
        ...(step.is_fix_stage && takesStrength(step.id, allSteps)
          ? {
              choice: {
                param: 'strength' as const,
                name: strengthName,
                options: localizedStrengthStops,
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
  /** True when the row value signals a missing model or file requiring user attention. */
  warn?: boolean;
}

function rowValue(name: string, strength: string, warn = false): FixRowValue {
  return {
    name,
    strength,
    text: strength ? `${name} · ${strength}` : name,
    ...(warn ? { warn: true } : {}),
  };
}

/** The value of a ticked `fix_stage` row in two parts, so the name can shorten and the strength never does. */
export function fixRowValueParts(
  row: FixRow,
  plan: readonly PlanStage[],
  settings: UiSettings,
  models: readonly CatalogModel[],
  downloadMap: Map<string, ModelDownloadStatus>,
  showChoice = false,
  tr: Translator = translate,
): FixRowValue {
  const rowId = row.id;
  const selection = settings.fix_stages.find((entry) => entry.fix === rowId);
  const strengthText = (name: string) => {
    if (!showChoice || !row.choice || !name) return '';
    const value = strengthOf(selection);
    // A stored amount that rounds to the Full stop reads as Full, which a row never prints.
    if (Math.abs(value - 1) <= 0.005) return '';
    return strengthLabel(value, tr);
  };
  const stage = plan.find((entry) => entry.fix === rowId);
  if (stage) {
    if (stage.missing) return rowValue(tr('recipes.step.noModelForFix'), '', true);
    const name = stage.model
      ? displayName(stage.model)
      : stage.custom !== undefined
        ? (customModels(settings).find((model) => model.path === settings.custom_model_path)
            ?.name ?? tr('enhance.fix.checkpointFallback'))
        : '';
    const stageDownload = stage.model ? downloadMap.get(stage.model.model_id) : undefined;
    if (!stageDownload && stage.needsFile && !stage.installed) {
      return rowValue(tr('recipes.step.needsFile'), '', true);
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
        tr('enhance.fix.checkpointFallback'))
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
  tr: Translator = translate,
): string {
  return fixRowValueParts(row, plan, settings, models, downloadMap, showChoice, tr).text;
}
