import type { CatalogModel, CatalogVideoModel, DeviceInfo } from './types';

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

/**
 * Compact hardware tag for the Preset summary line (short enough to fit on a
 * single narrow inspector row without wrapping or clipping).
 */
export function shortHardwareTag(
  device?: DeviceInfo,
  options: { preferNeuralEngine?: boolean } = {},
): string {
  if (!device) return '';
  const kind = device.type.toLowerCase();
  if (kind === 'cpu') return 'CPU';
  if (kind === 'npu') return 'NPU';
  if (kind === 'mps') {
    if (device.neural_engine && options.preferNeuralEngine) return 'Neural Engine';
    const trimmed = device.name
      .replace(/^Apple\s+/i, '')
      .replace(/\s*\([^)]*\)\s*/g, '')
      .trim();
    if (trimmed && trimmed.length <= 14) return `${trimmed} · GPU`;
    return 'Apple GPU';
  }
  const compact = device.name
    .replace(/^NVIDIA\s+GeForce\s+/i, '')
    .replace(/^NVIDIA\s+/i, '')
    .replace(/^AMD\s+Radeon(?:\(TM\))?\s+/i, '')
    .replace(/^Intel(?:\(R\))?\s+(?:Arc(?:\(TM\))?\s+)?/i, '')
    .replace(/\s*\([^)]*\)\s*/g, '')
    .trim();
  if (compact && compact.length <= 16) return compact;
  return device.is_integrated ? 'iGPU' : 'GPU';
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
  const tier = classifyHardware(device);
  const memGb = deviceMemoryGb(device);

  // Filter out models that exceed device memory when lighter alternatives exist.
  const withinMemory =
    device && device.total_memory > 0
      ? models.filter(
          (model) =>
            !model.vram_estimate_mb || model.vram_estimate_mb * 1024 * 1024 <= device.total_memory,
        )
      : models;
  const pool = withinMemory.length > 0 ? withinMemory : models;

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

  // Best preset: on CPU, dedicated NPU, or < 16 GiB iGPU, cap upscaler complexity
  // to fast/medium checkpoints (e.g. PULSE-M) when available so Best stays responsive.
  let bestPool = pool;
  if (tier === 'cpu' || tier === 'npu' || tier === 'igpu_small') {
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
  const tier = classifyHardware(device);
  const withinMemory =
    device && device.total_memory > 0
      ? models.filter(
          (model) =>
            !model.vram_estimate_mb || model.vram_estimate_mb * 1024 * 1024 <= device.total_memory,
        )
      : models;
  const pool = withinMemory.length > 0 ? withinMemory : models;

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
  if (!availableBundles.length) return undefined;
  const tier = classifyHardware(device);
  const memGb = deviceMemoryGb(device);
  const preferBf16 =
    quality === 'best' &&
    ((tier === 'dgpu' && memGb >= 22) || (tier === 'igpu_large' && memGb >= 30));

  if (preferBf16) {
    const bf16 = availableBundles.find((bundle) => /bf16/i.test(bundle.model_id));
    if (bf16) return bf16;
  }
  const q8 = availableBundles.find((bundle) => /q8/i.test(bundle.model_id));
  if (q8) return q8;
  return availableBundles.find((bundle) => bundle.installed) ?? availableBundles[0];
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
  if (!availableBundles.length) return undefined;
  const flash = availableBundles.find((bundle) => bundle.engine_kind === 'flashvsr');
  if (quality === 'quick') {
    return (
      flash ??
      availableBundles.find((bundle) => bundle.model_id === 'seedvr2_3b_q4') ??
      availableBundles.find((bundle) => bundle.installed) ??
      availableBundles[0]
    );
  }

  const tier = classifyHardware(device);
  const memGb = deviceMemoryGb(device);
  const seedOrder =
    (tier === 'dgpu' && memGb >= 22) || (tier === 'igpu_large' && memGb >= 30)
      ? ['seedvr2_3b', 'seedvr2_3b_fp8', 'seedvr2_7b_sharp_q4', 'seedvr2_3b_q4']
      : (tier === 'dgpu' && memGb >= 14) || (tier === 'igpu_large' && memGb >= 16)
        ? ['seedvr2_3b_fp8', 'seedvr2_7b_sharp_q4', 'seedvr2_3b_q4', 'seedvr2_3b']
        : ['seedvr2_3b_q4', 'seedvr2_7b_sharp_q4', 'seedvr2_3b_fp8', 'seedvr2_3b'];

  for (const id of seedOrder) {
    const match = availableBundles.find((bundle) => bundle.model_id === id);
    if (match) return match;
  }
  return (
    availableBundles.find((bundle) => bundle.engine_kind === 'seedvr2') ??
    flash ??
    availableBundles[0]
  );
}
