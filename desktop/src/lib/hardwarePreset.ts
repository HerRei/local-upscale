import { available } from './comingSoon';
import { editFamilyLabel } from './editing';
import { translate, type Translator } from './i18n';
import { NEURAL_ENGINE_ID, runsOnAccelerator, selectedHardware } from './neuralEngine';
import { displayName, type PlanStage } from './plan';
import type {
  CapabilityInfo,
  CatalogModel,
  CatalogVideoModel,
  DeviceInfo,
  UiSettings,
  VideoPlanPreview,
} from './types';
import { videoModelShortName } from './videoEngines';

/**
 * Hardware tier used by Quick and Best presets to match model weight and
 * throughput to the active compute backend.
 */
export type HardwareTier = 'cpu' | 'npu' | 'igpu_small' | 'igpu_large' | 'dgpu';

const GIB = 1024 ** 3;

export function deviceMemoryGb(device?: DeviceInfo, systemRamTotal?: number): number {
  if (!device) return 0;
  if (device.type.toLowerCase() === 'mps' && systemRamTotal && systemRamTotal > 0) {
    return systemRamTotal / GIB;
  }
  if (!device.total_memory) return 0;
  return device.total_memory / GIB;
}

/**
 * Classify the active device into a preset tier:
 * - `cpu`: CPU fallback (keeps Best fast on PULSE-M instead of multi-minute models)
 * - `npu`: Dedicated NPU / Neural Engine target
 * - `igpu_small`: Integrated GPU / Apple Silicon with < 15 GiB installed/shared memory
 * - `igpu_large`: Integrated GPU / Apple Silicon with >= 15 GiB installed/shared memory (e.g. M1 Pro 16 GB+)
 * - `dgpu`: Discrete GPU (CUDA, ROCm, XPU, discrete DirectML)
 *
 * Returns `null` when no device info is supplied so device-agnostic callers and
 * tests keep default catalog ordering.
 */
export function classifyHardware(
  device?: DeviceInfo,
  systemRamTotal?: number,
): HardwareTier | null {
  if (!device) return null;
  const kind = device.type.toLowerCase();
  const memGb = deviceMemoryGb(device, systemRamTotal);
  if (kind === 'cpu') return 'cpu';
  if (kind === 'npu') return 'npu';
  if (kind === 'mps' || device.is_integrated) {
    if (memGb > 0 && memGb < 15) return 'igpu_small';
    return 'igpu_large';
  }
  return 'dgpu';
}

// Default NPU architectures mirroring NPU_ARCHITECTURES in onnx_runtime.py and neuralEngine.ts.
const DEFAULT_NPU_ARCHITECTURES = new Set([
  'SPAN',
  'PULSE',
  'ESRGAN',
  'RealESRGAN',
  'FBCNN',
  'NAFNet',
  'WinkyNet',
]);

function matchesNpuArchitecture(
  architecture: string | undefined,
  supported?: readonly string[],
): boolean {
  if (!architecture) return false;
  if (supported && supported.length > 0) {
    if (supported.includes(architecture)) return true;
    if (architecture === 'RealESRGAN' && supported.includes('ESRGAN')) return true;
    if (architecture === 'ESRGAN' && supported.includes('RealESRGAN')) return true;
    return false;
  }
  return DEFAULT_NPU_ARCHITECTURES.has(architecture);
}

/** SPEC §9 label combining a model name with its actual execution unit and optional slower flag. */
export function modelExecutionTag(
  modelName: string,
  unit: string,
  slower = false,
  tr: Translator = translate,
): string {
  const parts = [modelName, unit, slower ? tr('hardware.slower') : ''].filter(Boolean);
  return parts.join(' · ');
}

/** SPEC §9 plain-English routing summary for a mixed-unit job (e.g. "Upscale runs on the NPU. Colour runs on the CPU."). */
export function mixedJobRoutingSummary(
  entries: readonly { step: string; unit: string }[],
  tr: Translator = translate,
): string {
  return entries
    .filter((entry) => entry.step && entry.unit)
    .map((entry) =>
      entry.unit === 'NPU' || entry.unit === 'CPU' || entry.unit === 'GPU'
        ? tr('hardware.runsOnTheUnit', { step: entry.step, unit: entry.unit })
        : tr('hardware.runsOnUnit', { step: entry.step, unit: entry.unit }),
    )
    .join(' ');
}

/** SPEC §9 notice shown when an NPU hardware check fails and a step falls back to the CPU. */
export function npuFallbackNotice(step: string, tr: Translator = translate): string {
  return tr('hardware.npuFallback', { step });
}

// Architectures the engine routes to the CPU on DirectML/OpenVINO/QNN (inference.py).
const CPU_ONLY_ON_OTHER_BACKENDS = new Set(['DDColor', 'BiRefNet', 'HVI-CIDNet']);

function shortDeviceTag(device?: DeviceInfo, tr: Translator = translate): string {
  if (!device) return '';
  const kind = device.type.toLowerCase();
  if (kind === 'cpu') return 'CPU';
  if (kind === 'npu') return 'NPU';
  if (kind === 'mps') return 'GPU';
  const compact = device.name
    .replace(/^NVIDIA\s+GeForce\s+/i, '')
    .replace(/^NVIDIA\s+/i, '')
    .replace(/^AMD\s+Radeon(?:\(TM\)|™)?\s+/i, '')
    .replace(/^Intel(?:\(R\)|®)?\s+/i, '')
    .replace(/\((?:R|TM|C)\)|[®™©]/gi, '')
    .replace(/\s*\([^)]*\)\s*/g, '')
    .replace(/\s{2,}/g, ' ')
    .trim();
  if (compact && compact.length <= 16) return compact;
  return device.is_integrated ? tr('hardware.integratedGpu') : 'GPU';
}

function stageUnitAndStep(
  stage: PlanStage,
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'>,
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  tr: Translator = translate,
): { unit: string; step: string } | null {
  if (stage.model) {
    const step = stage.role === 'primary' && !stage.fix ? displayName(stage.model) : stage.label;
    const arch = stage.model.architecture;
    const accel = runsOnAccelerator(settings, capabilities, stage.model);
    if (accel) return { unit: accel, step };
    if (device?.type.toLowerCase() === 'npu') return { unit: 'CPU', step };
    if (
      device &&
      /^(directml|openvino|qnn)(:|$)/.test(device.id) &&
      CPU_ONLY_ON_OTHER_BACKENDS.has(arch)
    ) {
      return { unit: 'CPU', step };
    }
    return { unit: shortDeviceTag(device, tr), step };
  }
  if (stage.custom !== undefined) {
    const unit =
      device?.type.toLowerCase() === 'mps' &&
      selectedHardware(settings, capabilities, undefined) === NEURAL_ENGINE_ID
        ? tr('hardware.neuralEngineOrGpu')
        : shortDeviceTag(device, tr);
    return { unit, step: stage.label };
  }
  if (stage.videoModel) {
    const unit = device?.type.toLowerCase() === 'npu' ? 'CPU' : shortDeviceTag(device, tr);
    return { unit, step: videoModelShortName(stage.videoModel) };
  }
  if (stage.photoModel) {
    const unit = device?.type.toLowerCase() === 'npu' ? 'CPU' : shortDeviceTag(device, tr);
    return { unit, step: videoModelShortName(stage.photoModel) };
  }
  if (stage.editModel) {
    const unit = stage.editModel.cpu_only ? 'CPU' : shortDeviceTag(device, tr);
    const step = stage.kind === 'edit' ? editFamilyLabel(stage.editModel.family) : stage.label;
    return { unit, step };
  }
  if (stage.interpolationModel) {
    const kind = device?.id.split(':', 1)[0] ?? '';
    const unit =
      device?.type.toLowerCase() === 'npu' || ['directml', 'openvino', 'qnn'].includes(kind)
        ? 'CPU'
        : shortDeviceTag(device, tr);
    return { unit, step: stage.label };
  }
  if (stage.audioModel) {
    return { unit: 'CPU', step: stage.label };
  }
  return null;
}

/**
 * Compact hardware tag and tooltip breakdown for the Preset line and idle status bar.
 * Collects distinct execution units across planned model stages (primary stage first).
 */
export function planHardwareDetails(
  stages: readonly PlanStage[],
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'>,
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  tr: Translator = translate,
): { tag: string; title: string } {
  const ordered = [
    ...stages.filter((stage) => stage.role === 'primary'),
    ...stages.filter((stage) => stage.role !== 'primary'),
  ];
  const unitOrder: string[] = [];
  const stepsByUnit = new Map<string, string[]>();
  for (const stage of ordered) {
    const entry = stageUnitAndStep(stage, settings, capabilities, device, tr);
    if (!entry || !entry.unit) continue;
    if (!stepsByUnit.has(entry.unit)) {
      unitOrder.push(entry.unit);
      stepsByUnit.set(entry.unit, []);
    }
    const list = stepsByUnit.get(entry.unit)!;
    if (entry.step && !list.includes(entry.step)) list.push(entry.step);
  }
  if (unitOrder.length === 0) {
    const tag = shortDeviceTag(device, tr);
    return {
      tag,
      title: device ? `${device.name} (${device.type.toUpperCase()})` : tag,
    };
  }
  if (unitOrder.length === 1) {
    const tag = unitOrder[0];
    if (tag === 'CPU' && device?.type.toLowerCase() === 'npu') {
      return { tag, title: tr('hardware.npuDoesNotTake') };
    }
    if (tag === 'CPU' && device && device.type.toLowerCase() !== 'cpu') {
      const step = stepsByUnit.get('CPU')?.[0] || tr('hardware.thisStep');
      return { tag, title: tr('hardware.runsOnTheUnit', { step, unit: 'CPU' }) };
    }
    return {
      tag,
      title: device ? `${device.name} (${device.type.toUpperCase()})` : tag,
    };
  }
  return {
    tag: unitOrder.join(' + '),
    title: unitOrder.map((unit) => `${unit}: ${stepsByUnit.get(unit)!.join(', ')}`).join('\n'),
  };
}

/** Compact hardware tag for the Preset summary line and idle status bar. */
export function planHardwareTag(
  stages: readonly PlanStage[],
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'>,
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  tr: Translator = translate,
): string {
  return planHardwareDetails(stages, settings, capabilities, device, tr).tag;
}

/**
 * Hardware-aware ranking for upscaler models within a content-matched pool.
 * Preserves the baseline Quick/Best ordering when `device` is omitted.
 */
export function rankUpscalersForHardware(
  models: CatalogModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
  npuArchitectures?: readonly string[],
): CatalogModel[] {
  const usable = available(models);
  const tier = classifyHardware(device);
  const memGb = deviceMemoryGb(device);

  // Filter out models that exceed device memory when lighter alternatives exist.
  const withinMemory =
    device && device.total_memory > 0
      ? usable.filter(
          (model) =>
            !model.vram_estimate_mb || model.vram_estimate_mb * 1024 * 1024 <= device.total_memory,
        )
      : usable;
  let pool = withinMemory.length > 0 ? withinMemory : usable;

  // SPEC §9: On a selected NPU, rank native architectures first (Quick by speed, Best by quality).
  // Only fall back to the CPU-capped pool when no native candidate exists.
  let npuCpuFallback = false;
  if (tier === 'npu' && pool.length > 0) {
    const native = pool.filter((model) =>
      matchesNpuArchitecture(model.architecture, npuArchitectures),
    );
    if (native.length > 0) {
      pool = native;
    } else {
      npuCpuFallback = true;
    }
  }

  if (quality === 'quick') {
    // Strong discrete GPUs (>= 6 GiB VRAM) can run PULSE-M at near-instant speed
    // for Quick, trading zero noticeable latency for noticeably cleaner output.
    if (tier === 'dgpu' && memGb >= 5.5) {
      const fastEnough = pool.filter((model) => model.speed_factor >= 0.85);
      if (fastEnough.length > 0) {
        return [...fastEnough].sort(
          (left, right) =>
            right.quality_tier - left.quality_tier ||
            right.speed_tier - left.speed_tier ||
            right.speed_factor - left.speed_factor ||
            left.memory_factor - right.memory_factor ||
            left.model_id.localeCompare(right.model_id),
        );
      }
    }
    return [...pool].sort(
      (left, right) =>
        right.speed_tier - left.speed_tier ||
        right.speed_factor - left.speed_factor ||
        left.memory_factor - right.memory_factor ||
        left.size_bytes - right.size_bytes ||
        left.model_id.localeCompare(right.model_id),
    );
  }

  // Best preset: the best model that fits in memory. A CPU (or an NPU falling back to the CPU
  // because no native architecture passed) caps Best to fast/medium checkpoints.
  let bestPool = pool;
  if (tier === 'cpu' || (tier === 'npu' && npuCpuFallback)) {
    const responsive = pool.filter((model) => model.speed_factor >= 0.8);
    if (responsive.length > 0) bestPool = responsive;
  }
  return [...bestPool].sort(
    (left, right) =>
      right.quality_tier - left.quality_tier ||
      right.size_bytes - left.size_bytes ||
      right.speed_tier - left.speed_tier ||
      left.model_id.localeCompare(right.model_id),
  );
}

/**
 * Hardware-aware ranking for 1× restoration (fix) models.
 * Quick always picks the fastest 1× fix; Best picks the highest quality that
 * runs cleanly on the active hardware (preferring native NPU models on NPU, and
 * avoiding heavy multi-minute CPU fixes when a fast alternative exists).
 */
export function rankFixesForHardware(
  models: CatalogModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
  npuArchitectures?: readonly string[],
): CatalogModel[] {
  const usable = available(models);
  const tier = classifyHardware(device);
  const withinMemory =
    device && device.total_memory > 0
      ? usable.filter(
          (model) =>
            !model.vram_estimate_mb || model.vram_estimate_mb * 1024 * 1024 <= device.total_memory,
        )
      : usable;
  let pool = withinMemory.length > 0 ? withinMemory : usable;

  let npuCpuFallback = false;
  if (tier === 'npu' && pool.length > 0) {
    const native = pool.filter((model) =>
      matchesNpuArchitecture(model.architecture, npuArchitectures),
    );
    if (native.length > 0) {
      pool = native;
    } else {
      npuCpuFallback = true;
    }
  }

  if (quality === 'quick') {
    return [...pool].sort(
      (left, right) =>
        right.speed_tier - left.speed_tier ||
        right.speed_factor - left.speed_factor ||
        left.memory_factor - right.memory_factor ||
        left.size_bytes - right.size_bytes ||
        left.model_id.localeCompare(right.model_id),
    );
  }

  let bestPool = pool;
  if (tier === 'cpu' || (tier === 'npu' && npuCpuFallback)) {
    const cpuSafe = pool.filter((model) => model.memory_factor <= 1.3);
    if (cpuSafe.length > 0) bestPool = cpuSafe;
  }
  return [...bestPool].sort(
    (left, right) =>
      right.quality_tier - left.quality_tier ||
      right.size_bytes - left.size_bytes ||
      right.speed_tier - left.speed_tier ||
      left.model_id.localeCompare(right.model_id),
  );
}

/**
 * Pick the photo Redraw bundle matching the active Quick/Best preset and
 * hardware memory budget (SPEC §7):
 * - Quick always prefers the compact Q8 variant.
 * - Best upgrades to BF16 only on >= 22 GiB discrete GPUs or >= 48 GiB unified Macs.
 * - Where only VOSR passes, picks it automatically.
 */
export function choosePhotoBundleForPreset(
  availableBundles: CatalogVideoModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
  systemRamTotal?: number,
): CatalogVideoModel | undefined {
  // Recover, Steppe and Kandinsky ImageSR Flash (all Labs) are chosen by hand only.
  const bundles = available(availableBundles).filter(
    (bundle) =>
      bundle.engine_kind !== 'seedvr2_photo' &&
      bundle.engine_kind !== 'steppe' &&
      bundle.family !== 'kandinsky_imagesr_2_flash',
  );
  if (!bundles.length) return undefined;
  const tier = classifyHardware(device, systemRamTotal);
  const memGb = deviceMemoryGb(device, systemRamTotal);
  const preferBf16 =
    quality === 'best' &&
    ((tier === 'dgpu' && memGb >= 22) || (tier === 'igpu_large' && memGb >= 48));

  if (preferBf16) {
    const bf16 = bundles.find((bundle) => /bf16/i.test(bundle.model_id));
    if (bf16) return bf16;
  }
  const q8 = bundles.find((bundle) => /q8/i.test(bundle.model_id));
  if (q8) return q8;
  return bundles.find((bundle) => bundle.installed) ?? bundles[0];
}

function isSeedvr2SevenB(modelId: string): boolean {
  return /7b/i.test(modelId);
}

/**
 * Pick the Video AI temporal bundle matching Quick/Best, installed memory, and the worker's
 * weight-free planner preview (SPEC §1, §7, defaults table):
 * - Quick: FlashVSR -> SeedVR2-3B Q4 -> Kandinsky VSR -> remaining compatible 3B.
 * - Best: Full on >= 22 GB cards or >= 48 GB Macs; FP8 on 14-<22 GB cards (never Mac); Q4 below.
 * - SeedVR2-7B Q4 and Sharp Q4 are manual Labs variants only and are never picked by a preset.
 * - Live ×2 (Labs) is never picked by a preset either.
 */
export function chooseVideoBundleForPreset(
  availableBundles: CatalogVideoModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
  systemRamTotal?: number,
  previews?: Readonly<Record<string, VideoPlanPreview>>,
): CatalogVideoModel | undefined {
  const backend = device?.type.toLowerCase();
  const bundles = available(availableBundles).filter((bundle) => {
    if (backend && bundle.unsupported_backends?.includes(backend)) return false;
    if (backend === 'mps' && /fp8/i.test(bundle.model_id)) return false;
    if (isSeedvr2SevenB(bundle.model_id)) return false;
    // Live ×2 (Labs) only enlarges, fast: a manual choice, never a preset's.
    if (bundle.engine_kind === 'live_ane') return false;
    const preview = previews?.[bundle.model_id];
    if (preview && (!preview.admitted || !preview.preset_eligible)) return false;
    return true;
  });
  if (!bundles.length) return undefined;
  const flash = bundles.find((bundle) => bundle.engine_kind === 'flashvsr');
  const kvsr = bundles.find((bundle) => bundle.engine_kind === 'kandinsky_vsr');
  if (quality === 'quick') {
    return (
      flash ??
      bundles.find((bundle) => bundle.model_id === 'seedvr2_3b_q4') ??
      kvsr ??
      bundles.find((bundle) => bundle.engine_kind === 'seedvr2') ??
      bundles[0]
    );
  }

  const tier = classifyHardware(device, systemRamTotal);
  const memGb = deviceMemoryGb(device, systemRamTotal);
  const isAppleGpu = backend === 'mps';
  const seedOrder = isAppleGpu
    ? tier === 'igpu_large' && memGb >= 48
      ? ['seedvr2_3b', 'seedvr2_3b_q4']
      : ['seedvr2_3b_q4', 'seedvr2_3b']
    : tier === 'dgpu' && memGb >= 22
      ? ['seedvr2_3b', 'seedvr2_3b_fp8', 'seedvr2_3b_q4']
      : tier === 'dgpu' && memGb >= 14
        ? ['seedvr2_3b_fp8', 'seedvr2_3b_q4', 'seedvr2_3b']
        : ['seedvr2_3b_q4', 'seedvr2_3b_fp8', 'seedvr2_3b'];

  for (const id of seedOrder) {
    const match = bundles.find((bundle) => bundle.model_id === id);
    if (match) return match;
  }
  return flash ?? kvsr ?? bundles.find((bundle) => bundle.engine_kind === 'seedvr2') ?? bundles[0];
}
