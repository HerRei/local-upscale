import { available } from './comingSoon';
import { editFamilyLabel } from './editing';
import { NEURAL_ENGINE_ID, runsOnAccelerator, selectedHardware } from './neuralEngine';
import { displayName, type PlanStage } from './plan';
import type {
  CapabilityInfo,
  CatalogModel,
  CatalogVideoModel,
  DeviceInfo,
  UiSettings,
} from './types';
import { videoModelShortName } from './videoEngines';

/**
 * Hardware tier used by Quick and Best presets to match model weight and
 * throughput to the active compute backend.
 */
export type HardwareTier = 'cpu' | 'npu' | 'igpu_small' | 'igpu_large' | 'dgpu';

const GIB = 1024 ** 3;

export function deviceMemoryGb(device?: DeviceInfo): number {
  if (!device || !device.total_memory) return 0;
  return device.total_memory / GIB;
}

/**
 * Classify the active device into a preset tier:
 * - `cpu`: CPU fallback (keeps Best fast on PULSE-M instead of multi-minute models)
 * - `npu`: Dedicated NPU / Neural Engine target
 * - `igpu_small`: Integrated GPU / Apple Silicon with < 15 GiB shared memory
 * - `igpu_large`: Integrated GPU / Apple Silicon with >= 15 GiB shared memory (e.g. M1 Pro 16 GB+)
 * - `dgpu`: Discrete GPU (CUDA, ROCm, XPU, discrete DirectML)
 *
 * Returns `null` when no device info is supplied so device-agnostic callers and
 * tests keep default catalog ordering.
 */
export function classifyHardware(device?: DeviceInfo): HardwareTier | null {
  if (!device) return null;
  const kind = device.type.toLowerCase();
  const memGb = deviceMemoryGb(device);
  if (kind === 'cpu') return 'cpu';
  if (kind === 'npu') return 'npu';
  if (kind === 'mps' || device.is_integrated) {
    if (memGb > 0 && memGb < 15) return 'igpu_small';
    return 'igpu_large';
  }
  return 'dgpu';
}

// Architectures the engine routes to the CPU on DirectML/OpenVINO/QNN (inference.py).
const CPU_ONLY_ON_OTHER_BACKENDS = new Set(['DDColor', 'BiRefNet', 'HVI-CIDNet']);

function shortDeviceTag(device?: DeviceInfo): string {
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
  return device.is_integrated ? 'Integrated GPU' : 'GPU';
}

function stageUnitAndStep(
  stage: PlanStage,
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'>,
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
): { unit: string; step: string } | null {
  if (stage.model) {
    const step = stage.role === 'primary' && !stage.fix ? displayName(stage.model) : stage.label;
    const arch = stage.model.architecture;
    const accel = runsOnAccelerator(settings, capabilities, arch);
    if (accel) return { unit: accel, step };
    if (device?.type.toLowerCase() === 'npu') return { unit: 'CPU', step };
    if (
      device &&
      /^(directml|openvino|qnn)(:|$)/.test(device.id) &&
      CPU_ONLY_ON_OTHER_BACKENDS.has(arch)
    ) {
      return { unit: 'CPU', step };
    }
    return { unit: shortDeviceTag(device), step };
  }
  if (stage.custom !== undefined) {
    const unit =
      device?.type.toLowerCase() === 'mps' &&
      selectedHardware(settings, capabilities, undefined) === NEURAL_ENGINE_ID
        ? 'Neural Engine or GPU'
        : shortDeviceTag(device);
    return { unit, step: stage.label };
  }
  if (stage.videoModel) {
    const unit = device?.type.toLowerCase() === 'npu' ? 'CPU' : shortDeviceTag(device);
    return { unit, step: videoModelShortName(stage.videoModel) };
  }
  if (stage.photoModel) {
    const unit = device?.type.toLowerCase() === 'npu' ? 'CPU' : shortDeviceTag(device);
    return { unit, step: videoModelShortName(stage.photoModel) };
  }
  if (stage.editModel) {
    const unit = stage.editModel.cpu_only ? 'CPU' : shortDeviceTag(device);
    const step = stage.kind === 'edit' ? editFamilyLabel(stage.editModel.family) : stage.label;
    return { unit, step };
  }
  if (stage.interpolationModel) {
    const kind = device?.id.split(':', 1)[0] ?? '';
    const unit =
      device?.type.toLowerCase() === 'npu' || ['directml', 'openvino', 'qnn'].includes(kind)
        ? 'CPU'
        : shortDeviceTag(device);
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
): { tag: string; title: string } {
  const ordered = [
    ...stages.filter((stage) => stage.role === 'primary'),
    ...stages.filter((stage) => stage.role !== 'primary'),
  ];
  const unitOrder: string[] = [];
  const stepsByUnit = new Map<string, string[]>();
  for (const stage of ordered) {
    const entry = stageUnitAndStep(stage, settings, capabilities, device);
    if (!entry || !entry.unit) continue;
    if (!stepsByUnit.has(entry.unit)) {
      unitOrder.push(entry.unit);
      stepsByUnit.set(entry.unit, []);
    }
    const list = stepsByUnit.get(entry.unit)!;
    if (entry.step && !list.includes(entry.step)) list.push(entry.step);
  }
  if (unitOrder.length === 0) {
    const tag = shortDeviceTag(device);
    return {
      tag,
      title: device ? `${device.name} (${device.type.toUpperCase()})` : tag,
    };
  }
  if (unitOrder.length === 1) {
    const tag = unitOrder[0];
    if (tag === 'CPU' && device?.type.toLowerCase() === 'npu') {
      return { tag, title: 'Runs on the CPU: the NPU does not take this model.' };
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
): string {
  return planHardwareDetails(stages, settings, capabilities, device).tag;
}

/**
 * Hardware-aware ranking for upscaler models within a content-matched pool.
 * Preserves the baseline Quick/Best ordering when `device` is omitted.
 */
export function rankUpscalersForHardware(
  models: CatalogModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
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
  const pool = withinMemory.length > 0 ? withinMemory : usable;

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

  // Best preset: the best model that fits in memory. Only a CPU without any accelerator caps
  // it to fast/medium checkpoints (e.g. Photo M), where the top models take minutes per photo.
  let bestPool = pool;
  if (tier === 'cpu') {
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
 * runs cleanly on the active hardware (avoiding heavy multi-minute CPU fixes
 * when a fast alternative exists).
 */
export function rankFixesForHardware(
  models: CatalogModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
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
  const pool = withinMemory.length > 0 ? withinMemory : usable;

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
  if (tier === 'cpu') {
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
 * Pick the Kandinsky ImageSR bundle matching the active Quick/Best preset and
 * hardware memory budget.
 * - Quick always uses the compact Q8 variant.
 * - Best upgrades to BF16 only on high-memory GPUs (>= 22 GiB VRAM or >= 30 GiB unified RAM).
 */
export function choosePhotoBundleForPreset(
  availableBundles: CatalogVideoModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
): CatalogVideoModel | undefined {
  const bundles = available(availableBundles);
  if (!bundles.length) return undefined;
  const tier = classifyHardware(device);
  const memGb = deviceMemoryGb(device);
  const preferBf16 =
    quality === 'best' &&
    ((tier === 'dgpu' && memGb >= 22) || (tier === 'igpu_large' && memGb >= 30));

  if (preferBf16) {
    const bf16 = bundles.find((bundle) => /bf16/i.test(bundle.model_id));
    if (bf16) return bf16;
  }
  const q8 = bundles.find((bundle) => /q8/i.test(bundle.model_id));
  if (q8) return q8;
  return bundles.find((bundle) => bundle.installed) ?? bundles[0];
}

/**
 * Pick the Video AI temporal bundle matching Quick/Best and device memory.
 * - Quick picks FlashVSR v1.1 (fastest temporal engine), falling back to smallest SeedVR2.
 * - Best picks SeedVR2 sized for the device's memory, falling back to FlashVSR.
 */
export function chooseVideoBundleForPreset(
  availableBundles: CatalogVideoModel[],
  quality: 'quick' | 'best',
  device?: DeviceInfo,
): CatalogVideoModel | undefined {
  const backend = device?.type.toLowerCase();
  const bundles = available(availableBundles).filter(
    (bundle) => !(backend && bundle.unsupported_backends?.includes(backend)),
  );
  if (!bundles.length) return undefined;
  const flash = bundles.find((bundle) => bundle.engine_kind === 'flashvsr');
  if (quality === 'quick') {
    return (
      flash ??
      bundles.find((bundle) => bundle.model_id === 'seedvr2_3b_q4') ??
      bundles.find((bundle) => bundle.installed) ??
      bundles[0]
    );
  }

  const tier = classifyHardware(device);
  const memGb = deviceMemoryGb(device);
  const isAppleGpu = backend === 'mps';
  const seedOrder = isAppleGpu
    ? tier === 'igpu_large' && memGb >= 30
      ? ['seedvr2_3b', 'seedvr2_7b_sharp_q4', 'seedvr2_3b_q4']
      : tier === 'igpu_large' && memGb >= 16
        ? ['seedvr2_7b_sharp_q4', 'seedvr2_3b_q4', 'seedvr2_3b']
        : ['seedvr2_3b_q4', 'seedvr2_7b_sharp_q4', 'seedvr2_3b']
    : (tier === 'dgpu' && memGb >= 22) || (tier === 'igpu_large' && memGb >= 30)
      ? ['seedvr2_3b', 'seedvr2_3b_fp8', 'seedvr2_7b_sharp_q4', 'seedvr2_3b_q4']
      : (tier === 'dgpu' && memGb >= 14) || (tier === 'igpu_large' && memGb >= 16)
        ? ['seedvr2_3b_fp8', 'seedvr2_7b_sharp_q4', 'seedvr2_3b_q4', 'seedvr2_3b']
        : ['seedvr2_3b_q4', 'seedvr2_7b_sharp_q4', 'seedvr2_3b_fp8', 'seedvr2_3b'];

  for (const id of seedOrder) {
    const match = bundles.find((bundle) => bundle.model_id === id);
    if (match) return match;
  }
  return bundles.find((bundle) => bundle.engine_kind === 'seedvr2') ?? flash ?? bundles[0];
}
