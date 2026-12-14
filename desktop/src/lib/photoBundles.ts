import { available } from './comingSoon';
import type {
  CapabilityInfo,
  CatalogManifest,
  CatalogVideoModel,
  EngineInfo,
  TaskKind,
  UiSettings,
} from './types';

/**
 * Photo models that come as bundles (`catalog.photo_models`: Kandinsky ImageSR 2.0, Labs).
 * The engine admits a job from the same numbers (`admit` in `core/kandinsky_sr.py`); these
 * helpers let the window say so before a start.
 */

const GIB = 1024 ** 3;

/** The engine feature that runs photo bundles. */
export const PHOTO_BUNDLE_FEATURE = 'image_kandinsky_sr';
const VOSR_FEATURE = 'image_vosr';

function bundleFeature(model: Pick<CatalogVideoModel, 'engine_kind'>): string {
  return model.engine_kind === 'vosr' ? VOSR_FEATURE : PHOTO_BUNDLE_FEATURE;
}
/** Kandinsky ImageSR's creativity: 0 keeps closest to the photo, 8 invents most. */
export const CREATIVITY_PARAM = 'creativity';
export const CREATIVITY_MIN = 0;
export const CREATIVITY_MAX = 8;
/** The release default (`model_index.json` one_step_t_by_factor). */
export const CREATIVITY_DEFAULT = 4;

type PhotoBundle = Pick<
  CatalogVideoModel,
  | 'name'
  | 'min_unified_memory_gb'
  | 'min_vram_gb'
  | 'peak_memory_bytes'
  | 'gpu_only'
  | 'engine_kind'
>;
type Engine = Pick<EngineInfo, 'features'> | null | undefined;
type Capabilities = Pick<CapabilityInfo, 'devices' | 'system_ram_total'>;

/** Why a photo bundle cannot run here: the sentence for the details, the words for the list. */
export interface PhotoBundleUnavailable {
  reason: string;
  tag: string;
}

/** The three places the window offers on the 0 to 8 scale; the engine accepts every whole level. */
export const CREATIVITY_STOPS: readonly { value: number; label: string; title: string }[] = [
  { value: 0, label: 'Faithful', title: 'Stays closest to the photo' },
  { value: CREATIVITY_DEFAULT, label: 'Balanced', title: 'The release default' },
  { value: CREATIVITY_MAX, label: 'Creative', title: 'Adds the most detail of its own' },
];

/** The list head of the library and its tip: what a generative model does to a photo. */
export const GENERATIVE_HEAD = 'Generative · Labs';
export const GENERATIVE_BLURB = 'add detail of their own · much slower';
export const GENERATIVE_TIP =
  'Draws the picture anew from the photo and invents fine detail like hair, skin, and fabric, where faces are redrawn too so they do not match the real people. GPU only. Experimental (Labs).';

/** The creativity the next start sends: the saved one, the release default without one. */
export function creativityOf(primaryParams: Record<string, number> | undefined): number {
  const value = primaryParams?.[CREATIVITY_PARAM];
  return Number.isInteger(value) && value! >= CREATIVITY_MIN && value! <= CREATIVITY_MAX
    ? value!
    : CREATIVITY_DEFAULT;
}

/**
 * Why a photo bundle cannot run on `deviceId`, or undefined when it can: the engine must list
 * its feature, and the device must be an Apple GPU of a Mac with `min_unified_memory_gb`, a
 * CUDA or ROCm GPU of `min_vram_gb`, or the CPU with room for the model unless it is
 * `gpu_only` (too slow there). DirectML, Intel and OpenVINO devices cannot run it.
 */
export function photoModelUnavailable(
  model: PhotoBundle,
  engine: Engine,
  capabilities: Capabilities,
  deviceId: string,
): PhotoBundleUnavailable | undefined {
  const name = model.name.split(' — ')[0];
  if (!engine)
    return { reason: `${name} is unavailable until the engine has started.`, tag: 'Unavailable' };
  if (!engine.features.includes(bundleFeature(model)))
    return {
      reason: `This installation cannot run ${name}. Update LocalSR or choose another model.`,
      tag: 'Unavailable',
    };
  const installed = Math.round(capabilities.system_ram_total / GIB);
  if (model.engine_kind === 'vosr') {
    if (deviceId === 'mps' && model.min_unified_memory_gb === 0)
      return {
        reason:
          'VOSR 2.0 exceeded the memory budget on a 16 GB Apple Silicon Mac. Choose an NVIDIA or AMD graphics device.',
        tag: 'Unavailable on Mac',
      };
    if (deviceId === 'cpu')
      return {
        reason: 'VOSR 2.0 is too slow on the CPU. Choose an NVIDIA or AMD graphics device.',
        tag: 'Not on the CPU',
      };
    if (!/^cuda(?::\d+)?$/.test(deviceId) && deviceId !== 'mps')
      return {
        reason: 'VOSR 2.0 requires NVIDIA or AMD graphics.',
        tag: 'Not on this device',
      };
    const gpu = capabilities.devices.find((device) => device.id === deviceId);
    const memory = gpu ? Math.round(gpu.total_memory / GIB) : 0;
    if (memory > 0 && memory < 6 && installed > 0 && installed < 8)
      return {
        reason: 'VOSR 2.0 needs 8 GB of system memory to offload weights on this GPU.',
        tag: 'Needs 8 GB RAM',
      };
  }
  if (deviceId === 'mps') {
    const needed = model.min_unified_memory_gb;
    return installed > 0 && installed < needed
      ? {
          reason: `${name} needs ${needed} GB of memory. This Mac has ${installed} GB.`,
          tag: `Needs ${needed} GB`,
        }
      : undefined;
  }
  if (/^cuda(?::\d+)?$/.test(deviceId)) {
    const needed = model.min_vram_gb;
    const gpu = capabilities.devices.find((device) => device.id === deviceId);
    const memory = gpu ? Math.round(gpu.total_memory / GIB) : 0;
    return needed > 0 && memory > 0 && memory < needed
      ? {
          reason: `${name} needs ${needed} GB of GPU memory. This GPU has ${memory} GB.`,
          tag: `Needs ${needed} GB`,
        }
      : undefined;
  }
  if (deviceId === 'cpu' && model.gpu_only) {
    return {
      reason: `${name} is too slow on the CPU to run there. Choose an Apple, NVIDIA or AMD graphics device.`,
      tag: 'Not on the CPU',
    };
  }
  if (deviceId === 'cpu') {
    const needed = Math.ceil(((model.peak_memory_bytes ?? 0) + 2 * GIB) / GIB);
    return installed > 0 && installed < needed
      ? {
          reason: `${name} needs about ${needed} GB of memory on the CPU. This computer has ${installed} GB.`,
          tag: `Needs ${needed} GB`,
        }
      : undefined;
  }
  return {
    reason: `${name} runs on Apple, NVIDIA and AMD graphics or on the CPU. Choose one of those devices, or another model.`,
    tag: 'Not on this device',
  };
}

/** `Balanced`, `Faithful`, `Creative`; a level between the stops is its number. */
export function creativityLabel(value: number): string {
  return CREATIVITY_STOPS.find((stop) => stop.value === value)?.label ?? String(value);
}

/** What the plan line adds in brackets: '' at the default, else `Faithful`, `Creative` or
 * `creativity 6` for a level a recipe brought between the stops. */
export function creativityNote(primaryParams: Record<string, number> | undefined): string {
  const value = creativityOf(primaryParams);
  if (value === CREATIVITY_DEFAULT) return '';
  return CREATIVITY_STOPS.some((stop) => stop.value === value)
    ? creativityLabel(value)
    : `creativity ${value}`;
}

/** What a photo bundle needs on `deviceId`: `needs 10 GB of GPU memory`, `needs 16 GB of
 * memory` on a Mac, `not on the CPU`, `not on this device` elsewhere. */
export function photoModelNeeds(model: PhotoBundle, deviceId: string): string {
  if (deviceId === 'mps')
    return model.min_unified_memory_gb
      ? `needs ${model.min_unified_memory_gb} GB of memory`
      : 'unavailable on Mac';
  if (/^cuda(?::\d+)?$/.test(deviceId)) return `needs ${model.min_vram_gb} GB of GPU memory`;
  return deviceId === 'cpu' && model.gpu_only ? 'not on the CPU' : 'not on this device';
}

/** The need on `deviceId` as the library's Needs line prints it: `10 GB GPU memory`,
 * `16 GB memory`, `Not on the CPU`. */
export function photoModelRequirement(model: PhotoBundle, deviceId: string): string {
  if (deviceId === 'mps')
    return model.min_unified_memory_gb
      ? `${model.min_unified_memory_gb} GB memory`
      : 'Unavailable on Mac';
  if (/^cuda(?::\d+)?$/.test(deviceId)) return `${model.min_vram_gb} GB GPU memory`;
  return deviceId === 'cpu' && model.gpu_only ? 'Not on the CPU' : 'Not on this device';
}

/** `MIT · Apache-2.0`: the licences of the parts, each once; `license_name` without parts. */
export function photoModelLicences(
  model: Pick<CatalogVideoModel, 'licenses' | 'license_name'>,
): string {
  const names = (model.licenses ?? []).map((part) => part.license_name);
  const unique = names.filter((name, index) => names.indexOf(name) === index);
  return unique.length > 0 ? unique.join(' · ') : model.license_name;
}

/** Bundles listed for choosing: photo jobs (Upscale, and Same size which is Restore) while the
 * engine lists the feature. An engine without it lists none. */
export function listedPhotoModels(
  catalog: Pick<CatalogManifest, 'photo_models'>,
  task: TaskKind | '',
  features: readonly string[],
): CatalogVideoModel[] {
  if (task !== 'upscale' && task !== 'denoise') return [];
  return available(catalog.photo_models ?? []).filter(
    (model) =>
      features.includes(bundleFeature(model)) && (task === 'upscale' || model.scales?.includes(1)),
  );
}

/** Whether the upscale step of a job with these settings is a photo bundle run at the same
 * size, which the window calls Enhance. */
export function enhancesAtSameSize(
  catalog: Pick<CatalogManifest, 'photo_models'>,
  settings: Pick<UiSettings, 'task' | 'selected_model_id' | 'output_scale'>,
): boolean {
  return (
    settings.task === 'upscale' &&
    settings.output_scale === 1 &&
    Boolean(
      available(catalog.photo_models ?? []).some(
        (model) => model.model_id === settings.selected_model_id && model.scales?.includes(1),
      ),
    )
  );
}
