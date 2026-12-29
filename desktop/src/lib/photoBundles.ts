import { available } from './comingSoon';
import { formatNumber, translate, type Translator } from './i18n';
import type {
  CapabilityInfo,
  CatalogManifest,
  CatalogVideoModel,
  DeviceInfo,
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

const MIB = 1024 ** 2;
const GIB = 1024 ** 3;

/** The engine feature that runs photo bundles. */
export const PHOTO_BUNDLE_FEATURE = 'image_kandinsky_sr';
const VOSR_FEATURE = 'image_vosr';
export const STEPPE_ENGINE_KIND = 'steppe';
export const STEPPE_FEATURE = 'image_steppe';
/** Recover (Labs): SeedVR2-3B Q4 on single photos (`core/seedvr2_photo.py`). */
export const RECOVER_MODEL_ID = 'seedvr2_recover_3b_q4';
export const RECOVER_ENGINE_KIND = 'seedvr2_photo';
/** The host lists this only while the user's switch in Settings › Labs is on. */
export const RECOVER_FEATURE = 'image_seedvr2_recover';
/** The host lists this wherever the engine runs Recover: the Labs switch can be offered. */
export const RECOVER_LABS_FEATURE = 'image_seedvr2_recover_labs';

/** Kandinsky ImageSR 2.0 Flash (Labs): the 2B one-step photo model, a family of its own. */
export const FLASH_FAMILY = 'kandinsky_imagesr_2_flash';
/** The host lists this only while the user's switch in Settings › Labs is on. */
export const FLASH_FEATURE = 'image_kandinsky_sr_flash';
/** The host lists this wherever the engine runs Flash: the Labs switch can be offered. */
export const FLASH_LABS_FEATURE = 'image_kandinsky_sr_flash_labs';

function bundleFeature(
  model: Pick<CatalogVideoModel, 'engine_kind'> & { family?: string },
): string {
  if (model.engine_kind === RECOVER_ENGINE_KIND) return RECOVER_FEATURE;
  if (model.engine_kind === STEPPE_ENGINE_KIND) return STEPPE_FEATURE;
  if (model.family === FLASH_FAMILY) return FLASH_FEATURE;
  return model.engine_kind === 'vosr' ? VOSR_FEATURE : PHOTO_BUNDLE_FEATURE;
}

/**
 * Where Recover's time is not measured on this kind of hardware, a note that says so: AMD
 * cards other than the Radeon VII (the RX 9060 XT was not measured). Macs are timed (an M1 Pro,
 * lane 441). Empty for other models and measured hardware.
 */
export function recoverTimeNote(
  modelId: string,
  device: Pick<DeviceInfo, 'type' | 'name'> | null | undefined,
  tr: Translator = translate,
): string {
  if (modelId !== RECOVER_MODEL_ID || !device) return '';
  const type = device.type.toLowerCase();
  if (type === 'rocm' && !/radeon vii\b/i.test(device.name))
    return tr('modelLibrary.photoBundle.recover.amdNotTimed');
  return '';
}
/** Kandinsky ImageSR's creativity: 0 keeps closest to the photo, 8 invents most. */
export const CREATIVITY_PARAM = 'creativity';
/** Optional TAEF1 preview-patch decoder parameter for Kandinsky ImageSR bundles. */
export const FAST_PREVIEW_DECODER_PARAM = 'fast_preview_decoder';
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
  Partial<
    Pick<
      CatalogVideoModel,
      'model_id' | 'unsupported_backends' | 'installed' | 'family' | 'quantized'
    >
  >;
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
  /** True on the Intel Mac Labs edition, where omitted features use edition-specific wording. */
  intelMac?: boolean;
}

/** Why a photo bundle cannot run here: the sentence for the details, the words for the list. */
export interface PhotoBundleUnavailable {
  reason: string;
  tag: string;
  /** An extra variant this device can never run (and has not installed): the library leaves it
   * out of the family instead of listing a size that only says "Not on this device". */
  hidden?: boolean;
}

/** A variant for AMD cards only (catalog `unsupported_backends` names Apple and NVIDIA). It is
 * an extra next to the family's default size: it sorts last and is never the representative. */
export function isExtraVariant(model: Pick<CatalogVideoModel, 'unsupported_backends'>): boolean {
  const backends = model.unsupported_backends ?? [];
  return backends.includes('mps') && backends.includes('cuda');
}

const memoryShortageEntries = new WeakSet<PhotoBundleUnavailable>();

function photoUnavailable(reason: string, tag: string, tooHeavy = false): PhotoBundleUnavailable {
  const entry: PhotoBundleUnavailable = { reason, tag };
  if (tooHeavy) memoryShortageEntries.add(entry);
  return entry;
}

/** True when a photo bundle refusal is caused by a memory/RAM shortage (downloadable to move elsewhere). */
export function isPhotoBundleTooHeavy(entry: PhotoBundleUnavailable | undefined): boolean {
  return Boolean(entry && memoryShortageEntries.has(entry));
}

function formatNeedGb(bytes: number): string {
  const tenths = Math.ceil((Math.max(0, bytes) * 10) / GIB);
  return tenths % 10 === 0
    ? formatNumber(tenths / 10, { useGrouping: false })
    : formatNumber(tenths / 10, {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
        useGrouping: false,
      });
}

function formatAvailableGb(bytes: number): string {
  const tenths = Math.floor((Math.max(0, bytes) * 10) / GIB);
  return formatNumber(tenths / 10, {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
    useGrouping: false,
  });
}

/** Plan note shown when a photo bundle is selected under a reduced/offloaded plan or busy device. */
export function photoModelPlanNote(
  plan: PhotoPlanEntry | null | undefined,
  tr: Translator = translate,
): string {
  if (!plan) return '';
  if (plan.reason_code === 'device_busy_job')
    return tr('modelLibrary.photoBundle.plan.checksAtStart');
  if (!plan.admitted) return '';
  const parts: string[] = [];
  if (plan.uses_host_ram) parts.push(tr('modelLibrary.photoBundle.plan.usesHostRam'));
  else if (plan.runs_in_parts) parts.push(tr('modelLibrary.photoBundle.plan.runsInParts'));
  if (plan.may_change_seams) parts.push(tr('modelLibrary.photoBundle.plan.mayChangeSeams'));
  return parts.join(' · ');
}

/** The INT8 variant (catalog `unsupported_backends` = Apple and NVIDIA): AMD on Linux only. */
function amdOnly(name: string, tr: Translator): PhotoBundleUnavailable {
  return {
    reason: tr('modelLibrary.photoBundle.unavail.amdOnlyReason', { name }),
    tag: tr('modelLibrary.photoBundle.req.notOnDevice'),
  };
}

function unavailableFromPlan(
  name: string,
  plan: PhotoPlanEntry,
  alternative: string,
  tr: Translator,
): PhotoBundleUnavailable | undefined {
  if (plan.admitted) return undefined;
  const need = formatNeedGb(plan.required_bytes);
  const avail = formatAvailableGb(plan.available_bytes);
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  switch (plan.reason_code) {
    case 'runtime_unavailable':
      return {
        reason: tr('modelLibrary.photoBundle.unavail.runtimeReason', { name, alternative }),
        tag: tr('performance.v3.unavailable'),
      };
    case 'unsupported_cpu':
      return {
        reason: tr('modelLibrary.photoBundle.unavail.cpuOnlyReason', { name }),
        tag: tr('modelLibrary.photoBundle.req.notOnCpu'),
      };
    case 'unsupported_backend':
      return amdOnly(name, tr);
    case 'unsupported_device':
      return {
        reason: tr('modelLibrary.photoBundle.unavail.unsupportedDeviceReason', {
          name,
          alternative,
        }),
        tag: tr('modelLibrary.photoBundle.req.notOnDevice'),
      };
    case 'installed_gpu_too_small': {
      const hasGb = fmtInt(Math.round(plan.available_bytes / GIB));
      return photoUnavailable(
        tr('modelLibrary.photoBundle.unavail.gpuTooSmallReason', {
          name,
          need,
          hasGb,
          alternative,
        }),
        tr('modelLibrary.video.unavail.needsGpuTag', { needed: need }),
        true,
      );
    }
    case 'installed_mac_too_small': {
      const hasGb = fmtInt(Math.round(plan.available_bytes / GIB));
      return photoUnavailable(
        tr('modelLibrary.photoBundle.unavail.macTooSmallReason', { name, need, hasGb }),
        tr('modelLibrary.video.unavail.needsMacTag', { needed: need }),
        true,
      );
    }
    case 'busy_gpu':
      return photoUnavailable(
        tr('modelLibrary.photoBundle.unavail.busyGpuReason', {
          name,
          need,
          avail,
          alternative,
        }),
        tr('modelLibrary.photoBundle.unavail.busyGpuTag', { need }),
        true,
      );
    case 'busy_mac':
      return photoUnavailable(
        tr('modelLibrary.photoBundle.unavail.busyMacReason', {
          name,
          need,
          avail,
          alternative,
        }),
        tr('modelLibrary.photoBundle.unavail.busyMacTag', { need }),
        true,
      );
    case 'host_shortage':
      return photoUnavailable(
        tr('modelLibrary.photoBundle.unavail.hostShortageReason', {
          name,
          need,
          avail,
          alternative,
        }),
        tr('modelLibrary.photoBundle.unavail.hostShortageTag', { need }),
        true,
      );
    case 'telemetry_unavailable':
      return {
        reason: tr('modelLibrary.photoBundle.unavail.cantCheckReason', { alternative }),
        tag: tr('modelLibrary.photoBundle.unavail.cantCheckTag'),
      };
    default:
      return {
        reason: tr('modelLibrary.photoBundle.unavail.fallbackReason', { name, alternative }),
        tag: tr('performance.v3.unavailable'),
      };
  }
}

/** The three places the window offers on the 0 to 8 scale; the engine accepts every whole level. */
const CREATIVITY_STOPS: readonly { value: number; label: string; title: string }[] = [
  { value: 0, label: 'Faithful', title: 'Stays closest to the photo' },
  { value: CREATIVITY_DEFAULT, label: 'Balanced', title: 'The release default' },
  { value: CREATIVITY_MAX, label: 'Creative', title: 'Adds the most detail of its own' },
];

export function creativityStops(
  tr: Translator = translate,
): { value: number; label: string; title: string }[] {
  return [
    {
      value: 0,
      label: tr('modelLibrary.alternative.faithful'),
      title: tr('modelLibrary.creativity.faithfulTip'),
    },
    {
      value: CREATIVITY_DEFAULT,
      label: tr('modelLibrary.creativity.balanced'),
      title: tr('modelLibrary.creativity.balancedTip'),
    },
    {
      value: CREATIVITY_MAX,
      label: tr('modelLibrary.creativity.creative'),
      title: tr('modelLibrary.creativity.creativeTip'),
    },
  ];
}

/** The list head of the library and its tip: what a generative model does to a photo. */
const GENERATIVE_HEAD = 'Generative · Labs';
const GENERATIVE_BLURB = 'add detail of their own · much slower';
const GENERATIVE_TIP =
  'Draws the picture anew from the photo and invents fine detail like hair, skin, and fabric, where faces are redrawn too so they do not match the real people. GPU only. Experimental (Labs).';

export function generativeHead(tr: Translator = translate): string {
  return tr('modelLibrary.generative.head');
}

export function generativeBlurb(tr: Translator = translate): string {
  return tr('modelLibrary.generative.blurb');
}

export function generativeTip(tr: Translator = translate): string {
  return tr('modelLibrary.generative.tip');
}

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
  tr: Translator = translate,
): PhotoBundleUnavailable | undefined {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const name = model.name.split(' — ')[0];
  const alternative = options?.alternative ?? tr('modelLibrary.alternative.faithful');
  if (!engine) {
    return {
      reason: tr('modelLibrary.photoBundle.unavail.engineNotStarted', { name }),
      tag: tr('performance.v3.unavailable'),
    };
  }
  if (
    model.engine_kind === RECOVER_ENGINE_KIND &&
    !engine.features.includes(RECOVER_FEATURE) &&
    engine.features.includes(RECOVER_LABS_FEATURE)
  ) {
    return {
      reason: tr('modelLibrary.photoBundle.unavail.recoverLabsOff'),
      tag: tr('modelLibrary.photoBundle.unavail.recoverLabsOffTag'),
    };
  }
  if (
    model.family === FLASH_FAMILY &&
    !engine.features.includes(FLASH_FEATURE) &&
    engine.features.includes(FLASH_LABS_FEATURE)
  ) {
    return {
      reason: tr('modelLibrary.photoBundle.unavail.flashLabsOff'),
      tag: tr('modelLibrary.photoBundle.unavail.flashLabsOffTag'),
    };
  }
  if (!engine.features.includes(bundleFeature(model))) {
    return {
      reason: options?.intelMac
        ? tr('common.notInIntelMacEdition')
        : tr('modelLibrary.photoBundle.unavail.notSupported', { name }),
      tag: tr('performance.v3.unavailable'),
    };
  }
  const backend = capabilities.devices.find((device) => device.id === deviceId)?.type.toLowerCase();
  // An AMD-only variant is also out on the CPU and other devices the catalog does not name;
  // before the devices are known nothing is ruled out here.
  if (
    backend &&
    (model.unsupported_backends?.includes(backend) || (isExtraVariant(model) && backend !== 'rocm'))
  ) {
    return { ...amdOnly(name, tr), hidden: !model.installed };
  }
  if (options?.plan && (!model.model_id || options.plan.model_id === model.model_id)) {
    return unavailableFromPlan(name, options.plan, alternative, tr);
  }
  const installed = Math.round(capabilities.system_ram_total / GIB);
  const availableRam =
    (options?.liveAvailableRam ?? 0) > 0
      ? options!.liveAvailableRam!
      : (capabilities.system_ram_available ?? 0);
  if (
    model.engine_kind === RECOVER_ENGINE_KIND &&
    deviceId !== 'cpu' &&
    deviceId !== 'mps' &&
    !/^cuda(?::\d+)?$/.test(deviceId)
  ) {
    return {
      reason: tr('modelLibrary.photoBundle.unavail.unsupportedDeviceReason', { name, alternative }),
      tag: tr('modelLibrary.photoBundle.req.notOnDevice'),
    };
  }
  if (model.engine_kind === STEPPE_ENGINE_KIND) {
    if (deviceId === 'cpu') {
      return {
        reason: tr('modelLibrary.photoBundle.unavail.cpuOnlyReason', { name }),
        tag: tr('modelLibrary.photoBundle.req.notOnCpu'),
      };
    }
    if (!/^cuda(?::\d+)?$/.test(deviceId) && deviceId !== 'mps') {
      return {
        reason: tr('modelLibrary.photoBundle.unavail.unsupportedDeviceGpu', { name }),
        tag: tr('modelLibrary.photoBundle.req.notOnDevice'),
      };
    }
    if (/^cuda(?::\d+)?$/.test(deviceId)) {
      const gpu = capabilities.devices.find((device) => device.id === deviceId);
      const memory = gpu ? Math.round(gpu.total_memory / GIB) : 0;
      if (model.min_vram_gb > 0 && memory > 0 && memory < model.min_vram_gb) {
        const need = fmtInt(model.min_vram_gb);
        return photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.gpuTooSmallNoAlt', {
            name,
            need,
            hasGb: fmtInt(memory),
          }),
          tr('modelLibrary.video.unavail.needsGpuTag', { needed: need }),
          true,
        );
      }
      const is500m = Boolean(model.model_id?.endsWith('_500m'));
      const is100m = Boolean(model.model_id?.endsWith('_100m'));
      const compactNeed =
        gpu?.type === 'rocm'
          ? Math.floor((is500m ? 3.7 : is100m ? 2.5 : 2.2) * GIB)
          : Math.floor((is500m ? 2.85 : is100m ? 1.8 : 1.5) * GIB);
      const offloadMin =
        gpu?.type === 'rocm'
          ? Math.floor((is500m ? 2.6 : 1.8) * GIB)
          : Math.floor((is500m ? 2.2 : 1.35) * GIB);
      const gpuFree = gpu?.free_memory ?? 0;
      if (gpuFree > 0 && gpuFree < offloadMin) {
        const need = formatNeedGb(offloadMin);
        return photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.busyGpuReason', {
            name,
            need,
            avail: formatAvailableGb(gpuFree),
            alternative,
          }),
          tr('modelLibrary.photoBundle.unavail.busyGpuTag', { need }),
          true,
        );
      }
      const needsOffload =
        gpuFree > 0 ? gpuFree < compactNeed : memory > 0 && memory * GIB <= compactNeed;
      if (needsOffload && availableRam > 0 && availableRam < 4 * GIB) {
        return photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.hostShortageReason', {
            name,
            need: fmtInt(4),
            avail: formatAvailableGb(availableRam),
            alternative,
          }),
          tr('modelLibrary.photoBundle.unavail.hostShortageTag', { need: fmtInt(4) }),
          true,
        );
      }
    }
  }
  if (model.engine_kind === 'vosr') {
    if (deviceId === 'cpu') {
      return {
        reason: tr('modelLibrary.photoBundle.unavail.vosrCpu'),
        tag: tr('modelLibrary.photoBundle.req.notOnCpu'),
      };
    }
    if (!/^cuda(?::\d+)?$/.test(deviceId) && deviceId !== 'mps') {
      return {
        reason: tr('modelLibrary.photoBundle.unavail.vosrDevice'),
        tag: tr('modelLibrary.photoBundle.req.notOnDevice'),
      };
    }
    if (/^cuda(?::\d+)?$/.test(deviceId)) {
      const gpu = capabilities.devices.find((device) => device.id === deviceId);
      const memory = gpu ? Math.round(gpu.total_memory / GIB) : 0;
      if (model.min_vram_gb > 0 && memory > 0 && memory < model.min_vram_gb) {
        const need = fmtInt(model.min_vram_gb);
        return photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.gpuTooSmallNoAlt', {
            name,
            need,
            hasGb: fmtInt(memory),
          }),
          tr('modelLibrary.video.unavail.needsGpuTag', { needed: need }),
          true,
        );
      }
      const residentNeed = gpu?.type === 'rocm' ? 6 * GIB : Math.floor(5.15 * GIB);
      const gpuFree = gpu?.free_memory ?? 0;
      const needsOffload =
        gpuFree > 0 ? gpuFree < residentNeed : memory > 0 && memory * GIB <= residentNeed;
      if (needsOffload) {
        if (installed > 0 && installed <= 8) {
          return photoUnavailable(
            availableRam > 0
              ? tr('modelLibrary.photoBundle.unavail.vosrRamAvail', {
                  avail: formatAvailableGb(availableRam),
                  alternative,
                })
              : tr('modelLibrary.photoBundle.unavail.vosrRam', { alternative }),
            tr('modelLibrary.photoBundle.unavail.needsRamTag', { need: fmtInt(8) }),
            true,
          );
        }
        if (availableRam > 0 && availableRam < 8 * GIB) {
          return photoUnavailable(
            tr('modelLibrary.photoBundle.unavail.vosrRamAvail', {
              avail: formatAvailableGb(availableRam),
              alternative,
            }),
            tr('modelLibrary.photoBundle.unavail.hostShortageTag', { need: fmtInt(8) }),
            true,
          );
        }
      }
    }
  }
  if (deviceId === 'mps') {
    const needed = model.min_unified_memory_gb;
    return installed > 0 && installed < needed
      ? photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.macTooSmallReason', {
            name,
            need: fmtInt(needed),
            hasGb: fmtInt(installed),
          }),
          tr('modelLibrary.video.unavail.needsMacTag', { needed: fmtInt(needed) }),
          true,
        )
      : undefined;
  }
  if (/^cuda(?::\d+)?$/.test(deviceId)) {
    const needed = model.min_vram_gb;
    const gpu = capabilities.devices.find((device) => device.id === deviceId);
    const memory = gpu ? Math.round(gpu.total_memory / GIB) : 0;
    const flashRocmFloor = Math.floor(9.75 * GIB);
    const flashReferenceNeed = Math.floor(4.04 * GIB) + 278 * 4096 * 4096 + Math.floor(1.5 * GIB);
    if (needed > 0 && memory > 0 && memory < needed) {
      return photoUnavailable(
        tr('modelLibrary.photoBundle.unavail.gpuTooSmallNoAlt', {
          name,
          need: fmtInt(needed),
          hasGb: fmtInt(memory),
        }),
        tr('modelLibrary.video.unavail.needsGpuTag', { needed: fmtInt(needed) }),
        true,
      );
    }
    if (model.family === FLASH_FAMILY && gpu) {
      if (gpu.type === 'rocm' && gpu.total_memory > 0 && gpu.total_memory < flashRocmFloor) {
        const rocmNeed = formatNeedGb(flashRocmFloor);
        return photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.gpuTooSmallReason', {
            name,
            need: rocmNeed,
            hasGb: fmtInt(memory),
            alternative,
          }),
          tr('modelLibrary.video.unavail.needsGpuTag', { needed: rocmNeed }),
          true,
        );
      }
      if (gpu.free_memory > 0 && gpu.free_memory < flashReferenceNeed) {
        const flashNeed = formatNeedGb(flashReferenceNeed);
        return photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.busyGpuReason', {
            name,
            need: flashNeed,
            avail: formatAvailableGb(gpu.free_memory),
            alternative,
          }),
          tr('modelLibrary.photoBundle.unavail.busyGpuTag', { need: flashNeed }),
          true,
        );
      }
    }
    // On ROCm with MIOpen FIND_MODE=FAST (lanes 526/533), whole-tile 1024 px FLUX VAE decode
    // adds a 4.50 GiB im2col workspace, raising the Kandinsky 4B resident VRAM floor in
    // lowmem.py to 13824 MiB (13.5 GiB) for quantized Q8/INT8 and 17340 MiB (16.93 GiB) for BF16.
    const rocmResidentPeak =
      model.engine_kind === 'kandinsky_sr' && model.family !== FLASH_FAMILY && gpu?.type === 'rocm'
        ? (model.quantized === false ? 17340 : 13824) * MIB
        : 0;
    const residentPeak = Math.max(model.peak_vram_bytes ?? 0, rocmResidentPeak);
    const gpuFree = gpu?.free_memory ?? 0;
    // Flash never streams its blocks: the worker's plan preview says when it does not fit.
    const needsStream =
      model.engine_kind === 'kandinsky_sr' &&
      model.family !== FLASH_FAMILY &&
      residentPeak > 0 &&
      (gpuFree > 0 ? gpuFree < residentPeak : memory > 0 && memory * GIB < residentPeak);
    if (needsStream && installed > 0 && installed <= 8) {
      return photoUnavailable(
        availableRam > 0
          ? tr('modelLibrary.photoBundle.unavail.streamRamAvail', {
              name,
              avail: formatAvailableGb(availableRam),
              alternative,
            })
          : tr('modelLibrary.photoBundle.unavail.streamRamUnknown', { name, alternative }),
        tr('modelLibrary.photoBundle.unavail.needsMoreRamTag'),
        true,
      );
    }
    return undefined;
  }
  if (deviceId === 'cpu' && model.gpu_only) {
    return {
      reason: tr('modelLibrary.photoBundle.unavail.cpuOnlyReason', { name }),
      tag: tr('modelLibrary.photoBundle.req.notOnCpu'),
    };
  }
  if (deviceId === 'cpu') {
    const needed = Math.ceil(((model.peak_memory_bytes ?? 0) + 2 * GIB) / GIB);
    return installed > 0 && installed < needed
      ? photoUnavailable(
          tr('modelLibrary.photoBundle.unavail.cpuMemoryReason', {
            name,
            need: fmtInt(needed),
            installed: fmtInt(installed),
          }),
          tr('modelLibrary.photoBundle.unavail.needsRamTag', { need: fmtInt(needed) }),
          true,
        )
      : undefined;
  }
  return {
    reason: model.gpu_only
      ? tr('modelLibrary.photoBundle.unavail.unsupportedDeviceGpu', { name })
      : tr('modelLibrary.photoBundle.unavail.unsupportedDeviceCpuOrGpu', { name }),
    tag: tr('modelLibrary.photoBundle.req.notOnDevice'),
  };
}

/** `Balanced`, `Faithful`, `Creative`; a level between the stops is its number. */
export function creativityLabel(value: number): string {
  return (
    creativityStops(translate).find((stop) => stop.value === value)?.label ??
    formatNumber(value, { useGrouping: false })
  );
}

/** What the plan line adds in brackets: '' at the default, else `Faithful`, `Creative` or
 * `creativity 6` for a level a recipe brought between the stops. */
export function creativityNote(
  primaryParams: Record<string, number | boolean> | undefined,
  tr: Translator = translate,
): string {
  const value = creativityOf(primaryParams);
  if (value === CREATIVITY_DEFAULT) return '';
  const match = creativityStops(tr).find((stop) => stop.value === value);
  return match
    ? match.label
    : tr('modelLibrary.creativity.level', { value: formatNumber(value, { useGrouping: false }) });
}

/** What a photo bundle needs on `deviceId`: `needs 4 GB of GPU memory`, `needs 16 GB of
 * memory` on a Mac, `not on the CPU`, `not on this device` elsewhere. */
export function photoModelNeeds(
  model: PhotoBundle,
  deviceId: string,
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (deviceId === 'mps') {
    return model.min_unified_memory_gb
      ? tr('modelLibrary.photoBundle.needsMac', { gb: fmtInt(model.min_unified_memory_gb) })
      : tr('modelLibrary.photoBundle.needsUnavailableMac');
  }
  if (/^cuda(?::\d+)?$/.test(deviceId)) {
    return tr('modelLibrary.photoBundle.needsGpu', { gb: fmtInt(model.min_vram_gb) });
  }
  return deviceId === 'cpu' && model.gpu_only
    ? tr('modelLibrary.photoBundle.needsCpu')
    : tr('modelLibrary.photoBundle.needsDevice');
}

/** The need on `deviceId` as the library's Needs line prints it: `4 GB GPU memory`,
 * `16 GB memory`, `Not on the CPU`. */
export function photoModelRequirement(
  model: PhotoBundle,
  deviceId: string,
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (deviceId === 'mps') {
    return model.min_unified_memory_gb
      ? tr('modelLibrary.fact.memory', { gb: fmtInt(model.min_unified_memory_gb) })
      : tr('modelLibrary.photoBundle.req.unavailableMac');
  }
  if (/^cuda(?::\d+)?$/.test(deviceId)) {
    return tr('modelLibrary.fact.gpuMemory', { gb: fmtInt(model.min_vram_gb) });
  }
  return deviceId === 'cpu' && model.gpu_only
    ? tr('modelLibrary.photoBundle.req.notOnCpu')
    : tr('modelLibrary.photoBundle.req.notOnDevice');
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
