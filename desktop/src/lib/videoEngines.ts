import { available } from './comingSoon';
import type {
  CapabilityInfo,
  CatalogManifest,
  CatalogVideoModel,
  EngineInfo,
  TaskKind,
} from './types';

const GIB = 1024 ** 3;

type VideoModel = Pick<
  CatalogVideoModel,
  'model_id' | 'engine_kind' | 'min_unified_memory_gb' | 'min_vram_gb'
>;
type Engine = Pick<EngineInfo, 'video_engines'> | null | undefined;
type Capabilities = Pick<CapabilityInfo, 'devices' | 'system_ram_total'>;

/** Why a video model cannot run here. */
export interface VideoUnavailable {
  /** The full sentence, for the details pane and the warning when this model is chosen. */
  reason: string;
  /** The few words that mark the model in the library list. */
  tag: string;
}

/** An engine's name in running text; one this version does not know keeps its catalog id. */
export function videoEngineName(kind: string): string {
  return kind === 'seedvr2'
    ? 'SeedVR2'
    : kind === 'flashvsr'
      ? 'FlashVSR'
      : kind === 'kandinsky_vsr'
        ? 'Kandinsky VSR'
        : kind;
}

/** The two ways a video is upscaled, as the "?" tips next to those words explain them. */
export const FRAME_BY_FRAME_TIP =
  'Frame by frame: upscales each frame on its own. Fast, with occasional shimmer on fine detail in motion.';
export const SEVERAL_FRAMES_TIP =
  'Several frames at once: reads neighbouring frames together so detail stays steadier in motion. Much slower, and experimental (Labs).';

/** Catalog name before the tier suffix (` — Labs`). */
export function videoModelShortName(model: Pick<CatalogVideoModel, 'name'>): string {
  return model.name.split(' — ')[0];
}

/** Short row summary: the catalog summary when set, otherwise the first sentence of the description. */
export function videoModelSummary(
  model: Pick<CatalogVideoModel, 'summary' | 'description'>,
): string {
  const summary = model.summary?.trim();
  if (summary) return summary;
  const description = model.description.trim();
  const sentence = description.match(/^.+?[.!?](?=\s|$)/);
  return sentence ? sentence[0] : description;
}

export const VSR_TUNING_PARAM = 'vsr_tuning';

export const VSR_TUNING_DEFAULTS = {
  vsr_compression: 0.4,
  vsr_detail: 0.5,
  vsr_sharpen: 0.3,
  vsr_noise: 0.2,
} as const;

export type VsrTuningParam = keyof typeof VSR_TUNING_DEFAULTS;

export const VSR_TUNING_SLIDERS: readonly {
  key: VsrTuningParam;
  id: string;
  label: string;
  defaultValue: number;
}[] = [
  { key: 'vsr_compression', id: 'vsr-compression', label: 'Compression', defaultValue: 0.4 },
  { key: 'vsr_detail', id: 'vsr-detail', label: 'Detail', defaultValue: 0.5 },
  { key: 'vsr_sharpen', id: 'vsr-sharpen', label: 'Sharpen', defaultValue: 0.3 },
  { key: 'vsr_noise', id: 'vsr-noise', label: 'Noise', defaultValue: 0.2 },
];

/** Whether a multi-frame video model keeps Motion & timing and Clean up & detail visible (C7). */
export function keepsSteps(model: Pick<CatalogVideoModel, 'keeps_steps'> | undefined): boolean {
  return model?.keeps_steps === true;
}

/** Whether a multi-frame video model declares `vsr_tuning` controls (C7). */
export function takesTuning(model: Pick<CatalogVideoModel, 'parameters'> | undefined): boolean {
  return Boolean(model?.parameters?.includes(VSR_TUNING_PARAM));
}

/** Whether the active temporal video model hides the Motion & timing and Clean up & detail sections. */
export function hidesVideoSteps(
  usingTemporalVideo: boolean,
  model: Pick<CatalogVideoModel, 'keeps_steps'> | undefined,
): boolean {
  return usingTemporalVideo && !keepsSteps(model);
}

/** Whether VSR tuning is in Automatic mode (default true). */
export function vsrAutoOf(primaryParams: Record<string, number | boolean> | undefined): boolean {
  return primaryParams?.vsr_auto !== false;
}

/** Stored 0..1 amount for a VSR tuning slider, falling back to its spec default. */
export function vsrAmountOf(
  primaryParams: Record<string, number | boolean> | undefined,
  key: VsrTuningParam,
): number {
  const value = primaryParams?.[key];
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1
    ? value
    : VSR_TUNING_DEFAULTS[key];
}

/** Temporal video models offered alongside frame-by-frame models in video Upscale. */
export function videoModelsForJob(
  catalog: Pick<CatalogManifest, 'video_models'>,
  task: TaskKind | '',
  videoTask: 'upscale' | 'denoise' = 'upscale',
  includeSoon = false,
): CatalogVideoModel[] {
  return task === 'video' && videoTask !== 'denoise'
    ? includeSoon
      ? [...catalog.video_models]
      : available(catalog.video_models)
    : [];
}

const unavailable = (reason: string, tag = 'Unavailable'): VideoUnavailable => ({ reason, tag });

/**
 * Why a catalog video model cannot run here, or undefined when it can. The worker has to list
 * the model's engine, and the chosen device has to suit that engine.
 */
export function videoModelUnavailable(
  model: VideoModel,
  engine: Engine,
  capabilities: Capabilities,
  deviceId: string,
): VideoUnavailable | undefined {
  const listed = engine?.video_engines.includes(model.engine_kind) === true;
  if (model.engine_kind === 'seedvr2') {
    if (!listed)
      return unavailable(
        'This installation supports frame-by-frame models. SeedVR2 requires a compatible CUDA, ROCm or Metal engine.',
      );
    return /^(directml|xpu|openvino)(:|$)/.test(deviceId)
      ? unavailable(
          'SeedVR2 cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.',
        )
      : undefined;
  }
  if (model.engine_kind === 'flashvsr') {
    if (!engine) return unavailable('FlashVSR is unavailable until the engine has started.');
    const appleGpu = capabilities.devices.some((device) => device.id === 'mps');
    const isCuda = /^cuda(?::\d+)?$/.test(deviceId);
    if (!listed) {
      if (appleGpu) {
        // The Apple GPU's own total is the share PyTorch recommends, not what the Mac has: the
        // engine's limit is the Mac's unified memory. An unknown size is left to the engine.
        const needed = model.min_unified_memory_gb;
        const installed = Math.round(capabilities.system_ram_total / GIB);
        if (installed > 0 && installed < needed)
          return unavailable(
            `FlashVSR needs ${needed} GB of memory. This Mac has ${installed} GB.`,
            `Needs ${needed} GB memory`,
          );
        return unavailable(
          'FlashVSR needs the MLX runtime, which this installation does not have.',
        );
      }
      return unavailable(
        'This installation supports frame-by-frame models. FlashVSR requires a compatible CUDA, ROCm or Metal engine.',
      );
    }
    if (deviceId === 'mps') {
      const needed = model.min_unified_memory_gb;
      const installed = Math.round(capabilities.system_ram_total / GIB);
      if (installed > 0 && installed < needed)
        return unavailable(
          `FlashVSR needs ${needed} GB of memory. This Mac has ${installed} GB.`,
          `Needs ${needed} GB memory`,
        );
      return undefined;
    }
    if (isCuda) {
      const needed = model.min_vram_gb;
      const cudaDevice = capabilities.devices.find((device) => device.id === deviceId);
      const installed = cudaDevice ? Math.round(cudaDevice.total_memory / GIB) : 0;
      if (needed > 0 && installed > 0 && installed < needed)
        return unavailable(
          `FlashVSR needs ${needed} GB of GPU memory. This GPU has ${installed} GB.`,
          `Needs ${needed} GB GPU`,
        );
      return undefined;
    }
    if (appleGpu) {
      const needed = model.min_unified_memory_gb;
      const installed = Math.round(capabilities.system_ram_total / GIB);
      if (installed > 0 && installed < needed)
        return unavailable(
          `FlashVSR needs ${needed} GB of memory. This Mac has ${installed} GB.`,
          `Needs ${needed} GB memory`,
        );
    }
    return unavailable(
      'FlashVSR cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.',
    );
  }
  if (model.engine_kind === 'kandinsky_vsr') {
    if (!engine) return unavailable('Kandinsky VSR is unavailable until the engine has started.');
    if (!listed)
      return unavailable(
        'This installation supports frame-by-frame models. Kandinsky VSR requires a compatible CUDA, ROCm or Metal engine.',
      );
    if (deviceId === 'mps') {
      const needed = model.min_unified_memory_gb;
      const installed = Math.round(capabilities.system_ram_total / GIB);
      if (installed > 0 && installed < needed)
        return unavailable(
          `Kandinsky VSR needs ${needed} GB of memory. This Mac has ${installed} GB.`,
          `Needs ${needed} GB memory`,
        );
      return undefined;
    }
    if (/^cuda(?::\d+)?$/.test(deviceId)) {
      const needed = model.min_vram_gb;
      const cudaDevice = capabilities.devices.find((device) => device.id === deviceId);
      const installed = cudaDevice ? Math.round(cudaDevice.total_memory / GIB) : 0;
      if (needed > 0 && installed > 0 && installed < needed)
        return unavailable(
          `Kandinsky VSR needs ${needed} GB of GPU memory. This GPU has ${installed} GB.`,
          `Needs ${needed} GB GPU`,
        );
      return undefined;
    }
    return unavailable(
      'Kandinsky VSR cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.',
    );
  }
  return listed
    ? undefined
    : unavailable(`This installation cannot run ${videoEngineName(model.engine_kind)}.`);
}

export function videoAvailability(
  models: VideoModel[],
  engine: Engine,
  capabilities: Capabilities,
  deviceId: string,
): Record<string, VideoUnavailable | undefined> {
  const result: Record<string, VideoUnavailable | undefined> = {};
  for (const model of models) {
    result[model.model_id] = videoModelUnavailable(model, engine, capabilities, deviceId);
  }
  return result;
}
