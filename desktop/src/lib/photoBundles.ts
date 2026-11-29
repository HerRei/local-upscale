import type {
  CapabilityInfo,
  CatalogManifest,
  CatalogVideoModel,
  EngineInfo,
  TaskKind,
} from './types';

/**
 * Photo models that come as bundles (`catalog.photo_models`: Kandinsky ImageSR 2.0, Labs).
 * The engine admits a job from the same numbers (`admit` in `core/kandinsky_sr.py`); these
 * helpers let the window say so before a start.
 */

const GIB = 1024 ** 3;

/** The engine feature that runs photo bundles. */
export const PHOTO_BUNDLE_FEATURE = 'image_kandinsky_sr';
/** Kandinsky ImageSR's creativity: 0 keeps closest to the photo, 8 invents most. */
export const CREATIVITY_PARAM = 'creativity';
export const CREATIVITY_MIN = 0;
export const CREATIVITY_MAX = 8;
/** The release default (`model_index.json` one_step_t_by_factor). */
export const CREATIVITY_DEFAULT = 4;

type PhotoBundle = Pick<
  CatalogVideoModel,
  'name' | 'min_unified_memory_gb' | 'min_vram_gb' | 'peak_memory_bytes' | 'gpu_only'
>;
type Engine = Pick<EngineInfo, 'features'> | null | undefined;
type Capabilities = Pick<CapabilityInfo, 'devices' | 'system_ram_total'>;

/** Why a photo bundle cannot run here: the sentence for the details, the words for the list. */
export interface PhotoBundleUnavailable {
  reason: string;
  tag: string;
}

/** Photo bundles offered as upscale models: photos in Upscale only. */
export function photoModelsForJob(
  catalog: Pick<CatalogManifest, 'photo_models'>,
  task: TaskKind | '',
): CatalogVideoModel[] {
  return task === 'upscale' ? (catalog.photo_models ?? []) : [];
}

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
  if (!engine.features.includes(PHOTO_BUNDLE_FEATURE))
    return {
      reason: `This installation cannot run ${name}. Update LocalSR or choose another model.`,
      tag: 'Unavailable',
    };
  const installed = Math.round(capabilities.system_ram_total / GIB);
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
