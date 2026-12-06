import { detectPlatform } from './platform';
import type {
  BenchmarkDeviceResult,
  BenchmarkResult,
  CapabilityInfo,
} from './types';

export type BenchmarkSuiteTier = 'standard' | 'quick' | 'cpu_only';

export type LeaderboardBucket = 'overall' | 'gpu' | 'cpu' | 'npu';

export interface HardwareCombo {
  display: string;
  cpuName: string;
  cpuCores: number;
  cpuLogicalCores: number;
  gpuName: string | null;
  gpuBackend: string | null;
  gpuVramGb: number | null;
  npuName: string | null;
  npuBackend: string | null;
  ramGb: number;
  unifiedMemory: boolean;
  os: string;
  arch: string;
}

export interface BenchmarkTaskScore {
  id: string;
  label: string;
  preset: string;
  modelId: string;
  device: string;
  deviceType: string;
  deviceName: string;
  score: number | null;
  secondsPerInputMp: number | null;
  megapixelsPerSecond: number | null;
  psnrDb: number | null;
  cvPercent: number | null;
  matchedCpu: boolean;
  verified: boolean;
  status: string;
  statusNote: string;
}

export interface AcceleratorSummary {
  bucket: 'cpu' | 'gpu' | 'npu';
  label: string;
  deviceName: string | null;
  backend: string | null;
  score: number | null;
  secondsPerInputMp: number | null;
  verified: boolean;
  statusNote: string;
}

export interface FairBenchmarkSummary {
  benchmarkVersion: string;
  suiteTier: BenchmarkSuiteTier;
  overallScore: number | null;
  cpuScore: number | null;
  gpuScore: number | null;
  npuScore: number | null;
  accelerators: AcceleratorSummary[];
  tasks: BenchmarkTaskScore[];
  stable: boolean;
  maxCvPercent: number;
  minPsnrDb: number | null;
  thermalState: string;
  elapsedSeconds: number;
  uploadEligible: boolean;
  ineligibleReason: string;
  hardware: HardwareCombo;
}

export type LeaderboardSource = 'all' | 'community' | 'reference';

export type LeaderboardOsFilter = 'all' | 'macOS' | 'Windows' | 'Linux';

export interface LeaderboardEntry {
  id: string;
  combo: string;
  cpu: string;
  gpu: string | null;
  gpuBackend?: string | null;
  gpuVramGb?: number | null;
  npu: string | null;
  ramGb: number;
  unifiedMemory: boolean;
  os: string;
  overall: number;
  gpuScore: number | null;
  cpuScore: number | null;
  npuScore: number | null;
  reference: boolean;
  runs?: number;
  minOverall?: number;
  maxOverall?: number;
  suiteTier?: BenchmarkSuiteTier;
}

export type PlacedLeaderboardEntry = LeaderboardEntry & {
  rank: number;
  isCurrent?: boolean;
  isUploaded?: boolean;
};

export interface PeerHardwareComparison {
  runs: number;
  medianScore: number;
  deltaPercent: number;
}

export interface LeaderboardPlacement {
  bucket: LeaderboardBucket;
  score: number | null;
  rank: number | null;
  total: number;
  percentile: number | null;
  communityCount: number;
  communityRuns: number;
  referenceCount: number;
  vsRefRatio: number | null;
  rankHeadline: string;
  rankSubline: string;
  peerComparison: PeerHardwareComparison | null;
  entries: PlacedLeaderboardEntry[];
}

export interface ComputePlacementOptions {
  communityEntries?: LeaderboardEntry[];
  source?: LeaderboardSource;
  osFilter?: LeaderboardOsFilter;
  isUploaded?: boolean;
  serverRank?: number | null;
  serverTotal?: number | null;
}

export type WindowedLeaderboardItem =
  | { type: 'entry'; entry: PlacedLeaderboardEntry }
  | { type: 'gap'; hiddenCount: number; fromRank: number; toRank: number };

export interface WindowedLeaderboardResult {
  items: WindowedLeaderboardItem[];
  totalMatched: number;
  hasMore: boolean;
}

/** Strict zero-PII allowlisted payload for opt-in community leaderboard upload. */
export interface LeaderboardSubmission {
  schema_version: 1;
  benchmark_version: string;
  app_version: string;
  suite_tier: BenchmarkSuiteTier;
  hardware_combo: string;
  hardware: {
    cpu: {
      name: string;
      physical_cores: number;
      logical_cores: number;
      avx2: boolean;
    };
    gpu: {
      name: string;
      backend: string;
      vram_gb: number | null;
      unified_memory: boolean;
    } | null;
    npu: {
      name: string;
      backend: string;
    } | null;
    ram_gb: number;
    unified_memory: boolean;
    os: string;
    arch: string;
  };
  scores: {
    overall: number;
    cpu: number | null;
    gpu: number | null;
    npu: number | null;
  };
  workloads: Array<{
    preset: string;
    model_id: string;
    device_type: string;
    score: number;
    seconds_per_input_mp: number;
    psnr_db: number | null;
    cv_percent: number;
  }>;
  integrity: {
    stable: boolean;
    max_cv_percent: number;
    min_psnr_db: number | null;
    thermal_state: string;
    elapsed_seconds: number;
  };
}

/**
 * Fixed reference throughput in seconds per input MP (calibrated to Apple M1 Pro = 1000).
 * Geometric-mean normalization against fixed references is invariant to baseline rescaling
 * (Fleming & Wallace) and prevents partial installs from inflating scores.
 */
export const BENCHMARK_REF_SEC_PER_MP: Record<string, number> = {
  quick: 0.48,
  best: 1.85,
  cleanup: 0.35,
  restoration: 1.2,
};

const PRESET_WEIGHTS: Record<string, number> = {
  quick: 0.42,
  best: 0.43,
  cleanup: 0.15,
};

/**
 * Bundled reference hardware baselines (Ref = 1000 on Apple M1 Pro).
 * Clearly marked `reference: true` in the UI so users get immediate local placement even offline.
 */
export const REFERENCE_LEADERBOARD: LeaderboardEntry[] = [
  {
    id: 'ref-rtx4090',
    combo: 'Ryzen 9 7950X · RTX 4090 (24 GB) · 64 GB RAM · Windows',
    cpu: 'AMD Ryzen 9 7950X',
    gpu: 'NVIDIA GeForce RTX 4090',
    npu: null,
    ramGb: 64,
    unifiedMemory: false,
    os: 'Windows',
    overall: 4650,
    gpuScore: 4920,
    cpuScore: 1320,
    npuScore: null,
    reference: true,
  },
  {
    id: 'ref-m4max',
    combo: 'Apple M4 Max · 40-core GPU · ANE · 64 GB Unified · macOS',
    cpu: 'Apple M4 Max',
    gpu: 'Apple M4 Max GPU',
    npu: 'Apple Neural Engine',
    ramGb: 64,
    unifiedMemory: true,
    os: 'macOS',
    overall: 2940,
    gpuScore: 3080,
    cpuScore: 1210,
    npuScore: 1850,
    reference: true,
  },
  {
    id: 'ref-rtx4070',
    combo: 'Core i7-14700K · RTX 4070 (12 GB) · 32 GB RAM · Windows',
    cpu: 'Intel Core i7-14700K',
    gpu: 'NVIDIA GeForce RTX 4070',
    npu: null,
    ramGb: 32,
    unifiedMemory: false,
    os: 'Windows',
    overall: 2510,
    gpuScore: 2680,
    cpuScore: 1090,
    npuScore: null,
    reference: true,
  },
  {
    id: 'ref-rx9060xt',
    combo: 'Core Ultra 7 265K · RX 9060 XT (16 GB) · Intel NPU · 64 GB RAM · Linux',
    cpu: 'Intel Core Ultra 7 265K',
    gpu: 'AMD Radeon RX 9060 XT',
    npu: 'Intel AI Boost NPU',
    ramGb: 64,
    unifiedMemory: false,
    os: 'Linux',
    overall: 2180,
    gpuScore: 2310,
    cpuScore: 1140,
    npuScore: 960,
    reference: true,
  },
  {
    id: 'ref-m3pro',
    combo: 'Apple M3 Pro · 18-core GPU · ANE · 36 GB Unified · macOS',
    cpu: 'Apple M3 Pro',
    gpu: 'Apple M3 Pro GPU',
    npu: 'Apple Neural Engine',
    ramGb: 36,
    unifiedMemory: true,
    os: 'macOS',
    overall: 1560,
    gpuScore: 1620,
    cpuScore: 890,
    npuScore: 1380,
    reference: true,
  },
  {
    id: 'ref-rtx3060',
    combo: 'Ryzen 5 5600X · RTX 3060 (12 GB) · 32 GB RAM · Windows',
    cpu: 'AMD Ryzen 5 5600X',
    gpu: 'NVIDIA GeForce RTX 3060',
    npu: null,
    ramGb: 32,
    unifiedMemory: false,
    os: 'Windows',
    overall: 1340,
    gpuScore: 1410,
    cpuScore: 680,
    npuScore: null,
    reference: true,
  },
  {
    id: 'ref-m1pro',
    combo: 'Apple M1 Pro · 16-core GPU · ANE · 16 GB Unified · macOS',
    cpu: 'Apple M1 Pro',
    gpu: 'Apple M1 Pro GPU',
    npu: 'Apple Neural Engine',
    ramGb: 16,
    unifiedMemory: true,
    os: 'macOS',
    overall: 1000,
    gpuScore: 1000,
    cpuScore: 620,
    npuScore: 1020,
    reference: true,
  },
  {
    id: 'ref-m1',
    combo: 'Apple M1 · 8-core GPU · ANE · 8 GB Unified · macOS',
    cpu: 'Apple M1',
    gpu: 'Apple M1 GPU',
    npu: 'Apple Neural Engine',
    ramGb: 8,
    unifiedMemory: true,
    os: 'macOS',
    overall: 640,
    gpuScore: 610,
    cpuScore: 470,
    npuScore: 910,
    reference: true,
  },
  {
    id: 'ref-cpu-laptop',
    combo: 'Core i5-1240P · Integrated · 16 GB RAM · Windows',
    cpu: 'Intel Core i5-1240P',
    gpu: null,
    npu: null,
    ramGb: 16,
    unifiedMemory: false,
    os: 'Windows',
    overall: 340,
    gpuScore: null,
    cpuScore: 340,
    npuScore: null,
    reference: true,
  },
];

function classifyDeviceBucket(deviceType: string, deviceId: string): 'cpu' | 'gpu' | 'npu' {
  const t = deviceType.toLowerCase();
  const id = deviceId.toLowerCase();
  if (t === 'cpu' || id === 'cpu') return 'cpu';
  if (t === 'coreml' || t === 'npu' || id === 'neural-engine' || id.includes('npu')) return 'npu';
  return 'gpu';
}

function backendDisplay(deviceType: string): string {
  switch (deviceType.toLowerCase()) {
    case 'mps':
      return 'Metal';
    case 'coreml':
      return 'Core ML';
    case 'cuda':
      return 'CUDA';
    case 'rocm':
    case 'hip':
      return 'ROCm';
    case 'directml':
      return 'DirectML';
    case 'openvino':
      return 'OpenVINO';
    case 'npu':
      return 'NPU';
    case 'xpu':
      return 'Intel XPU';
    case 'cpu':
      return 'CPU';
    default:
      return deviceType.toUpperCase();
  }
}

function sanitizeOsLabel(rawOs?: string): string {
  if (rawOs) {
    const lower = rawOs.toLowerCase();
    if (lower.includes('darwin') || lower.includes('mac')) return 'macOS';
    if (lower.includes('win')) return 'Windows';
    if (lower.includes('linux')) return 'Linux';
  }
  const platform = detectPlatform();
  if (platform === 'macos') return 'macOS';
  if (platform === 'windows') return 'Windows';
  if (platform === 'linux') return 'Linux';
  return 'Desktop';
}

export function extractHardwareCombo(
  capabilities: CapabilityInfo | null | undefined,
  result?: BenchmarkResult | null,
): HardwareCombo {
  const devices = capabilities?.devices ?? [];
  const cpuDev = devices.find((d) => d.type === 'cpu' || d.id === 'cpu');
  const gpuDev = devices.find(
    (d) =>
      d.type !== 'cpu' &&
      d.type !== 'npu' &&
      d.type !== 'coreml' &&
      d.id !== 'cpu' &&
      d.id !== 'neural-engine',
  );
  const npuDev =
    devices.find((d) => d.type === 'npu' || d.type === 'coreml' || d.id === 'neural-engine') ??
    (gpuDev?.neural_engine
      ? { id: 'neural-engine', type: 'coreml', name: 'Apple Neural Engine' }
      : undefined);

  const os = sanitizeOsLabel();
  const isAppleSilicon = Boolean(gpuDev && (gpuDev.id === 'mps' || gpuDev.type === 'mps'));
  const unifiedMemory = Boolean(gpuDev?.is_integrated && isAppleSilicon);
  const ramBytes = capabilities?.system_ram_total ?? 0;
  const ramGb = ramBytes > 0 ? Math.max(1, Math.round(ramBytes / 1024 ** 3)) : 0;
  const gpuVramGb =
    !unifiedMemory && gpuDev && gpuDev.total_memory > 0
      ? Math.max(1, Math.round(gpuDev.total_memory / 1024 ** 3))
      : null;

  const cpuName = (
    cpuDev?.name ||
    (unifiedMemory && gpuDev?.name ? gpuDev.name.replace(/\s*GPU\b/i, '') : 'CPU')
  ).trim();
  const cpuCores = result?.cpu_threads?.physical_cores ?? 0;
  const cpuLogicalCores = result?.cpu_threads?.logical_cores ?? cpuCores;
  const gpuName = gpuDev?.name?.trim() || null;
  const gpuBackend = gpuDev ? backendDisplay(gpuDev.type || gpuDev.id) : null;
  const npuName = npuDev?.name?.trim() || null;
  const npuBackend = npuDev ? backendDisplay(npuDev.type || npuDev.id) : null;
  const arch = unifiedMemory ? 'arm64' : '';

  const parts: string[] = [];
  parts.push(cpuCores > 0 ? `${cpuName} (${cpuCores}c)` : cpuName);
  if (gpuName) {
    const alreadyHasBackend = Boolean(
      gpuBackend && gpuName.toLowerCase().includes(gpuBackend.toLowerCase()),
    );
    const gpuTag = gpuVramGb
      ? alreadyHasBackend
        ? `${gpuName} (${gpuVramGb} GB)`
        : `${gpuName} (${gpuVramGb} GB · ${gpuBackend})`
      : alreadyHasBackend
        ? gpuName
        : `${gpuName} (${gpuBackend})`;
    parts.push(gpuTag);
  }
  if (npuName) {
    parts.push(npuName);
  }
  if (ramGb > 0) {
    parts.push(unifiedMemory ? `${ramGb} GB Unified` : `${ramGb} GB RAM`);
  }
  parts.push(arch ? `${os} (${arch})` : os);

  return {
    display: parts.join(' · '),
    cpuName,
    cpuCores,
    cpuLogicalCores,
    gpuName,
    gpuBackend,
    gpuVramGb,
    npuName,
    npuBackend,
    ramGb,
    unifiedMemory,
    os,
    arch,
  };
}

export function weightedGeometricMean(pairs: Array<{ score: number; weight: number }>): number | null {
  const valid = pairs.filter((p) => Number.isFinite(p.score) && p.score > 0 && p.weight > 0);
  if (valid.length === 0) return null;
  const totalWeight = valid.reduce((sum, p) => sum + p.weight, 0);
  if (totalWeight <= 0) return null;
  const logSum = valid.reduce((sum, p) => sum + (p.weight / totalWeight) * Math.log(p.score), 0);
  return Math.round(Math.exp(logSum));
}

export function scoreForTask(preset: string, secondsPerInputMp: number | null | undefined): number | null {
  if (!secondsPerInputMp || !Number.isFinite(secondsPerInputMp) || secondsPerInputMp <= 0) {
    return null;
  }
  const ref = BENCHMARK_REF_SEC_PER_MP[preset] ?? 1.0;
  return Math.max(1, Math.round(1000 * (ref / secondsPerInputMp)));
}

function isRowVerified(row: BenchmarkDeviceResult): boolean {
  if (row.status && row.status !== 'ok') return false;
  const bucket = classifyDeviceBucket(row.device_type, row.device);
  if (bucket !== 'cpu' && row.matched_cpu !== true) return false;
  return Boolean(row.seconds_per_input_mp && row.seconds_per_input_mp > 0);
}

export function summarizeBenchmark(
  result: BenchmarkResult | null | undefined,
  capabilities: CapabilityInfo | null | undefined,
): FairBenchmarkSummary | null {
  if (!result) return null;
  if (result.workload_version && !result.workload_version.startsWith('localsr-benchmark-v3')) {
    return null;
  }
  const rows = result.device_results ?? [];
  const hardware = extractHardwareCombo(capabilities, result);
  if (rows.length === 0) return null;

  const tasks: BenchmarkTaskScore[] = rows.map((row) => {
    const preset = row.preset || 'quick';
    const modelId = row.model_id || result.model_id || '';
    const modelName = row.model_name || result.model_name || 'Model';
    const verified = isRowVerified(row);
    const taskScore = verified ? scoreForTask(preset, row.seconds_per_input_mp) : null;
    const label =
      preset === 'quick'
        ? `Quick Upscale (${modelName})`
        : preset === 'best'
          ? `Best Upscale (${modelName})`
          : preset === 'cleanup'
            ? `Pipeline & Cleanup (${modelName})`
            : modelName;
    return {
      id: `${preset}:${modelId}:${row.device}`,
      label,
      preset,
      modelId,
      device: row.device,
      deviceType: row.device_type,
      deviceName: row.device_name,
      score: taskScore,
      secondsPerInputMp: row.seconds_per_input_mp ?? null,
      megapixelsPerSecond: row.score ?? null,
      psnrDb: row.psnr_db ?? null,
      cvPercent: row.cv_percent ?? null,
      matchedCpu:
        classifyDeviceBucket(row.device_type, row.device) === 'cpu' || row.matched_cpu === true,
      verified,
      status: row.status || 'ok',
      statusNote: row.status_note || '',
    };
  });

  const presetsPresent = new Set(tasks.filter((t) => t.verified).map((t) => t.preset));
  const suiteTier: BenchmarkSuiteTier =
    presetsPresent.has('quick') && presetsPresent.has('best')
      ? 'standard'
      : presetsPresent.has('quick') || presetsPresent.has('best')
        ? 'quick'
        : 'cpu_only';

  const bucketScore = (bucket: 'cpu' | 'gpu' | 'npu'): AcceleratorSummary => {
    const bucketTasks = tasks.filter(
      (t) => classifyDeviceBucket(t.deviceType, t.device) === bucket,
    );
    const verifiedTasks = bucketTasks.filter((t) => t.verified && t.score !== null);
    const bestByPreset = new Map<string, BenchmarkTaskScore>();
    for (const t of verifiedTasks) {
      const prev = bestByPreset.get(t.preset);
      if (!prev || (t.score ?? 0) > (prev.score ?? 0)) bestByPreset.set(t.preset, t);
    }
    const score = weightedGeometricMean(
      [...bestByPreset.values()].map((t) => ({
        score: t.score!,
        weight: PRESET_WEIGHTS[t.preset] ?? 0.25,
      })),
    );
    const avgSec =
      bestByPreset.size > 0
        ? [...bestByPreset.values()].reduce((acc, t) => acc + (t.secondsPerInputMp ?? 0), 0) /
          bestByPreset.size
        : null;
    const sample = verifiedTasks[0] ?? bucketTasks[0];
    const fallbackName =
      bucket === 'cpu' ? hardware.cpuName : bucket === 'gpu' ? hardware.gpuName : hardware.npuName;
    const fallbackBackend =
      bucket === 'cpu' ? 'CPU' : bucket === 'gpu' ? hardware.gpuBackend : hardware.npuBackend;
    const failedTask = bucketTasks.find((t) => !t.verified && t.status !== 'unsupported');
    const unsupportedOnly =
      bucketTasks.length > 0 && bucketTasks.every((t) => t.status === 'unsupported');

    return {
      bucket,
      label: bucket.toUpperCase(),
      deviceName: sample?.deviceName ?? fallbackName,
      backend: sample ? backendDisplay(sample.deviceType) : fallbackBackend,
      score,
      secondsPerInputMp: avgSec,
      verified: verifiedTasks.length > 0,
      statusNote: failedTask
        ? failedTask.statusNote || 'Failed accuracy check'
        : unsupportedOnly
          ? 'Unsupported by installed models'
          : verifiedTasks.length === 0
            ? fallbackName
              ? 'Not measured'
              : 'Not present'
            : '',
    };
  };

  const cpuSummary = bucketScore('cpu');
  const gpuSummary = bucketScore('gpu');
  const npuSummary = bucketScore('npu');

  // Overall System Score: best verified device per workload (models LocalSR's auto-router).
  const bestPerPreset = new Map<string, BenchmarkTaskScore>();
  for (const t of tasks) {
    if (!t.verified || t.score === null) continue;
    const prev = bestPerPreset.get(t.preset);
    if (!prev || t.score > (prev.score ?? 0)) bestPerPreset.set(t.preset, t);
  }
  const overallScore = weightedGeometricMean(
    [...bestPerPreset.values()].map((t) => ({
      score: t.score!,
      weight: PRESET_WEIGHTS[t.preset] ?? 0.25,
    })),
  );

  const verifiedPsnrs = tasks
    .filter((t) => t.verified && t.psnrDb !== null && classifyDeviceBucket(t.deviceType, t.device) !== 'cpu')
    .map((t) => t.psnrDb!);
  const minPsnrDb = verifiedPsnrs.length > 0 ? Math.min(...verifiedPsnrs) : null;
  const maxCvPercent = Math.max(
    result.cv_percent ?? 0,
    ...tasks.filter((t) => t.verified && t.cvPercent !== null).map((t) => t.cvPercent!),
  );
  const stable = result.stable !== false && maxCvPercent <= 8.0;
  const thermalState = result.thermal_state || 'nominal';
  const throttled = /serious|critical|throttl/i.test(thermalState);

  let uploadEligible = true;
  let ineligibleReason = '';
  if (!overallScore) {
    uploadEligible = false;
    ineligibleReason = 'No verified device scores were recorded.';
  } else if (suiteTier === 'cpu_only') {
    uploadEligible = false;
    ineligibleReason =
      'Install and run at least the Quick upscaler workload to submit to the leaderboard.';
  } else if (!stable) {
    uploadEligible = false;
    ineligibleReason = `Timing variance was too high (${maxCvPercent.toFixed(1)}% CV). Close heavy apps and re-run to submit.`;
  } else if (throttled) {
    uploadEligible = false;
    ineligibleReason = `Thermal throttling (${thermalState}) detected during the run. Let the system cool and re-run to submit.`;
  }

  return {
    benchmarkVersion: result.workload_version || 'localsr-benchmark-v3',
    suiteTier,
    overallScore,
    cpuScore: cpuSummary.score,
    gpuScore: gpuSummary.score,
    npuScore: npuSummary.score,
    accelerators: [cpuSummary, gpuSummary, npuSummary],
    tasks,
    stable,
    maxCvPercent,
    minPsnrDb,
    thermalState,
    elapsedSeconds: result.result_elapsed_seconds ?? result.total_elapsed_seconds ?? 0,
    uploadEligible,
    ineligibleReason,
    hardware,
  };
}

export function buildLeaderboardSubmission(
  summary: FairBenchmarkSummary,
  appVersion: string,
  cpuAvx2 = false,
): LeaderboardSubmission | null {
  if (!summary.overallScore) return null;
  const verifiedWorkloads = summary.tasks
    .filter((t) => t.verified && t.score !== null && t.secondsPerInputMp !== null)
    .map((t) => ({
      preset: t.preset,
      model_id: t.modelId,
      device_type: t.deviceType,
      score: t.score!,
      seconds_per_input_mp: Number(t.secondsPerInputMp!.toFixed(4)),
      psnr_db: t.psnrDb !== null ? Number(t.psnrDb.toFixed(2)) : null,
      cv_percent: Number((t.cvPercent ?? 0).toFixed(2)),
    }));

  return {
    schema_version: 1,
    benchmark_version: summary.benchmarkVersion,
    app_version: appVersion,
    suite_tier: summary.suiteTier,
    hardware_combo: summary.hardware.display,
    hardware: {
      cpu: {
        name: summary.hardware.cpuName,
        physical_cores: summary.hardware.cpuCores,
        logical_cores: summary.hardware.cpuLogicalCores,
        avx2: cpuAvx2,
      },
      gpu: summary.hardware.gpuName
        ? {
            name: summary.hardware.gpuName,
            backend: summary.hardware.gpuBackend || 'GPU',
            vram_gb: summary.hardware.gpuVramGb,
            unified_memory: summary.hardware.unifiedMemory,
          }
        : null,
      npu: summary.hardware.npuName
        ? {
            name: summary.hardware.npuName,
            backend: summary.hardware.npuBackend || 'NPU',
          }
        : null,
      ram_gb: summary.hardware.ramGb,
      unified_memory: summary.hardware.unifiedMemory,
      os: summary.hardware.os,
      arch: summary.hardware.arch,
    },
    scores: {
      overall: summary.overallScore,
      cpu: summary.cpuScore,
      gpu: summary.gpuScore,
      npu: summary.npuScore,
    },
    workloads: verifiedWorkloads,
    integrity: {
      stable: summary.stable,
      max_cv_percent: Number(summary.maxCvPercent.toFixed(2)),
      min_psnr_db: summary.minPsnrDb !== null ? Number(summary.minPsnrDb.toFixed(2)) : null,
      thermal_state: summary.thermalState,
      elapsed_seconds: Number(summary.elapsedSeconds.toFixed(1)),
    },
  };
}

function cleanLabel(value: unknown, maxLen = 160): string {
  if (typeof value !== 'string') return '';
  return value
    .replace(/[\u0000-\u001f\u007f]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, maxLen);
}

function validScore(value: unknown): number | null {
  const num = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(num) || num <= 0 || num > 999_999) return null;
  return Math.round(num);
}

function medianOf(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1
    ? sorted[mid]
    : Math.round((sorted[mid - 1] + sorted[mid]) / 2);
}

function normalizeHardwareKey(entry: {
  cpu: string;
  gpu: string | null;
  npu: string | null;
  ramGb: number;
  unifiedMemory: boolean;
  os: string;
  suiteTier?: BenchmarkSuiteTier;
}): string {
  const cleanChip = (s: string | null) =>
    (s || '')
      .toLowerCase()
      .replace(/\(\d+c\)/g, '')
      .replace(/\b(nvidia geforce|amd radeon|gpu|graphics)\b/g, '')
      .replace(/[^a-z0-9]+/g, ' ')
      .trim();
  return [
    cleanChip(entry.cpu),
    cleanChip(entry.gpu),
    cleanChip(entry.npu),
    entry.ramGb || 0,
    entry.unifiedMemory ? 'u' : 'd',
    entry.os.toLowerCase(),
    entry.suiteTier || 'standard',
  ].join('|');
}

export function aggregateCommunityEntries(entries: LeaderboardEntry[]): LeaderboardEntry[] {
  const groups = new Map<string, LeaderboardEntry[]>();
  for (const entry of entries) {
    if (entry.reference) continue;
    const key = normalizeHardwareKey(entry);
    const list = groups.get(key);
    if (list) list.push(entry);
    else groups.set(key, [entry]);
  }
  const aggregated: LeaderboardEntry[] = [];
  for (const [key, list] of groups.entries()) {
    if (list.length === 1) {
      const item = list[0];
      const runs = Math.max(1, Math.round(item.runs ?? 1));
      aggregated.push({
        ...item,
        runs,
        minOverall: item.minOverall ?? item.overall,
        maxOverall: item.maxOverall ?? item.overall,
      });
      continue;
    }
    const sample = list[0];
    const overalls: number[] = [];
    const gpus: number[] = [];
    const cpus: number[] = [];
    const npus: number[] = [];
    let totalRuns = 0;
    let minOverall = Infinity;
    let maxOverall = -Infinity;
    for (const item of list) {
      const weight = Math.max(1, Math.round(item.runs ?? 1));
      totalRuns += weight;
      minOverall = Math.min(minOverall, item.minOverall ?? item.overall);
      maxOverall = Math.max(maxOverall, item.maxOverall ?? item.overall);
      for (let i = 0; i < Math.min(weight, 25); i += 1) {
        overalls.push(item.overall);
        if (item.gpuScore !== null) gpus.push(item.gpuScore);
        if (item.cpuScore !== null) cpus.push(item.cpuScore);
        if (item.npuScore !== null) npus.push(item.npuScore);
      }
    }
    aggregated.push({
      ...sample,
      id: `comm-${key}`,
      overall: medianOf(overalls) ?? sample.overall,
      gpuScore: medianOf(gpus),
      cpuScore: medianOf(cpus),
      npuScore: medianOf(npus),
      reference: false,
      runs: totalRuns,
      minOverall: Number.isFinite(minOverall) ? minOverall : sample.overall,
      maxOverall: Number.isFinite(maxOverall) ? maxOverall : sample.overall,
    });
  }
  return aggregated;
}

/**
 * Parse and sanitize community leaderboard rows returned by GET/POST `/leaderboard`
 * (accepts either aggregated server entries or raw `LeaderboardSubmission` objects).
 */
export function parseCommunityEntries(raw: unknown): LeaderboardEntry[] {
  const list = Array.isArray(raw)
    ? raw
    : raw && typeof raw === 'object' && Array.isArray((raw as Record<string, unknown>).entries)
      ? ((raw as Record<string, unknown>).entries as unknown[])
      : [];
  const parsed: LeaderboardEntry[] = [];
  for (let i = 0; i < list.length; i += 1) {
    const item = list[i];
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const hw =
      rec.hardware && typeof rec.hardware === 'object'
        ? (rec.hardware as Record<string, unknown>)
        : null;
    const scores =
      rec.scores && typeof rec.scores === 'object'
        ? (rec.scores as Record<string, unknown>)
        : null;
    const overall = validScore(scores?.overall ?? rec.overall);
    if (overall === null) continue;

    const hwCpu =
      hw?.cpu && typeof hw.cpu === 'object' ? (hw.cpu as Record<string, unknown>) : null;
    const hwGpu =
      hw?.gpu && typeof hw.gpu === 'object' ? (hw.gpu as Record<string, unknown>) : null;
    const hwNpu =
      hw?.npu && typeof hw.npu === 'object' ? (hw.npu as Record<string, unknown>) : null;

    const cpu =
      cleanLabel(hwCpu?.name ?? hw?.cpu ?? rec.cpu, 80) || 'CPU';
    const gpu = cleanLabel(hwGpu?.name ?? hw?.gpu ?? rec.gpu, 80) || null;
    const gpuBackend = cleanLabel(hwGpu?.backend ?? rec.gpuBackend ?? rec.gpu_backend, 24) || null;
    const gpuVramRaw = Number(hwGpu?.vram_gb ?? rec.gpuVramGb ?? rec.gpu_vram_gb ?? 0);
    const gpuVramGb =
      Number.isFinite(gpuVramRaw) && gpuVramRaw > 0 && gpuVramRaw <= 512
        ? Math.round(gpuVramRaw)
        : null;
    const npu = cleanLabel(hwNpu?.name ?? hw?.npu ?? rec.npu, 80) || null;
    const ramRaw = Number(hw?.ram_gb ?? rec.ramGb ?? rec.ram_gb ?? 0);
    const ramGb =
      Number.isFinite(ramRaw) && ramRaw > 0 && ramRaw <= 4096 ? Math.round(ramRaw) : 0;
    const unifiedMemory = Boolean(
      hw?.unified_memory ?? hwGpu?.unified_memory ?? rec.unifiedMemory ?? rec.unified_memory,
    );
    const os = sanitizeOsLabel(cleanLabel(hw?.os ?? rec.os, 32) || 'Desktop');
    const rawTier = cleanLabel(rec.suite_tier ?? rec.suiteTier, 16);
    const suiteTier: BenchmarkSuiteTier =
      rawTier === 'quick' ? 'quick' : rawTier === 'cpu_only' ? 'cpu_only' : 'standard';
    if (suiteTier === 'cpu_only') continue;

    const fallbackCombo = [
      cpu,
      gpu ? (gpuVramGb ? `${gpu} (${gpuVramGb} GB)` : gpu) : null,
      npu,
      ramGb > 0 ? (unifiedMemory ? `${ramGb} GB Unified` : `${ramGb} GB RAM`) : null,
      os,
    ]
      .filter(Boolean)
      .join(', ');
    const combo = cleanLabel(rec.hardware_combo ?? rec.combo, 180) || fallbackCombo;
    const runsRaw = Number(rec.runs ?? rec.sample_count ?? rec.count ?? 1);
    const runs =
      Number.isFinite(runsRaw) && runsRaw >= 1 ? Math.min(999_999, Math.round(runsRaw)) : 1;
    const minOverall = validScore(rec.min_overall ?? rec.minOverall) ?? overall;
    const maxOverall = validScore(rec.max_overall ?? rec.maxOverall) ?? overall;

    parsed.push({
      id: cleanLabel(rec.id, 64) || `community-${i}`,
      combo,
      cpu,
      gpu,
      gpuBackend,
      gpuVramGb,
      npu,
      ramGb,
      unifiedMemory,
      os,
      overall,
      gpuScore: validScore(scores?.gpu ?? rec.gpuScore ?? rec.gpu_score),
      cpuScore: validScore(scores?.cpu ?? rec.cpuScore ?? rec.cpu_score),
      npuScore: validScore(scores?.npu ?? rec.npuScore ?? rec.npu_score),
      reference: false,
      runs,
      minOverall: Math.min(minOverall, overall),
      maxOverall: Math.max(maxOverall, overall),
      suiteTier,
    });
  }
  return aggregateCommunityEntries(parsed);
}

/** Split an entry into a concise chip headline and a memory/OS/spread subline so neither truncates. */
export function formatEntryHardware(entry: LeaderboardEntry): {
  headline: string;
  details: string;
} {
  const chips: string[] = [entry.cpu];
  if (entry.gpu) {
    const cpuLower = entry.cpu.toLowerCase();
    const gpuLower = entry.gpu.toLowerCase();
    if (gpuLower !== cpuLower && !gpuLower.startsWith(`${cpuLower} gpu`)) {
      const vram =
        !entry.unifiedMemory && entry.gpuVramGb ? ` (${entry.gpuVramGb} GB)` : '';
      chips.push(`${entry.gpu}${vram}`);
    } else if (entry.gpuBackend && !entry.gpu.toLowerCase().includes(entry.gpuBackend.toLowerCase())) {
      chips[0] = `${entry.cpu} (${entry.gpuBackend})`;
    }
  }
  if (entry.npu) {
    const shortNpu = entry.npu === 'Apple Neural Engine' ? 'Neural Engine' : entry.npu;
    chips.push(shortNpu);
  }
  const meta: string[] = [];
  if (entry.ramGb > 0) {
    meta.push(entry.unifiedMemory ? `${entry.ramGb} GB Unified` : `${entry.ramGb} GB RAM`);
  }
  if (entry.os) meta.push(entry.os);
  if (
    !entry.reference &&
    (entry.runs ?? 1) >= 2 &&
    entry.minOverall &&
    entry.maxOverall &&
    entry.maxOverall > entry.minOverall
  ) {
    meta.push(`${entry.minOverall.toLocaleString()}–${entry.maxOverall.toLocaleString()} pts`);
  }
  return {
    headline: chips.join(' + '),
    details: meta.join(', '),
  };
}

export function computePlacement(
  summary: FairBenchmarkSummary | null,
  bucket: LeaderboardBucket = 'overall',
  options: ComputePlacementOptions = {},
): LeaderboardPlacement {
  const {
    communityEntries = [],
    source = 'all',
    osFilter = 'all',
    isUploaded = false,
    serverRank = null,
    serverTotal = null,
  } = options;

  const scoreOf = (entry: LeaderboardEntry): number | null => {
    switch (bucket) {
      case 'gpu':
        return entry.gpuScore;
      case 'cpu':
        return entry.cpuScore;
      case 'npu':
        return entry.npuScore;
      default:
        return entry.overall;
    }
  };
  const currentScore =
    summary === null
      ? null
      : bucket === 'gpu'
        ? summary.gpuScore
        : bucket === 'cpu'
          ? summary.cpuScore
          : bucket === 'npu'
            ? summary.npuScore
            : summary.overallScore;

  const refBaselineEntry = REFERENCE_LEADERBOARD.find((e) => e.id === 'ref-m1pro');
  const refAnchor = refBaselineEntry ? scoreOf(refBaselineEntry) : 1000;
  const vsRefRatio =
    currentScore !== null && refAnchor && refAnchor > 0 ? currentScore / refAnchor : null;

  const currentDraft: LeaderboardEntry | null =
    summary && currentScore !== null
      ? {
          id: 'this-machine',
          combo: summary.hardware.display,
          cpu: summary.hardware.cpuName,
          gpu: summary.hardware.gpuName,
          gpuBackend: summary.hardware.gpuBackend,
          gpuVramGb: summary.hardware.gpuVramGb,
          npu: summary.hardware.npuName,
          ramGb: summary.hardware.ramGb,
          unifiedMemory: summary.hardware.unifiedMemory,
          os: summary.hardware.os,
          overall: summary.overallScore ?? currentScore,
          gpuScore: summary.gpuScore,
          cpuScore: summary.cpuScore,
          npuScore: summary.npuScore,
          reference: false,
          suiteTier: summary.suiteTier,
        }
      : null;
  const currentKey = currentDraft ? normalizeHardwareKey(currentDraft) : '';

  const includeRef = source === 'all' || source === 'reference';
  const includeCommunity = source === 'all' || source === 'community';

  const pool: Array<LeaderboardEntry & { isCurrent?: boolean; isUploaded?: boolean }> = [];
  if (includeRef) {
    for (const entry of REFERENCE_LEADERBOARD) {
      if (scoreOf(entry) === null) continue;
      if (osFilter !== 'all' && entry.os !== osFilter) continue;
      pool.push({ ...entry });
    }
  }

  let peerComparison: PeerHardwareComparison | null = null;
  if (includeCommunity) {
    for (const entry of communityEntries) {
      const s = scoreOf(entry);
      if (s === null) continue;
      const key = normalizeHardwareKey(entry);
      if (currentDraft && currentScore !== null && key === currentKey) {
        // When the user just uploaded a 1-run entry for this exact hardware, merge it into `This machine`
        // instead of showing two identical rows back-to-back; keep multi-run aggregates so owners can compare against peers.
        if (isUploaded && (entry.runs ?? 1) === 1 && Math.abs(s - currentScore) <= 2) {
          continue;
        }
        const deltaPercent = Math.round(((currentScore - s) / Math.max(1, s)) * 100);
        peerComparison = {
          runs: entry.runs ?? 1,
          medianScore: s,
          deltaPercent,
        };
      }
      if (osFilter !== 'all' && entry.os !== osFilter) continue;
      pool.push({ ...entry });
    }
  }

  const communityRows = pool.filter((e) => !e.reference);
  const communityCount = communityRows.length;
  const communityRuns = communityRows.reduce((sum, e) => sum + Math.max(1, e.runs ?? 1), 0);
  const referenceCount = pool.filter((e) => e.reference).length;

  if (
    currentDraft &&
    currentScore !== null &&
    (osFilter === 'all' || currentDraft.os === osFilter)
  ) {
    pool.push({
      ...currentDraft,
      isCurrent: true,
      isUploaded,
    });
  }

  pool.sort((a, b) => {
    const diff = (scoreOf(b) ?? 0) - (scoreOf(a) ?? 0);
    if (diff !== 0) return diff;
    if (a.isCurrent) return -1;
    if (b.isCurrent) return 1;
    return a.combo.localeCompare(b.combo);
  });

  const entries: PlacedLeaderboardEntry[] = pool.map((entry, index) => ({
    ...entry,
    rank: index + 1,
  }));

  const currentPlaced = entries.find((entry) => entry.isCurrent);
  const localRank = currentPlaced ? currentPlaced.rank : null;
  const total = entries.length;

  // Use live server rank when viewing overall unfiltered board right after upload and community rows weren't fetched yet.
  const useServerPlacement =
    bucket === 'overall' &&
    osFilter === 'all' &&
    communityCount === 0 &&
    serverRank !== null &&
    serverRank > 0 &&
    serverTotal !== null &&
    serverTotal >= serverRank;

  const effectiveRank = useServerPlacement ? serverRank : localRank;
  const effectiveTotal = useServerPlacement ? serverTotal : total;

  const percentile =
    effectiveRank !== null && effectiveTotal > 1
      ? Math.max(
          1,
          Math.min(
            99,
            Math.round(((effectiveTotal - effectiveRank) / (effectiveTotal - 1)) * 100),
          ),
        )
      : effectiveRank === 1
        ? 99
        : null;

  let rankHeadline = '';
  let rankSubline = '';
  const bucketTag = bucket === 'overall' ? 'Overall' : bucket.toUpperCase();
  if (effectiveRank !== null && effectiveTotal > 0) {
    if (communityCount > 0 || useServerPlacement) {
      const topShare = Math.max(1, Math.ceil((effectiveRank / effectiveTotal) * 100));
      if (effectiveRank === 1 && effectiveTotal < 20) {
        rankHeadline = `#1 ${bucketTag}`;
      } else if (topShare <= 50) {
        rankHeadline = `Top ${topShare}%`;
      } else {
        rankHeadline = `#${effectiveRank.toLocaleString()} of ${effectiveTotal.toLocaleString()}`;
      }
      const runsLabel = useServerPlacement
        ? `${effectiveTotal.toLocaleString()} uploaded runs`
        : `${communityRuns.toLocaleString()} community ${communityRuns === 1 ? 'run' : 'runs'}`;
      rankSubline = `#${effectiveRank.toLocaleString()} of ${effectiveTotal.toLocaleString()} (${runsLabel})`;
    } else {
      const ratioText =
        vsRefRatio !== null
          ? vsRefRatio >= 10
            ? `${vsRefRatio.toFixed(1)}×`
            : `${vsRefRatio.toFixed(2).replace(/\.00$/, '.0')}×`
          : `#${effectiveRank}`;
      rankHeadline = `${ratioText} M1 Pro ref.`;
      rankSubline = `#${effectiveRank} of ${effectiveTotal} (${bucketTag} baselines)`;
    }
  }

  return {
    bucket,
    score: currentScore,
    rank: effectiveRank,
    total: effectiveTotal,
    percentile,
    communityCount,
    communityRuns,
    referenceCount,
    vsRefRatio,
    rankHeadline,
    rankSubline,
    peerComparison,
    entries,
  };
}

export function windowLeaderboardEntries(
  entries: PlacedLeaderboardEntry[],
  query: string,
  limit = 12,
): WindowedLeaderboardResult {
  const tokens = query
    .toLowerCase()
    .trim()
    .split(/\s+/)
    .filter(Boolean);

  const matched =
    tokens.length === 0
      ? entries
      : entries.filter((entry) => {
          const haystack = [
            entry.combo,
            entry.cpu,
            entry.gpu ?? '',
            entry.gpuBackend ?? '',
            entry.npu ?? '',
            entry.os,
            entry.isCurrent ? 'this machine' : '',
            entry.reference ? 'reference baseline' : 'community uploaded',
          ]
            .join(' ')
            .toLowerCase();
          return tokens.every((tok) => haystack.includes(tok));
        });

  if (matched.length <= limit) {
    return {
      items: matched.map((entry) => ({ type: 'entry', entry })),
      totalMatched: matched.length,
      hasMore: false,
    };
  }

  if (tokens.length > 0) {
    return {
      items: matched.slice(0, limit).map((entry) => ({ type: 'entry', entry })),
      totalMatched: matched.length,
      hasMore: true,
    };
  }

  const currentIdx = matched.findIndex((entry) => entry.isCurrent);
  if (currentIdx < 0 || currentIdx < limit) {
    return {
      items: matched.slice(0, limit).map((entry) => ({ type: 'entry', entry })),
      totalMatched: matched.length,
      hasMore: true,
    };
  }

  // Pin Top rows + a neighborhood around `This machine` so the user never has to hunt through hundreds of uploads.
  const topCount = Math.max(5, limit - 5);
  const aroundStart = Math.max(topCount, currentIdx - 2);
  const aroundEnd = Math.min(matched.length, aroundStart + 5);
  const items: WindowedLeaderboardItem[] = matched
    .slice(0, topCount)
    .map((entry) => ({ type: 'entry', entry }));

  const hiddenCount = aroundStart - topCount;
  if (hiddenCount > 0) {
    items.push({
      type: 'gap',
      hiddenCount,
      fromRank: matched[topCount].rank,
      toRank: matched[aroundStart - 1].rank,
    });
  }
  for (let i = aroundStart; i < aroundEnd; i += 1) {
    items.push({ type: 'entry', entry: matched[i] });
  }

  return {
    items,
    totalMatched: matched.length,
    hasMore: aroundEnd < matched.length || hiddenCount > 0,
  };
}

export function formatPlainBenchmarkSummary(
  summary: FairBenchmarkSummary,
  appVersion: string,
): string {
  const lines = [
    `LocalSR ${appVersion} Benchmark (${summary.benchmarkVersion} · ${summary.suiteTier})`,
    `Hardware: ${summary.hardware.display}`,
    `Overall Score: ${summary.overallScore ?? '—'} (Ref = 1000)`,
    `CPU: ${summary.cpuScore ?? '—'} · GPU: ${summary.gpuScore ?? '—'} · NPU: ${summary.npuScore ?? '—'}`,
    `Stability: ${summary.stable ? 'Stable' : 'Unstable'} (max CV ${summary.maxCvPercent.toFixed(1)}%, thermal: ${summary.thermalState})`,
    '',
    'Tasks:',
    ...summary.tasks.map((t) => {
      const rate = t.secondsPerInputMp ? `${t.secondsPerInputMp.toFixed(2)} s/MP` : '—';
      const acc = t.verified ? (t.psnrDb ? `${t.psnrDb.toFixed(1)} dB` : 'verified') : t.status;
      return `  - ${t.label} [${t.deviceName}]: ${t.score ?? '—'} pts (${rate}, ${acc})`;
    }),
  ];
  return lines.join('\n');
}
