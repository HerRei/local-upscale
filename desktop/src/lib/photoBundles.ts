import { available } from './comingSoon';
import type {
  CapabilityInfo,
  CatalogManifest,
  CatalogVideoModel,
  EngineInfo,
  PhotoPlanEntry,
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
  | 'peak_vram_bytes'
  | 'gpu_only'
  | 'engine_kind'
> &
  Partial<Pick<CatalogVideoModel, 'model_id'>>;
type Engine = Pick<EngineInfo, 'features'> | null | undefined;
type Capabilities = Pick<CapabilityInfo, 'devices' | 'system_ram_total'> &
  Partial<Pick<CapabilityInfo, 'system_ram_available'>>;

/** Optional live/worker context for `photoModelUnavailable`. */
export interface PhotoAvailabilityOptions {
  /** Authoritative weight-free planner preview returned by the worker for this model. */
  plan?: PhotoPlanEntry | null;
  /** Live available system RAM in bytes (0 when unknown or while a job owns the device). */
  liveAvailableRam?: number;
  /** Working alternative named in refusals (defaults to "Faithful"). */
  alternative?: string;
}

/** Why a photo bundle cannot run here: the sentence for the details, the words for the list. */
export interface PhotoBundleUnavailable {
  reason: string;
  tag: string;
}

function formatNeedGb(bytes: number): string {
  const tenths = Math.ceil((Math.max(0, bytes) * 10) / GIB);
  return tenths % 10 === 0 ? String(tenths / 10) : (tenths / 10).toFixed(1);
}

function formatAvailableGb(bytes: number): string {
  const tenths = Math.floor((Math.max(0, bytes) * 10) / GIB);
  return (tenths / 10).toFixed(1);
}

/** Plan note shown when a photo bundle is selected under a reduced/offloaded plan or busy device. */
export function photoModelPlanNote(plan: PhotoPlanEntry | null | undefined): string {
  if (!plan) return '';
  if (plan.reason_code === 'device_busy_job') return 'Checks memory when this job starts';
  if (!plan.admitted) return '';
  const parts: string[] = [];
  if (plan.uses_host_ram) parts.push('Uses RAM as well as GPU memory · slower');
  else if (plan.runs_in_parts) parts.push('Runs in parts · slower');
  if (plan.may_change_seams) parts.push('Fine details may change where sections meet.');
  return parts.join(' · ');
}

function unavailableFromPlan(
  name: string,
  plan: PhotoPlanEntry,
  alternative: string,
): PhotoBundleUnavailable | undefined {
  if (plan.admitted) return undefined;
  const need = formatNeedGb(plan.required_bytes);
  const avail = formatAvailableGb(plan.available_bytes);
  switch (plan.reason_code) {
    case 'runtime_unavailable':
      return {
        reason: `This installation can’t run ${name}. Use ${alternative}.`,
        tag: 'Unavailable',
      };
    case 'unsupported_cpu':
      return {
        reason: `${name} is too slow on the CPU to run there. Choose an Apple, NVIDIA or AMD graphics device.`,
        tag: 'Not on the CPU',
      };
    case 'unsupported_device':
      return {
        reason: `${name} runs on Apple, NVIDIA and AMD graphics. Use ${alternative}.`,
        tag: 'Not on this device',
      };
    case 'installed_gpu_too_small': {
      const hasGb = Math.round(plan.available_bytes / GIB);
      return {
        reason: `${name} needs ${need} GB of GPU memory. This card has ${hasGb} GB. Use ${alternative}.`,
        tag: `Needs ${need} GB GPU`,
      };
    }
    case 'installed_mac_too_small': {
      const hasGb = Math.round(plan.available_bytes / GIB);
      return {
        reason: `${name} needs ${need} GB of memory. This Mac has ${hasGb} GB.`,
        tag: `Needs ${need} GB memory`,
      };
    }
    case 'busy_gpu':
      return {
        reason: `${name} needs ${need} GB of free GPU memory. ${avail} GB is free now. Use ${alternative}.`,
        tag: `Needs ${need} GB free GPU memory`,
      };
    case 'busy_mac':
      return {
        reason: `${name} needs ${need} GB of free memory on this Mac. ${avail} GB is free now. Use ${alternative}.`,
        tag: `Needs ${need} GB free on this Mac`,
      };
    case 'host_shortage':
      return {
        reason: `${name} needs ${need} GB of free RAM. ${avail} GB is free now. Use ${alternative}.`,
        tag: `Needs ${need} GB free RAM`,
      };
    case 'telemetry_unavailable':
      return {
        reason: `Can’t check memory. Use ${alternative}.`,
        tag: 'Can’t check memory',
      };
    default:
      return {
        reason: `${name} won’t fit right now. Use ${alternative}.`,
        tag: 'Unavailable',
      };
  }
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
export function creativityOf(primaryParams: Record<string, number | boolean> | undefined): number {
  const value = primaryParams?.[CREATIVITY_PARAM];
  return typeof value === 'number' &&
    Number.isInteger(value) &&
    value >= CREATIVITY_MIN &&
    value <= CREATIVITY_MAX
    ? value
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
  options?: PhotoAvailabilityOptions,
): PhotoBundleUnavailable | undefined {
  const name = model.name.split(' — ')[0];
  const alternative = options?.alternative ?? 'Faithful';
  if (!engine)
    return { reason: `${name} is unavailable until the engine has started.`, tag: 'Unavailable' };
  if (!engine.features.includes(bundleFeature(model)))
    return {
      reason: `This installation cannot run ${name}. Update LocalSR or choose another model.`,
      tag: 'Unavailable',
    };
  if (options?.plan && (!model.model_id || options.plan.model_id === model.model_id)) {
    return unavailableFromPlan(name, options.plan, alternative);
  }
  const installed = Math.round(capabilities.system_ram_total / GIB);
  const availableRam =
    (options?.liveAvailableRam ?? 0) > 0
      ? options!.liveAvailableRam!
      : (capabilities.system_ram_available ?? 0);
  if (model.engine_kind === 'vosr') {
    if (deviceId === 'cpu')
      return {
        reason: 'VOSR 2.0 is too slow on the CPU. Choose an Apple, NVIDIA or AMD graphics device.',
        tag: 'Not on the CPU',
      };
    if (!/^cuda(?::\d+)?$/.test(deviceId) && deviceId !== 'mps')
      return {
        reason: 'VOSR 2.0 runs on Apple, NVIDIA and AMD graphics.',
        tag: 'Not on this device',
      };
    if (/^cuda(?::\d+)?$/.test(deviceId)) {
      const gpu = capabilities.devices.find((device) => device.id === deviceId);
      const memory = gpu ? Math.round(gpu.total_memory / GIB) : 0;
      if (model.min_vram_gb > 0 && memory > 0 && memory < model.min_vram_gb) {
        return {
          reason: `${name} needs ${model.min_vram_gb} GB of GPU memory. This GPU has ${memory} GB.`,
          tag: `Needs ${model.min_vram_gb} GB GPU`,
        };
      }
      const residentNeed = gpu?.type === 'rocm' ? 6 * GIB : Math.floor(5.15 * GIB);
      const gpuFree = gpu?.free_memory ?? 0;
      const needsOffload =
        gpuFree > 0 ? gpuFree < residentNeed : memory > 0 && memory * GIB <= residentNeed;
      if (needsOffload) {
        if (installed > 0 && installed <= 8) {
          return {
            reason:
              availableRam > 0
                ? `VOSR 2.0 needs 8 GB of free RAM. ${formatAvailableGb(availableRam)} GB is free now. Use ${alternative}.`
                : `VOSR 2.0 needs 8 GB of free RAM. Use ${alternative}.`,
            tag: 'Needs 8 GB RAM',
          };
        }
        if (availableRam > 0 && availableRam < 8 * GIB) {
          return {
            reason: `VOSR 2.0 needs 8 GB of free RAM. ${formatAvailableGb(availableRam)} GB is free now. Use ${alternative}.`,
            tag: 'Needs 8 GB free RAM',
          };
        }
      }
    }
  }
  if (deviceId === 'mps') {
    const needed = model.min_unified_memory_gb;
    return installed > 0 && installed < needed
      ? {
          reason: `${name} needs ${needed} GB of memory. This Mac has ${installed} GB.`,
          tag: `Needs ${needed} GB memory`,
        }
      : undefined;
  }
  if (/^cuda(?::\d+)?$/.test(deviceId)) {
    const needed = model.min_vram_gb;
    const gpu = capabilities.devices.find((device) => device.id === deviceId);
    const memory = gpu ? Math.round(gpu.total_memory / GIB) : 0;
    if (needed > 0 && memory > 0 && memory < needed) {
      return {
        reason: `${name} needs ${needed} GB of GPU memory. This GPU has ${memory} GB.`,
        tag: `Needs ${needed} GB GPU`,
      };
    }
    const residentPeak = model.peak_vram_bytes ?? 0;
    const gpuFree = gpu?.free_memory ?? 0;
    const needsStream =
      model.engine_kind === 'kandinsky_sr' &&
      residentPeak > 0 &&
      (gpuFree > 0 ? gpuFree < residentPeak : memory > 0 && memory * GIB < residentPeak);
    if (needsStream && installed > 0 && installed <= 8) {
      return {
        reason:
          availableRam > 0
            ? `${name} needs more free RAM to stream on this GPU. ${formatAvailableGb(availableRam)} GB is free now. Use ${alternative}.`
            : `${name} needs more free RAM to stream on this GPU. Use ${alternative}.`,
        tag: 'Needs more RAM',
      };
    }
    return undefined;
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
          tag: `Needs ${needed} GB RAM`,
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
export function creativityNote(
  primaryParams: Record<string, number | boolean> | undefined,
): string {
  const value = creativityOf(primaryParams);
  if (value === CREATIVITY_DEFAULT) return '';
  return CREATIVITY_STOPS.some((stop) => stop.value === value)
    ? creativityLabel(value)
    : `creativity ${value}`;
}

/** What a photo bundle needs on `deviceId`: `needs 4 GB of GPU memory`, `needs 16 GB of
 * memory` on a Mac, `not on the CPU`, `not on this device` elsewhere. */
export function photoModelNeeds(model: PhotoBundle, deviceId: string): string {
  if (deviceId === 'mps')
    return model.min_unified_memory_gb
      ? `needs ${model.min_unified_memory_gb} GB of memory`
      : 'unavailable on Mac';
  if (/^cuda(?::\d+)?$/.test(deviceId)) return `needs ${model.min_vram_gb} GB of GPU memory`;
  return deviceId === 'cpu' && model.gpu_only ? 'not on the CPU' : 'not on this device';
}

/** The need on `deviceId` as the library's Needs line prints it: `4 GB GPU memory`,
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
  includeSoon = false,
): CatalogVideoModel[] {
  if (task !== 'upscale' && task !== 'denoise') return [];
  const source = includeSoon ? (catalog.photo_models ?? []) : available(catalog.photo_models ?? []);
  return source.filter(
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
