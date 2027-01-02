import { available, isComingSoon } from './comingSoon';
import { formatNumber, translate, type Translator } from './i18n';
import { modelDescription, modelSummary } from './modelCopy';
import { formatRefusal } from './refusals';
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
  | 'model_id'
  | 'engine_kind'
  | 'min_unified_memory_gb'
  | 'min_vram_gb'
  | 'min_rocm_vram_gb'
  | 'unsupported_backends'
>;
type Engine =
  (Pick<EngineInfo, 'video_engines'> & Partial<Pick<EngineInfo, 'features'>>) | null | undefined;
type Capabilities = Pick<CapabilityInfo, 'devices' | 'system_ram_total'> &
  Partial<Pick<CapabilityInfo, 'system_ram_available'>>;

/** Why a video model cannot run here. */
export interface VideoUnavailable {
  /** The full sentence, for the details pane and the warning when this model is chosen. */
  reason: string;
  /** The few words that mark the model in the library list. */
  tag: string;
}

const videoMemoryShortages = new WeakSet<VideoUnavailable>();

/** True when a video refusal is caused by a memory shortage (downloadable to move elsewhere). */
export function isVideoTooHeavy(entry: VideoUnavailable | undefined): boolean {
  return Boolean(entry && videoMemoryShortages.has(entry));
}

/** Live ×2 (Labs): whole frames on the Neural Engine, streamed (`core/live_video.py`). */
export const LIVE_ENGINE_KIND = 'live_ane';
/** The engine runs Live ×2, so Settings › Labs can offer its switch (`catalog.rs`). */
export const LIVE_LABS_FEATURE = 'video_live_ane_labs';

/** An engine's name in running text; one this version does not know keeps its catalog id. */
export function videoEngineName(kind: string): string {
  return kind === 'seedvr2'
    ? 'SeedVR2'
    : kind === 'flashvsr'
      ? 'FlashVSR'
      : kind === 'kandinsky_vsr'
        ? 'Kandinsky VSR'
        : kind === LIVE_ENGINE_KIND
          ? 'Live ×2'
          : kind;
}

/** The two ways a video is upscaled, as the "?" tips next to those words explain them. */
const FRAME_BY_FRAME_TIP =
  'Frame by frame: upscales each frame on its own. Fast, with occasional shimmer on fine detail in motion.';
const SEVERAL_FRAMES_TIP =
  'Several frames at once: reads neighbouring frames together so detail stays steadier in motion. Much slower, and experimental (Labs).';

export function frameByFrameTip(tr: Translator = translate): string {
  return tr('modelLibrary.video.frameByFrameTip');
}

export function severalFramesTip(tr: Translator = translate): string {
  return tr('modelLibrary.video.severalFramesTip');
}

/** Live ×2 (Labs) runs frame by frame on the Neural Engine, not on several frames at once. */
export function isLiveVideo(model: { engine_kind?: string } | null | undefined): boolean {
  return model?.engine_kind === LIVE_ENGINE_KIND;
}

/** The help text for a video model: Live ×2 has its own, the others read several frames. */
export function videoModelTip(
  model: { engine_kind?: string } | null | undefined,
  tr: Translator = translate,
): string {
  return isLiveVideo(model) ? tr('modelLibrary.video.liveTip') : severalFramesTip(tr);
}

/** Catalog name before the tier suffix (` — Labs`). */
export function videoModelShortName(model: Pick<CatalogVideoModel, 'name'>): string {
  return model.name.split(' — ')[0];
}

/** Short row summary: the catalog summary when set, otherwise the first sentence of the description. */
export function videoModelSummary(
  model: Pick<CatalogVideoModel, 'summary' | 'description'> &
    Partial<Pick<CatalogVideoModel, 'model_id'>>,
  tr: Translator = translate,
): string {
  const summary = model.model_id
    ? modelSummary({ model_id: model.model_id, summary: model.summary }, tr)
    : (model.summary?.trim() ?? '');
  if (summary) return summary;
  const description = (
    model.model_id
      ? modelDescription({ model_id: model.model_id, description: model.description }, tr)
      : model.description
  ).trim();
  // A Chinese or Japanese full stop ends a sentence without a space after it.
  const sentence = description.match(/^.+?(?:[.!?](?=\s|$)|[。！？])/);
  return sentence ? sentence[0] : description;
}

/**
 * Summary of a family row in the model library (one row for several sizes): a member's summary,
 * or the first sentence of the first member, without the size's quantisation ("…, Q8").
 */
export function videoFamilySummary(
  members: readonly (Pick<CatalogVideoModel, 'summary' | 'description'> &
    Partial<Pick<CatalogVideoModel, 'model_id'>>)[],
  tr: Translator = translate,
): string {
  const first = members[0];
  if (!first) return '';
  const summaryMember = members.find((m) => m.summary?.trim());
  const raw = summaryMember
    ? summaryMember.model_id
      ? modelSummary({ model_id: summaryMember.model_id, summary: summaryMember.summary }, tr)
      : (summaryMember.summary?.trim() ?? '')
    : videoModelSummary(first, tr).replace(/\b(?:Sharp\s+)?Q\d+\s+/i, '');
  return raw.replace(
    /\s*(?:[,，]\s*(?:\d+M|Q\d+\S*|BF16|FP16|FP8)|[(（]\s*(?:\d+M|Q\d+\S*|BF16|FP16|FP8)\s*[)）])(?=\s*(?:\]|$))/i,
    '',
  );
}

export const VSR_TUNING_PARAM = 'vsr_tuning';

export const VSR_TUNING_DEFAULTS = {
  vsr_compression: 0.4,
  vsr_detail: 0.5,
  vsr_sharpen: 0.3,
  vsr_noise: 0.2,
} as const;

export type VsrTuningParam = keyof typeof VSR_TUNING_DEFAULTS;

export function vsrTuningSliders(tr: Translator = translate): {
  key: VsrTuningParam;
  id: string;
  label: string;
  defaultValue: number;
}[] {
  return [
    {
      key: 'vsr_compression',
      id: 'vsr-compression',
      label: tr('modelCatalog.step.compression'),
      defaultValue: 0.4,
    },
    {
      key: 'vsr_detail',
      id: 'vsr-detail',
      label: tr('modelExample.view.detail'),
      defaultValue: 0.5,
    },
    {
      key: 'vsr_sharpen',
      id: 'vsr-sharpen',
      label: tr('videoTuning.sharpen'),
      defaultValue: 0.3,
    },
    {
      key: 'vsr_noise',
      id: 'vsr-noise',
      label: tr('benchmark.role.noise'),
      defaultValue: 0.2,
    },
  ];
}

const VSR_TUNING_SLIDERS: readonly {
  key: VsrTuningParam;
  id: string;
  label: string;
  defaultValue: number;
}[] = vsrTuningSliders();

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

/**
 * Temporal video models offered alongside frame-by-frame models in video Upscale. With
 * `includeSoon`, a coming-soon stand-in is listed only if it upscales: the same-size ones
 * (deinterlace, denoise, flicker) have their own step menus.
 */
export function videoModelsForJob(
  catalog: Pick<CatalogManifest, 'video_models'>,
  task: TaskKind | '',
  videoTask: 'upscale' | 'denoise' = 'upscale',
  includeSoon = false,
): CatalogVideoModel[] {
  return task === 'video' && videoTask !== 'denoise'
    ? includeSoon
      ? catalog.video_models.filter(
          (model) => !isComingSoon(model) || (model.scales ?? []).some((scale) => scale > 1),
        )
      : available(catalog.video_models)
    : [];
}

const unavailable = (reason: string, tag: string, tooHeavy = false): VideoUnavailable => {
  const entry: VideoUnavailable = { reason, tag };
  if (tooHeavy) videoMemoryShortages.add(entry);
  return entry;
};

/** Video-model unavailability copy kept in one place for UI gates and library rows. */
export const VIDEO_UNAVAILABLE_COPY = {
  notStarted: (engineName: string, tr: Translator = translate) =>
    tr('modelLibrary.video.unavail.notStarted', { engine: engineName }),
  notListed: (engineName: string, tr: Translator = translate) =>
    tr('modelLibrary.video.unavail.notListed', { engine: engineName }),
  flashNeedsMlx: 'FlashVSR needs the MLX runtime, which this installation does not have.',
  wrongDevice: (engineName: string, tr: Translator = translate) =>
    tr('modelLibrary.video.unavail.wrongDevice', { engine: engineName }),
  notForAppleGpu:
    'This checkpoint needs an NVIDIA or AMD graphics card. Choose another size or a frame-by-frame model.',
  notForAppleGpuTag: 'Not on Mac',
  needsMacMemory: (
    engineName: string,
    needed: number,
    installed: number,
    tr: Translator = translate,
  ) =>
    tr('modelLibrary.video.unavail.needsMacMemory', {
      engine: engineName,
      needed: formatNumber(needed, { useGrouping: false }),
      installed: formatNumber(installed, { useGrouping: false }),
    }),
  needsMacMemoryTag: (needed: number, tr: Translator = translate) =>
    tr('modelLibrary.video.unavail.needsMacTag', {
      needed: formatNumber(needed, { useGrouping: false }),
    }),
  needsGpuMemory: (
    engineName: string,
    needed: number,
    installed: number,
    tr: Translator = translate,
  ) =>
    tr('modelLibrary.video.unavail.needsGpuMemory', {
      engine: engineName,
      needed: formatNumber(needed, { useGrouping: false }),
      installed: formatNumber(installed, { useGrouping: false }),
    }),
  needsGpuMemoryTag: (needed: number, tr: Translator = translate) =>
    tr('modelLibrary.video.unavail.needsGpuTag', {
      needed: formatNumber(needed, { useGrouping: false }),
    }),
  unknownEngine: (engineName: string, tr: Translator = translate) =>
    tr('modelLibrary.video.unavail.unknownEngine', { engine: engineName }),
  fallbackSummary: 'Not available on this device.',
} as const;

function memoryRequirementIssue(
  engineName: string,
  model: VideoModel,
  capabilities: Capabilities,
  deviceId: string,
  tr: Translator,
): VideoUnavailable | undefined {
  const defaultTag = tr('performance.v3.unavailable');
  if (deviceId === 'mps') {
    if (model.unsupported_backends?.includes('mps')) {
      return unavailable(
        tr('modelLibrary.video.unavail.notForAppleGpu'),
        tr('modelLibrary.video.unavail.notForAppleGpuTag'),
      );
    }
    const needed = model.min_unified_memory_gb;
    const installed = Math.round(capabilities.system_ram_total / GIB);
    if (needed > 0 && installed > 0 && installed < needed)
      return unavailable(
        VIDEO_UNAVAILABLE_COPY.needsMacMemory(engineName, needed, installed, tr),
        VIDEO_UNAVAILABLE_COPY.needsMacMemoryTag(needed, tr),
        true,
      );
    return undefined;
  }
  if (/^cuda(?::\d+)?$/.test(deviceId)) {
    if (model.unsupported_backends?.includes('cuda')) {
      return unavailable(VIDEO_UNAVAILABLE_COPY.wrongDevice(engineName, tr), defaultTag);
    }
    const cudaDevice = capabilities.devices.find((device) => device.id === deviceId);
    const needed =
      cudaDevice?.type === 'rocm' && (model.min_rocm_vram_gb ?? 0) > 0
        ? model.min_rocm_vram_gb!
        : model.min_vram_gb;
    const installed = cudaDevice ? Math.round(cudaDevice.total_memory / GIB) : 0;
    if (needed > 0 && installed > 0 && installed < needed)
      return unavailable(
        VIDEO_UNAVAILABLE_COPY.needsGpuMemory(engineName, needed, installed, tr),
        VIDEO_UNAVAILABLE_COPY.needsGpuMemoryTag(needed, tr),
        true,
      );
    return undefined;
  }
  return unavailable(VIDEO_UNAVAILABLE_COPY.wrongDevice(engineName, tr), defaultTag);
}

/**
 * Why a catalog video model cannot run here, or undefined when it can. The worker has to list
 * the model's engine, and the chosen device has to suit that engine.
 */
function liveMemoryIssue(
  name: string,
  capabilities: Capabilities,
  deviceId: string,
  gpuFloor: number,
  hostFloor: number,
  macFloor: number,
  tr: Translator,
): VideoUnavailable | undefined {
  const freeRam = capabilities.system_ram_available ?? 0;
  const freeGpu = capabilities.devices.find((device) => device.id === deviceId)?.free_memory ?? 0;
  const alternative = tr('modelLibrary.alternative.perFrame');
  const cuda = /^cuda(?::\d+)?$/.test(deviceId);
  const refusal =
    cuda && freeGpu > 0 && freeGpu < gpuFloor * GIB
      ? { kind: 'busy_gpu' as const, neededBytes: gpuFloor * GIB, freeBytes: freeGpu }
      : cuda && freeRam > 0 && freeRam < hostFloor * GIB
        ? { kind: 'host_shortage' as const, neededBytes: hostFloor * GIB, freeBytes: freeRam }
        : deviceId === 'mps' && macFloor > 0 && freeRam > 0 && freeRam < macFloor * GIB
          ? { kind: 'busy_mac' as const, neededBytes: macFloor * GIB, freeBytes: freeRam }
          : undefined;
  return (
    refusal &&
    unavailable(
      formatRefusal({ ...refusal, model: name, alternative }, tr).message,
      tr('performance.v3.unavailable'),
      true,
    )
  );
}

/**
 * The part of the measured 1080p SeedVR2 footprint an output size needs, at most all: the
 * engine's `_seedvr2_share_of_1080p` (src/localsr/core/video_memory.py). Unknown size: all.
 */
export function seedvr2ShareOf1080p(outputSize?: { width: number; height: number }): number {
  if (!outputSize || !(outputSize.width > 0) || !(outputSize.height > 0)) return 1;
  const load = (width: number, height: number) =>
    3.5 + (2 * (Math.ceil(width / 16) * 16 * (Math.ceil(height / 16) * 16))) / (1280 * 720);
  return Math.min(1, load(outputSize.width, outputSize.height) / load(1920, 1080));
}

/** Whether a `width` × `height` video fits a Live ×2 program (up to 720p, either way up). */
export function liveFits(width: number, height: number): boolean {
  if (!(width > 0) || !(height > 0)) return true;
  return (width <= 1280 && height <= 720) || (width <= 720 && height <= 1280);
}

export function videoModelUnavailable(
  model: VideoModel,
  engine: Engine,
  capabilities: Capabilities,
  deviceId: string,
  tr: Translator = translate,
  intelMac = false,
  outputSize?: { width: number; height: number },
  sourceSize?: { width: number; height: number },
): VideoUnavailable | undefined {
  const defaultTag = tr('performance.v3.unavailable');
  const listed = engine?.video_engines.includes(model.engine_kind) === true;
  if (intelMac && engine && !listed) {
    return unavailable(tr('common.notInIntelMacEdition'), defaultTag);
  }
  if (model.engine_kind === 'seedvr2') {
    if (!listed) return unavailable(VIDEO_UNAVAILABLE_COPY.notListed('SeedVR2', tr), defaultTag);
    const issue = memoryRequirementIssue('SeedVR2', model, capabilities, deviceId, tr);
    if (issue) return issue;
    const hostFloor = model.model_id.includes('7b')
      ? 11.3
      : model.model_id.includes('q4')
        ? 7.1
        : 10;
    // The CUDA floors were measured at 1080p; the engine gives smaller outputs their share.
    const share = seedvr2ShareOf1080p(outputSize);
    // On Apple Silicon, system_ram_available is a startup snapshot of raw reclaimable pages
    // without macOS VM compression/swap headroom, whereas the worker checks live
    // macos_obtainable_memory() at preview/job start (#356). Defer transient Mac headroom to
    // the worker whenever installed RAM can physically fit the model, while still refusing
    // models like full FP16 3B on 16/18 GB Macs whose working set cannot reach 13.1 GB.
    const macFloor = model.model_id.includes('7b')
      ? 11.3
      : model.model_id.includes('q4')
        ? 8.8
        : 13.1;
    const installedMacGb = Math.round(capabilities.system_ram_total / GIB);
    const enforceableMacFloor =
      deviceId === 'mps' && installedMacGb > 0 && installedMacGb * 0.72 >= macFloor ? 0 : macFloor;
    return liveMemoryIssue(
      'SeedVR2',
      capabilities,
      deviceId,
      Math.max(6.5, model.min_vram_gb * 0.75) * share,
      hostFloor * share,
      enforceableMacFloor,
      tr,
    );
  }
  if (model.engine_kind === 'flashvsr') {
    if (!engine) return unavailable(VIDEO_UNAVAILABLE_COPY.notStarted('FlashVSR', tr), defaultTag);
    const appleGpu = capabilities.devices.some((device) => device.id === 'mps');
    const isCuda = /^cuda(?::\d+)?$/.test(deviceId);
    if (appleGpu && model.unsupported_backends?.includes('mps')) {
      // FlashVSR+ Turbo and Base are one-size families: point to another model, not a size.
      return unavailable(
        tr('modelLibrary.video.unavail.notForAppleGpuModel'),
        tr('modelLibrary.video.unavail.notForAppleGpuTag'),
      );
    }
    if (!listed) {
      if (appleGpu) {
        // The Apple GPU's own total is the share PyTorch recommends, not what the Mac has: the
        // engine's limit is the Mac's unified memory. An unknown size is left to the engine.
        const needed = model.min_unified_memory_gb;
        const installed = Math.round(capabilities.system_ram_total / GIB);
        if (needed > 0 && installed > 0 && installed < needed)
          return unavailable(
            VIDEO_UNAVAILABLE_COPY.needsMacMemory('FlashVSR', needed, installed, tr),
            VIDEO_UNAVAILABLE_COPY.needsMacMemoryTag(needed, tr),
            true,
          );
        return unavailable(tr('modelLibrary.video.unavail.flashNeedsMlx'), defaultTag);
      }
      return unavailable(VIDEO_UNAVAILABLE_COPY.notListed('FlashVSR', tr), defaultTag);
    }
    if (deviceId === 'mps' || isCuda) {
      return (
        memoryRequirementIssue('FlashVSR', model, capabilities, deviceId, tr) ??
        liveMemoryIssue('FlashVSR', capabilities, deviceId, 9, 0, 5, tr)
      );
    }
    if (appleGpu) {
      const needed = model.min_unified_memory_gb;
      const installed = Math.round(capabilities.system_ram_total / GIB);
      if (needed > 0 && installed > 0 && installed < needed)
        return unavailable(
          VIDEO_UNAVAILABLE_COPY.needsMacMemory('FlashVSR', needed, installed, tr),
          VIDEO_UNAVAILABLE_COPY.needsMacMemoryTag(needed, tr),
          true,
        );
    }
    return unavailable(VIDEO_UNAVAILABLE_COPY.wrongDevice('FlashVSR', tr), defaultTag);
  }
  if (model.engine_kind === 'kandinsky_vsr') {
    if (!engine)
      return unavailable(VIDEO_UNAVAILABLE_COPY.notStarted('Kandinsky VSR', tr), defaultTag);
    if (!listed)
      return unavailable(VIDEO_UNAVAILABLE_COPY.notListed('Kandinsky VSR', tr), defaultTag);
    return (
      memoryRequirementIssue('Kandinsky VSR', model, capabilities, deviceId, tr) ??
      liveMemoryIssue('Kandinsky VSR', capabilities, deviceId, 2.6, 2.25, 5.9, tr)
    );
  }
  if (model.engine_kind === LIVE_ENGINE_KIND) {
    if (!engine) return unavailable(VIDEO_UNAVAILABLE_COPY.notStarted('Live ×2', tr), defaultTag);
    if (!listed)
      // The host hides the engine while the Labs switch is off; elsewhere it never runs.
      return engine.features?.includes(LIVE_LABS_FEATURE)
        ? unavailable(
            tr('modelLibrary.video.unavail.liveLabsOff'),
            tr('modelLibrary.video.unavail.liveLabsOffTag'),
          )
        : unavailable(tr('modelLibrary.video.unavail.liveNeedsAppleSilicon'), defaultTag);
    if (deviceId !== 'mps')
      return unavailable(VIDEO_UNAVAILABLE_COPY.wrongDevice('Live ×2', tr), defaultTag);
    // Its Neural Engine programs take 1280×720 or 720×1280 (live_video.program_shape).
    if (sourceSize && !liveFits(sourceSize.width, sourceSize.height))
      return unavailable(
        tr('modelLibrary.video.unavail.liveTooLarge', {
          width: sourceSize.width,
          height: sourceSize.height,
        }),
        tr('modelLibrary.video.unavail.liveTooLargeTag'),
      );
    return undefined;
  }
  return listed
    ? undefined
    : unavailable(
        VIDEO_UNAVAILABLE_COPY.unknownEngine(videoEngineName(model.engine_kind), tr),
        defaultTag,
      );
}

/**
 * Representative explanation when no temporal video model can run on `deviceId`: prefers the
 * lowest memory requirement among listed models so a small GPU sees "Needs 8 GB", not 16 GB.
 */
export function videoUnavailableSummary(
  models: readonly VideoModel[],
  availability: Record<string, VideoUnavailable | undefined>,
  deviceId: string,
  tr: Translator = translate,
): string {
  if (models.length === 0) return '';
  let picked: VideoModel | undefined;
  if (/^cuda(?::\d+)?$/.test(deviceId)) {
    picked = [...models]
      .filter((model) => model.min_vram_gb > 0 && !model.unsupported_backends?.includes('cuda'))
      .sort((left, right) => left.min_vram_gb - right.min_vram_gb)[0];
  } else if (deviceId === 'mps') {
    picked = [...models]
      .filter(
        (model) => model.min_unified_memory_gb > 0 && !model.unsupported_backends?.includes('mps'),
      )
      .sort((left, right) => left.min_unified_memory_gb - right.min_unified_memory_gb)[0];
  }
  const target = picked ?? models[0];
  return (
    availability[target.model_id]?.reason ??
    availability[models[0].model_id]?.reason ??
    tr('modelLibrary.video.unavail.fallbackSummary')
  );
}

export function videoAvailability(
  models: VideoModel[],
  engine: Engine,
  capabilities: Capabilities,
  deviceId: string,
  tr: Translator = translate,
  intelMac = false,
  outputSize?: { width: number; height: number },
  sourceSize?: { width: number; height: number },
): Record<string, VideoUnavailable | undefined> {
  const result: Record<string, VideoUnavailable | undefined> = {};
  for (const model of models) {
    result[model.model_id] = videoModelUnavailable(
      model,
      engine,
      capabilities,
      deviceId,
      tr,
      intelMac,
      outputSize,
      sourceSize,
    );
  }
  return result;
}
