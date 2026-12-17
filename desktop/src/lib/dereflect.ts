import { available } from './comingSoon';
import { editFitFor, editGpuDevice } from './editing';
import { formatBytes } from './format';
import { formatNumber, translate, type Translator } from './i18n';
import { modelVariantLabel } from './modelCopy';
import type { Fit } from './plan';
import type { CapabilityInfo, DeviceInfo, EditModel, EditSetup, StepStageSelection } from './types';

export const DEREFLECT_STEP = 'dereflect';
export const DEREFLECT_FEATURE = 'image_dereflect';
export const DEREFLECT_FAMILY = {
  id: 'windowseat-reflection',
  label: 'WindowSeat',
  summary: 'Removes reflections from photos taken through glass',
} as const;

export function dereflectFamilySummary(tr: Translator = translate): string {
  return tr('modelLibrary.dereflect.summary');
}

/** The names of the sizes, smallest first. */
const SIZE_NAMES = ['Small', 'Medium', 'Large'] as const;

function sizeBytes(model: EditModel): number {
  return model.total_size_bytes || model.files.reduce((total, file) => total + file.size_bytes, 0);
}

/** The catalog's bundles for the step, smallest first; empty on an older host. */
export function dereflectModels(edit: Pick<EditSetup, 'step_models'>): EditModel[] {
  return available(edit.step_models ?? [])
    .filter((model) => model.kind === 'step_model' && model.task === DEREFLECT_STEP)
    .sort((left, right) => sizeBytes(left) - sizeBytes(right));
}

function dereflectRawSizeName(model: EditModel, models: readonly EditModel[]): string | undefined {
  const index = models.findIndex((entry) => entry.model_id === model.model_id);
  return index < 0 ? undefined : SIZE_NAMES[SIZE_NAMES.length - models.length + index];
}

/** `Small`, `Medium`, `Large`: by place among the family's sizes, the largest being `Large`. */
export function dereflectSizeName(
  model: EditModel,
  models: readonly EditModel[],
  tr: Translator = translate,
): string {
  const name = dereflectRawSizeName(model, models);
  return name ? modelVariantLabel(name, tr) : model.quantization;
}

/** True when `model` is the Small variant in `models`, independent of display locale. */
export function isDereflectSmall(model: EditModel, models: readonly EditModel[]): boolean {
  return dereflectRawSizeName(model, models) === 'Small';
}

/** `Q4`: the quantization's first two characters, for the library's small label. */
export function dereflectTech(model: Pick<EditModel, 'quantization'>): string {
  return model.quantization.slice(0, 2);
}

export function dereflectDevice(
  capabilities: CapabilityInfo,
  deviceId: string,
): DeviceInfo | undefined {
  return capabilities.devices.find((device) => device.id === deviceId);
}

/**
 * `editFitFor` on the editing device, with the two rules of this step: a size with no Mac
 * number (`min_unified_memory_gb` 0) is not offered on a Mac, and a card that reports no memory
 * is counted as able.
 */
export function dereflectSizeFit(
  model: EditModel,
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
): Fit {
  if (!device || !editGpuDevice(device)) return 'too_heavy';
  if (device.id === 'mps' && !model.min_unified_memory_gb) return 'too_heavy';
  if (device.id !== 'mps' && !device.total_memory) return 'unknown';
  return editFitFor(model, capabilities, device);
}

function fits(fit: Fit): boolean {
  return fit !== 'too_heavy';
}

/**
 * The size a tick stores: the largest installed one that fits; else Medium where it fits; else
 * the smallest that fits. Large stays a choice in the popover. Undefined when none fits.
 */
export function dereflectDefault(
  models: readonly EditModel[],
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
): EditModel | undefined {
  if (!device) return undefined;
  const ok = (model: EditModel): boolean => fits(dereflectSizeFit(model, capabilities, device));
  const installed = models.filter((model) => model.installed && ok(model)).at(-1);
  if (installed) return installed;
  const medium = models.find((model) => dereflectRawSizeName(model, models) === 'Medium');
  if (medium && ok(medium)) return medium;
  return models.find(ok);
}

/** The size the stored entry names, when the catalog still has it. */
export function dereflectChosen(
  models: readonly EditModel[],
  entry: StepStageSelection | undefined,
): EditModel | undefined {
  return entry?.model_id ? models.find((model) => model.model_id === entry.model_id) : undefined;
}

/** `{ step: 'dereflect', model_id }`. No parameters. */
export function dereflectStage(model: EditModel): StepStageSelection {
  return { step: DEREFLECT_STEP, model_id: model.model_id };
}

/** `none`: no editing device, or no size fits it. `some`: at least one fits. */
export function dereflectFit(
  models: readonly EditModel[],
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
): 'some' | 'none' {
  if (!device) return 'none';
  return models.some((model) => fits(dereflectSizeFit(model, capabilities, device)))
    ? 'some'
    : 'none';
}

/** Where it cannot run and what it needs, for the row's title and the Fix tip. */
export function dereflectNeed(
  models: readonly EditModel[],
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): { where: string; need: string } {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (!device || !editGpuDevice(device)) {
    return {
      where: tr('modelLibrary.device.thisDevice'),
      need: tr('modelLibrary.dereflect.needAnyGpu'),
    };
  }
  if (device.id === 'mps') {
    const smallest = Math.min(
      ...models.map((model) => model.min_unified_memory_gb).filter((gb) => gb > 0),
    );
    return Number.isFinite(smallest)
      ? {
          where: tr('modelLibrary.dereflect.whereMac'),
          need: tr('modelLibrary.dereflect.needMacGb', { gb: fmtInt(smallest) }),
        }
      : {
          where: tr('modelLibrary.dereflect.whereMac'),
          need: tr('modelLibrary.dereflect.needMacNoGpu'),
        };
  }
  const smallest = Math.min(...models.map((model) => model.min_vram_gb));
  return {
    where: tr('modelLibrary.device.thisDevice'),
    need: Number.isFinite(smallest)
      ? tr('modelLibrary.dereflect.needCardGb', { gb: fmtInt(smallest) })
      : tr('modelLibrary.dereflect.needCardMore'),
  };
}

/**
 * `needs 16 GB of GPU memory`, `needs 24 GB of memory` on a Mac, and `is not offered on a Mac`
 * for a size without a Mac number (Large).
 */
export function dereflectNeeds(
  model: EditModel,
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (device?.id !== 'mps') {
    return tr('modelLibrary.photoBundle.needsGpu', { gb: fmtInt(model.min_vram_gb) });
  }
  return model.min_unified_memory_gb
    ? tr('modelLibrary.photoBundle.needsMac', { gb: fmtInt(model.min_unified_memory_gb) })
    : tr('modelLibrary.dereflect.notOfferedMac');
}

/**
 * What a size that does not fit needs, as a sentence without its stop: `Needs 16 GB of GPU
 * memory`, `Needs a Mac with 24 GB of memory`, `Not offered on a Mac` for a size without a Mac
 * number.
 */
export function dereflectMissing(
  model: EditModel,
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (device?.id !== 'mps') {
    return tr('modelLibrary.edit.needsGpuMemory', { gb: fmtInt(model.min_vram_gb) });
  }
  return model.min_unified_memory_gb
    ? tr('modelLibrary.dereflect.missingMac', { gb: fmtInt(model.min_unified_memory_gb) })
    : tr('modelLibrary.dereflect.missingNotMac');
}

/** `13.5 GB`: what the size's three files add up to. */
export function dereflectDownload(model: EditModel): string {
  return formatBytes(sizeBytes(model));
}
