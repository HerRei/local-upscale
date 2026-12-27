import { detectPlatform } from './platform';
import { formatNumber, translate, type Translator } from './i18n';
import type {
  BenchmarkDeviceResult,
  BenchmarkResult,
  CapabilityInfo,
  LeaderboardArchSpeed,
  LeaderboardModelSpeed,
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
  /** Benchmark v4: the device's index among devices of its type. */
  deviceSlot: number;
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
  /** Benchmark v4: "ok" when the frozen workloads and outputs matched. */
  workloadCheck: string;
  /** Benchmark v4: the digest of the frozen spec the engine ran (null before 19 Dec). */
  specDigest: string | null;
  sweepRevision: number | null;
}

export type LeaderboardOsFilter = 'all' | 'macOS' | 'Windows' | 'Linux';

export interface LeaderboardEntry {
  /** The server's id; used only to order equal rows (C28), never as a list key. */
  id: string;
  /** The list key, made here. */
  key: string;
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
  runs?: number;
  minOverall?: number;
  maxOverall?: number;
  suiteTier?: BenchmarkSuiteTier;
  benchmarkVersion?: string;
}

export type PlacedLeaderboardEntry = LeaderboardEntry & {
  /** The place in the category and system filter; null for this computer's unshared row. */
  rank: number | null;
  isCurrent?: boolean;
  isShared?: boolean;
};

export interface PeerHardwareComparison {
  runs: number;
  medianScore: number;
  deltaPercent: number;
}

/** The box in the result card: `{r} of {m}` over the category name, or `would be {r} of {m}`. */
export interface RankBox {
  label: string;
  text: string;
  wouldBe: boolean;
}

export interface LeaderboardPlacement {
  bucket: LeaderboardBucket;
  score: number | null;
  /** The real rank of the shared row; null while the result is not shared. */
  rank: number | null;
  /** The computers listed in this category and system filter. */
  total: number;
  /** Where an unshared result would stand; never counted in `total` of the other rows. */
  wouldBe: { rank: number; total: number } | null;
  rankBox: RankBox | null;
  vsRefRatio: number | null;
  peerComparison: PeerHardwareComparison | null;
  entries: PlacedLeaderboardEntry[];
}

export interface ComputePlacementOptions {
  communityEntries?: LeaderboardEntry[];
  osFilter?: LeaderboardOsFilter;
  /** This run was shared: its hardware row on the board is this computer's. */
  isShared?: boolean;
  serverRank?: number | null;
  serverTotal?: number | null;
}

export type WindowedLeaderboardItem =
  | { type: 'entry'; entry: PlacedLeaderboardEntry }
  | {
      type: 'gap';
      hiddenCount: number;
      fromRank: number | null;
      toRank: number | null;
      /** The limit that shows the hidden rows and the own row. */
      revealLimit: number;
    };

export interface WindowedLeaderboardResult {
  items: WindowedLeaderboardItem[];
  /** The computers that match, without the own unshared row. */
  totalMatched: number;
  /** How many of them are in `items`. */
  shown: number;
  hasMore: boolean;
}

/** Strict zero-PII allowlisted payload for opt-in community leaderboard upload. */
export interface LeaderboardSubmission {
  schema_version: 1 | 2 | 3;
  model_speeds?: LeaderboardModelSpeed[];
  benchmark_version: string;
  /** Benchmark v4: the frozen spec's digest (benchmark_v4_spec.spec_digest). */
  spec_digest?: string;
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
    device_slot?: number;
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
    workload_check?: string;
  };
  sweep_revision?: number;
  arch_speeds?: LeaderboardArchSpeed[];
}

/**
 * Fixed reference times in seconds per input MP for the score scale.
 * Geometric-mean normalization against fixed references is invariant to baseline rescaling
 * (Fleming & Wallace) and prevents partial installs from inflating scores.
 */
export const BENCHMARK_REF_SEC_PER_MP: Record<string, number> = {
  quick: 0.48,
  best: 1.85,
  cleanup: 0.35,
  restoration: 1.2,
};

/** The frozen benchmark (docs/benchmark.md): the only version the leaderboard takes. */
export const BENCHMARK_V4 = 'localsr-benchmark-v4';

export const BENCHMARK_REFERENCES: Record<string, Record<string, number>> = {
  'localsr-benchmark-v3': BENCHMARK_REF_SEC_PER_MP,
  'localsr-benchmark-v3.1': { quick: 0.3591, best: 6.3049, cleanup: 0.047743 },
  [BENCHMARK_V4]: { quick: 0.3591, best: 7.706, cleanup: 0.047743 },
};

/** v4: the parts one device must have run for its bucket score (benchmark_v4_spec.py). */
export const V4_BUCKET_PARTS: Record<'cpu' | 'gpu' | 'npu', string[]> = {
  cpu: ['quick', 'best', 'cleanup'],
  gpu: ['quick', 'best'],
  npu: ['quick'],
};

/** v4: the thermal states a leaderboard result may report. */
const V4_THERMAL_STATES = new Set(['nominal', 'fair', 'unknown', 'not exposed by this backend']);

/** v4: maximum rounded robust CV (%) accepted for public leaderboard uploads. */
export const V4_UPLOAD_MAX_CV_PERCENT = 10.0;

const PRESET_WEIGHTS: Record<string, number> = {
  quick: 0.42,
  best: 0.43,
  cleanup: 0.15,
};

/** Reference score used to compare results on the fixed scale. */
const REF_SCORE = 1000;

function classifyDeviceBucket(deviceType: string, deviceId: string): 'cpu' | 'gpu' | 'npu' {
  const t = deviceType.toLowerCase();
  const id = deviceId.toLowerCase();
  if (t === 'cpu' || id === 'cpu') return 'cpu';
  if (t === 'coreml' || t === 'npu' || id === 'neural-engine' || id.includes('npu')) return 'npu';
  return 'gpu';
}

export function backendDisplay(deviceType: string): string {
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

// The engine (localsr/core/hardware.py, clean_cpu_name) and the leaderboard server clean a
// processor's brand the same way; cases in cpu-names.fixture.json. Change all three together.
const CPU_NAME_NOISE: RegExp[] = [
  /\((?:R|TM|C)\)|[®™©]/gi, // trademark marks
  /@\s*[\d.]+\s*[GM]Hz.*$/i, // nominal clock
  /\b\d+-Core Processor\b/gi, // AMD's core count
  /\s(?:with|w\/)\s+Radeon\b.*$/i, // AMD's integrated GPU
  /\b(?:CPU|Processor)\b/gi,
  /[<>"\\]/g,
];
const CPU_NAME_MAX = 80;

/** A processor brand string as people know it ("Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz"
 * becomes "Intel Core i7-8700K"); empty when nothing but noise is left. */
export function cleanCpuName(raw: string): string {
  let name = raw;
  for (const pattern of CPU_NAME_NOISE) name = name.replace(pattern, ' ');
  let out = '';
  for (const word of name.split(/\s+/).filter(Boolean)) {
    const longer = out ? `${out} ${word}` : word;
    if (longer.length > CPU_NAME_MAX) break;
    out = longer;
  }
  return out.replace(/^[ -]+|[ -]+$/g, '');
}

/** One space between words: some drivers report names with two, which the server refuses. */
function tidyName(name: string | null | undefined): string {
  return (name ?? '').replace(/\s+/g, ' ').trim();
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

  // The engine calls the CPU device "CPU" and an Apple GPU "Apple GPU (Metal)". The CPU's
  // brand comes as its chip ("AMD Ryzen 9 7950X"); on Apple Silicon the chip's name ("Apple
  // M1 Pro") also comes with the GPU and names both.
  const chip = isAppleSilicon ? tidyName(gpuDev?.chip) : '';
  const brand = cleanCpuName(cpuDev?.chip ?? '');
  const genericCpu = !tidyName(cpuDev?.name) || tidyName(cpuDev?.name).toUpperCase() === 'CPU';
  const cpuName = tidyName(
    brand ||
      (chip && genericCpu ? chip : cpuDev?.name) ||
      (unifiedMemory && gpuDev?.name ? gpuDev.name.replace(/\s*GPU\b/i, '') : 'CPU'),
  );
  const cpuCores = result?.cpu_threads?.physical_cores ?? 0;
  const cpuLogicalCores = result?.cpu_threads?.logical_cores ?? cpuCores;
  const gpuName =
    tidyName(chip && /^apple gpu\b/i.test(tidyName(gpuDev?.name)) ? chip : gpuDev?.name) || null;
  const gpuBackend = gpuDev ? backendDisplay(gpuDev.type || gpuDev.id) : null;
  const npuName = tidyName(npuDev?.name) || null;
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

export function weightedGeometricMean(
  pairs: Array<{ score: number; weight: number }>,
): number | null {
  const valid = pairs.filter((p) => Number.isFinite(p.score) && p.score > 0 && p.weight > 0);
  if (valid.length === 0) return null;
  const totalWeight = valid.reduce((sum, p) => sum + p.weight, 0);
  if (totalWeight <= 0) return null;
  const logSum = valid.reduce((sum, p) => sum + (p.weight / totalWeight) * Math.log(p.score), 0);
  return Math.round(Math.exp(logSum));
}

export function scoreForTask(
  preset: string,
  secondsPerInputMp: number | null | undefined,
  benchmarkVersion = 'localsr-benchmark-v3',
): number | null {
  if (!secondsPerInputMp || !Number.isFinite(secondsPerInputMp) || secondsPerInputMp <= 0) {
    return null;
  }
  const references = BENCHMARK_REFERENCES[benchmarkVersion];
  if (!references || (benchmarkVersion !== 'localsr-benchmark-v3' && !(preset in references)))
    return null;
  const ref = references[preset] ?? 1.0;
  // (1000 × ref) ÷ s, as the engine (benchmark_v4_spec.part_score) and the server compute it:
  // 1000 × (ref ÷ s) rounds differently for some seconds (v4-part-scores.fixture.json).
  return Math.max(1, Math.round((1000 * ref) / secondsPerInputMp));
}

function isRowVerified(row: BenchmarkDeviceResult): boolean {
  if (row.status && row.status !== 'ok') return false;
  const bucket = classifyDeviceBucket(row.device_type, row.device);
  if (bucket !== 'cpu' && row.matched_cpu !== true) return false;
  return Boolean(row.seconds_per_input_mp && row.seconds_per_input_mp > 0);
}

function formatFixed(value: number, digits: number): string {
  return formatNumber(value, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    useGrouping: false,
  });
}

export function summarizeBenchmark(
  result: BenchmarkResult | null | undefined,
  capabilities: CapabilityInfo | null | undefined,
  tr: Translator = translate,
): FairBenchmarkSummary | null {
  if (!result) return null;
  if (result.workload_version && !BENCHMARK_REFERENCES[result.workload_version]) {
    return null;
  }
  const rows = result.device_results ?? [];
  const hardware = extractHardwareCombo(capabilities, result);
  if (rows.length === 0) return null;
  const v4 = result.workload_version === BENCHMARK_V4;

  const tasks: BenchmarkTaskScore[] = rows.map((row) => {
    const preset = row.preset || 'quick';
    const modelId = row.model_id || result.model_id || '';
    const modelName = row.model_name || result.model_name || tr('benchmark.task.defaultModel');
    const verified = isRowVerified(row);
    const taskScore = verified
      ? scoreForTask(
          preset,
          row.seconds_per_input_mp,
          result.workload_version || 'localsr-benchmark-v3',
        )
      : null;
    const label =
      preset === 'quick'
        ? tr('benchmark.task.quickUpscale', { model: modelName })
        : preset === 'best'
          ? tr('benchmark.task.bestUpscale', { model: modelName })
          : preset === 'cleanup'
            ? tr('benchmark.task.pipelineCleanup', { model: modelName })
            : modelName;
    return {
      id: `${preset}:${modelId}:${row.device}`,
      label,
      preset,
      modelId,
      device: row.device,
      deviceType: row.device_type,
      deviceName: row.device_name,
      deviceSlot: row.device_slot ?? 0,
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
  const suiteTier: BenchmarkSuiteTier = v4
    ? 'standard'
    : presetsPresent.has('quick') && presetsPresent.has('best')
      ? 'standard'
      : presetsPresent.has('quick') || presetsPresent.has('best')
        ? 'quick'
        : 'cpu_only';

  const bucketScore = (bucket: 'cpu' | 'gpu' | 'npu'): AcceleratorSummary => {
    const bucketTasks = tasks.filter(
      (t) => classifyDeviceBucket(t.deviceType, t.device) === bucket,
    );
    const verifiedTasks = bucketTasks.filter((t) => t.verified && t.score !== null);
    let bestByPreset = new Map<string, BenchmarkTaskScore>();
    if (v4) {
      // One device's own parts only: two devices are never mixed into one bucket score.
      const devices = new Map<string, Map<string, BenchmarkTaskScore>>();
      for (const t of verifiedTasks) {
        const key = `${t.deviceType}#${t.deviceSlot}`;
        const parts = devices.get(key) ?? new Map<string, BenchmarkTaskScore>();
        parts.set(t.preset, t);
        devices.set(key, parts);
      }
      let best = 0;
      for (const parts of devices.values()) {
        if (!V4_BUCKET_PARTS[bucket].every((part) => parts.has(part))) continue;
        const own = new Map(V4_BUCKET_PARTS[bucket].map((part) => [part, parts.get(part)!]));
        const value = weightedGeometricMean(
          [...own.values()].map((t) => ({ score: t.score!, weight: PRESET_WEIGHTS[t.preset] })),
        );
        if (value !== null && value > best) {
          best = value;
          bestByPreset = own;
        }
      }
    } else {
      for (const t of verifiedTasks) {
        const prev = bestByPreset.get(t.preset);
        if (!prev || (t.score ?? 0) > (prev.score ?? 0)) bestByPreset.set(t.preset, t);
      }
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
    const sample = [...bestByPreset.values()][0] ?? verifiedTasks[0] ?? bucketTasks[0];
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
        ? failedTask.statusNote || tr('benchmark.accel.failedAccuracy')
        : unsupportedOnly
          ? tr('benchmark.accel.unsupportedByModels')
          : verifiedTasks.length === 0
            ? fallbackName
              ? tr('benchmark.accel.notMeasured')
              : tr('benchmark.accel.notPresent')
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
  const overallScore =
    v4 && !V4_BUCKET_PARTS.cpu.every((part) => bestPerPreset.has(part))
      ? null
      : weightedGeometricMean(
          [...bestPerPreset.values()].map((t) => ({
            score: t.score!,
            weight: PRESET_WEIGHTS[t.preset] ?? 0.25,
          })),
        );

  const verifiedPsnrs = tasks
    .filter(
      (t) =>
        t.verified && t.psnrDb !== null && classifyDeviceBucket(t.deviceType, t.device) !== 'cpu',
    )
    .map((t) => t.psnrDb!);
  const minPsnrDb = verifiedPsnrs.length > 0 ? Math.min(...verifiedPsnrs) : null;
  const maxCvPercent = Math.max(
    result.cv_percent ?? 0,
    ...tasks.filter((t) => t.verified && t.cvPercent !== null).map((t) => t.cvPercent!),
  );
  const hasVerifiedCvs =
    result.cv_percent != null &&
    tasks.every((t) => !t.verified || (t.cvPercent !== null && Number.isFinite(t.cvPercent)));
  // The engine checks unrounded robust CV against the frozen 5% steady target.
  const stable = v4
    ? result.stable === true && hasVerifiedCvs && maxCvPercent <= 5.0
    : result.stable !== false && maxCvPercent <= 8.0;
  const cvConsistent =
    (result.stable === true && maxCvPercent <= 5.0) ||
    (result.stable === false && maxCvPercent >= 5.0);
  const thermalState = result.thermal_state || 'nominal';
  const throttled = v4
    ? !V4_THERMAL_STATES.has(thermalState)
    : /serious|critical|throttl/i.test(thermalState);
  const workloadCheck = result.workload_check ?? '';
  const specDigest = result.spec_digest || null;

  let uploadEligible = true;
  let ineligibleReason = '';
  if (!overallScore) {
    uploadEligible = false;
    ineligibleReason = tr('benchmark.ineligible.noVerified');
  } else if (!v4 || !specDigest) {
    // A v4 result without the spec digest came from a build before the freeze.
    uploadEligible = false;
    ineligibleReason = tr('benchmark.ineligible.oldVersion');
  } else if (workloadCheck !== 'ok') {
    uploadEligible = false;
    ineligibleReason = tr('benchmark.ineligible.workloadCheck');
  } else if (suiteTier === 'cpu_only') {
    uploadEligible = false;
    ineligibleReason = tr('benchmark.ineligible.cpuOnly');
  } else if (
    v4 ? !hasVerifiedCvs || !cvConsistent || maxCvPercent > V4_UPLOAD_MAX_CV_PERCENT : !stable
  ) {
    uploadEligible = false;
    ineligibleReason = tr('benchmark.ineligible.highVariance', {
      cv: formatFixed(maxCvPercent, 1),
    });
  } else if (throttled) {
    uploadEligible = false;
    ineligibleReason = tr('benchmark.ineligible.thermalThrottling', {
      state: thermalState,
    });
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
    workloadCheck,
    specDigest,
    sweepRevision: result.sweep_revision ?? null,
  };
}

/** The leaderboard body (schema 3) for a benchmark v4 result; null for anything else, since
 * the leaderboard takes v4 only. `archSpeeds` are the architecture sweep's rows the window
 * showed (benchmark_share_model_speeds). */
export function buildLeaderboardSubmission(
  summary: FairBenchmarkSummary,
  appVersion: string,
  cpuAvx2 = false,
  archSpeeds?: LeaderboardArchSpeed[],
): LeaderboardSubmission | null {
  if (!summary.overallScore || summary.benchmarkVersion !== BENCHMARK_V4 || !summary.specDigest)
    return null;
  const verifiedWorkloads = summary.tasks
    .filter((t) => t.verified && t.score !== null && t.secondsPerInputMp !== null)
    .map((t) => ({
      preset: t.preset,
      model_id: t.modelId,
      device_type: t.deviceType,
      device_slot: t.deviceSlot,
      score: t.score!,
      seconds_per_input_mp: t.secondsPerInputMp!,
      psnr_db: t.psnrDb !== null ? Number(t.psnrDb.toFixed(2)) : null,
      cv_percent: Number((t.cvPercent ?? 0).toFixed(2)),
    }));
  const arch = archSpeeds ?? [];

  return {
    schema_version: 3,
    benchmark_version: summary.benchmarkVersion,
    spec_digest: summary.specDigest,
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
      workload_check: summary.workloadCheck,
    },
    sweep_revision: arch.length ? (summary.sweepRevision ?? 0) : 0,
    arch_speeds: arch,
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

/** A number from a number or numeric text; an object or an array is never converted. */
function numeric(value: unknown): number {
  if (typeof value === 'number') return value;
  if (typeof value === 'string' && value.trim() !== '') return Number(value);
  return Number.NaN;
}

function validScore(value: unknown): number | null {
  const num = numeric(value);
  if (!Number.isFinite(num) || num <= 0 || num > 999_999) return null;
  return Math.round(num);
}

function medianOf(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid] : Math.round((sorted[mid - 1] + sorted[mid]) / 2);
}

export function normalizeHardwareKey(entry: {
  cpu: string;
  gpu: string | null;
  gpuBackend?: string | null;
  npu: string | null;
  ramGb: number;
  unifiedMemory: boolean;
  os: string;
  suiteTier?: BenchmarkSuiteTier;
  benchmarkVersion?: string;
}): string {
  const cleanChip = (s: string | null) =>
    (s || '')
      .toLowerCase()
      .replace(/\(\d+c\)/g, '')
      .replace(/\b(nvidia geforce|amd radeon|gpu|graphics)\b/g, '')
      .replace(/[^a-z0-9]+/g, ' ')
      .trim();
  return [
    // One processor under its registry string and its clean name is one group (as the server).
    cleanChip(cleanCpuName(entry.cpu) || entry.cpu),
    cleanChip(entry.gpu),
    // The server keeps one GPU through two backends (CUDA, DirectML) as two groups.
    (entry.gpuBackend || '').trim().toLowerCase(),
    cleanChip(entry.npu),
    entry.ramGb || 0,
    entry.unifiedMemory ? 'u' : 'd',
    entry.os.toLowerCase(),
    entry.suiteTier || 'standard',
    entry.benchmarkVersion || 'localsr-benchmark-v3',
  ].join('|');
}

export function aggregateCommunityEntries(entries: LeaderboardEntry[]): LeaderboardEntry[] {
  const groups = new Map<string, LeaderboardEntry[]>();
  for (const entry of entries) {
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
      key: '',
      overall: medianOf(overalls) ?? sample.overall,
      gpuScore: medianOf(gpus),
      cpuScore: medianOf(cpus),
      npuScore: medianOf(npus),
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
      rec.scores && typeof rec.scores === 'object' ? (rec.scores as Record<string, unknown>) : null;
    const overall = validScore(scores?.overall ?? rec.overall);
    if (overall === null) continue;

    const hwCpu =
      hw?.cpu && typeof hw.cpu === 'object' ? (hw.cpu as Record<string, unknown>) : null;
    const hwGpu =
      hw?.gpu && typeof hw.gpu === 'object' ? (hw.gpu as Record<string, unknown>) : null;
    const hwNpu =
      hw?.npu && typeof hw.npu === 'object' ? (hw.npu as Record<string, unknown>) : null;

    const cpu = cleanLabel(hwCpu?.name ?? hw?.cpu ?? rec.cpu, 80) || 'CPU';
    const gpu = cleanLabel(hwGpu?.name ?? hw?.gpu ?? rec.gpu, 80) || null;
    const gpuBackend = cleanLabel(hwGpu?.backend ?? rec.gpuBackend ?? rec.gpu_backend, 24) || null;
    const gpuVramRaw = numeric(hwGpu?.vram_gb ?? rec.gpuVramGb ?? rec.gpu_vram_gb ?? 0);
    const gpuVramGb =
      Number.isFinite(gpuVramRaw) && gpuVramRaw > 0 && gpuVramRaw <= 512
        ? Math.round(gpuVramRaw)
        : null;
    const npu = cleanLabel(hwNpu?.name ?? hw?.npu ?? rec.npu, 80) || null;
    const ramRaw = numeric(hw?.ram_gb ?? rec.ramGb ?? rec.ram_gb ?? 0);
    const ramGb = Number.isFinite(ramRaw) && ramRaw > 0 && ramRaw <= 4096 ? Math.round(ramRaw) : 0;
    const unifiedMemory = Boolean(
      hw?.unified_memory ?? hwGpu?.unified_memory ?? rec.unifiedMemory ?? rec.unified_memory,
    );
    const os = sanitizeOsLabel(cleanLabel(hw?.os ?? rec.os, 32) || 'Desktop');
    const benchmarkVersion =
      cleanLabel(rec.benchmark_version ?? rec.benchmarkVersion, 32) || 'localsr-benchmark-v3';
    if (!BENCHMARK_REFERENCES[benchmarkVersion]) continue;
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
    const fullCombo = cleanLabel(rec.hardware_combo ?? rec.combo, 300) || fallbackCombo;
    const comboChars = Array.from(fullCombo);
    const combo =
      comboChars.length <= 140 ? fullCombo : `${comboChars.slice(0, 139).join('').trimEnd()}…`;
    const runsRaw = numeric(rec.runs ?? rec.sample_count ?? rec.count ?? 1);
    const runs =
      Number.isFinite(runsRaw) && runsRaw >= 1 ? Math.min(999_999, Math.round(runsRaw)) : 1;
    const minOverall = validScore(rec.min_overall ?? rec.minOverall) ?? overall;
    const maxOverall = validScore(rec.max_overall ?? rec.maxOverall) ?? overall;

    parsed.push({
      id: cleanLabel(rec.id, 64) || `community-${i}`,
      key: '',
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
      runs,
      minOverall: Math.min(minOverall, overall),
      maxOverall: Math.max(maxOverall, overall),
      suiteTier,
      benchmarkVersion,
    });
  }
  return aggregateCommunityEntries(parsed).map((entry, index) => ({
    ...entry,
    key: `board:${index}`,
  }));
}

/**
 * Split an entry into the chips of line 1 and the memory, system and spread of line 2.
 * The spread is the overall score's, so it is only named in the Overall category.
 */
export function formatEntryHardware(
  entry: LeaderboardEntry,
  bucket: LeaderboardBucket = 'overall',
  tr: Translator = translate,
): {
  headline: string;
  details: string;
} {
  const chips: string[] = [entry.cpu];
  if (entry.gpu) {
    const cpuLower = entry.cpu.toLowerCase();
    const gpuLower = entry.gpu.toLowerCase();
    if (gpuLower !== cpuLower && !gpuLower.startsWith(`${cpuLower} gpu`)) {
      const vram = !entry.unifiedMemory && entry.gpuVramGb ? ` (${entry.gpuVramGb} GB)` : '';
      chips.push(`${entry.gpu}${vram}`);
    } else if (
      entry.gpuBackend &&
      !entry.gpu.toLowerCase().includes(entry.gpuBackend.toLowerCase())
    ) {
      chips[0] = `${entry.cpu} (${entry.gpuBackend})`;
    }
  }
  if (entry.npu) {
    const shortNpu = entry.npu === 'Apple Neural Engine' ? 'Neural Engine' : entry.npu;
    chips.push(shortNpu);
  }
  const memory: string[] = [];
  if (entry.ramGb > 0) {
    const gb = formatNumber(entry.ramGb, { useGrouping: false });
    memory.push(
      entry.unifiedMemory
        ? tr('benchmark.hardware.unifiedMemory', { gb })
        : tr('benchmark.hardware.ramMemory', { gb }),
    );
  }
  if (entry.os) memory.push(entry.os);
  const parts = [memory.join(', ')].filter(Boolean);
  const runs = entry.runs ?? 1;
  if (runs > 1) {
    parts.push(
      tr('benchmark.leaderboard.resultCount', { count: runs, formatted: formatNumber(runs) }),
    );
    if (
      bucket === 'overall' &&
      entry.minOverall &&
      entry.maxOverall &&
      entry.maxOverall > entry.minOverall
    ) {
      parts.push(`${formatNumber(entry.minOverall)}–${formatNumber(entry.maxOverall)}`);
    }
  }
  return {
    headline: chips.join(' + '),
    details: parts.join(' · '),
  };
}

function scoreInBucket(entry: LeaderboardEntry, bucket: LeaderboardBucket): number | null {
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
}

function byCodeUnit(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

/**
 * The order and ranks of the public page (C28): the category's score, highest first; equal
 * scores share a rank (1, 2, 2, 4) and are listed by name, then id. A computer without a score
 * in the category is not listed.
 */
export function rankEntries(
  entries: LeaderboardEntry[],
  bucket: LeaderboardBucket,
): Array<LeaderboardEntry & { rank: number }> {
  const scored = entries.filter((entry) => scoreInBucket(entry, bucket) !== null);
  scored.sort(
    (a, b) =>
      scoreInBucket(b, bucket)! - scoreInBucket(a, bucket)! ||
      byCodeUnit(a.combo.toLowerCase(), b.combo.toLowerCase()) ||
      byCodeUnit(a.id, b.id),
  );
  let rank = 0;
  let previous: number | null = null;
  return scored.map((entry, index) => {
    const score = scoreInBucket(entry, bucket)!;
    if (score !== previous) {
      rank = index + 1;
      previous = score;
    }
    return { ...entry, rank };
  });
}

function bucketLabel(bucket: LeaderboardBucket, tr: Translator): string {
  return bucket === 'overall' ? tr('benchmark.bucket.overall') : bucket.toUpperCase();
}

export function boardVersionFor(
  summary: Pick<FairBenchmarkSummary, 'benchmarkVersion'> | null,
  communityEntries: Pick<LeaderboardEntry, 'benchmarkVersion'>[],
): string {
  if (summary?.benchmarkVersion) return summary.benchmarkVersion;
  // Without a local result, the newest version on the board; an empty board is a v4 board.
  if (
    !communityEntries.length ||
    communityEntries.some((entry) => entry.benchmarkVersion === BENCHMARK_V4)
  )
    return BENCHMARK_V4;
  return communityEntries.some((entry) => entry.benchmarkVersion === 'localsr-benchmark-v3.1')
    ? 'localsr-benchmark-v3.1'
    : 'localsr-benchmark-v3';
}

export function comparableBoardEntries<T extends Pick<LeaderboardEntry, 'benchmarkVersion'>>(
  communityEntries: T[],
  version: string,
): T[] {
  return communityEntries.filter(
    (entry) => (entry.benchmarkVersion || 'localsr-benchmark-v3') === version,
  );
}

export function computePlacement(
  summary: FairBenchmarkSummary | null,
  bucket: LeaderboardBucket = 'overall',
  options: ComputePlacementOptions = {},
  tr: Translator = translate,
): LeaderboardPlacement {
  const {
    communityEntries = [],
    osFilter = 'all',
    isShared = false,
    serverRank = null,
    serverTotal = null,
  } = options;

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
  const vsRefRatio = currentScore !== null ? currentScore / REF_SCORE : null;

  const currentDraft: LeaderboardEntry | null =
    summary && currentScore !== null
      ? {
          id: 'this-machine',
          key: 'own:this-machine',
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
          suiteTier: summary.suiteTier,
          benchmarkVersion: summary.benchmarkVersion,
        }
      : null;
  const currentKey = currentDraft ? normalizeHardwareKey(currentDraft) : '';

  const comparisonVersion = boardVersionFor(summary, communityEntries);
  const comparable = comparableBoardEntries(communityEntries, comparisonVersion);
  const listed = rankEntries(
    comparable.filter((entry) => osFilter === 'all' || entry.os === osFilter),
    bucket,
  );
  const total = listed.length;

  // The same hardware on the board: the peers to compare with. After sharing, one of the
  // results is this computer's own and is not a peer.
  let peerComparison: PeerHardwareComparison | null = null;
  let sharedRowId: string | null = null;
  if (currentDraft && currentScore !== null) {
    const same = comparable.find((entry) => normalizeHardwareKey(entry) === currentKey);
    const sameScore = same ? scoreInBucket(same, bucket) : null;
    if (same && sameScore !== null) {
      const peers = Math.max(0, (same.runs ?? 1) - (isShared ? 1 : 0));
      if (peers > 0) {
        peerComparison = {
          runs: peers,
          medianScore: sameScore,
          deltaPercent: Math.round(((currentScore - sameScore) / Math.max(1, sameScore)) * 100),
        };
      }
      if (isShared) sharedRowId = same.id;
    }
  }

  const entries: PlacedLeaderboardEntry[] = listed.map((entry) =>
    entry.id === sharedRowId ? { ...entry, isCurrent: true, isShared: true } : entry,
  );

  // An unshared result stands where its score falls, without a rank, behind equal scores.
  // It never changes another row's rank. An empty board has nothing to stand in.
  let wouldBe: LeaderboardPlacement['wouldBe'] = null;
  if (
    currentDraft &&
    currentScore !== null &&
    !isShared &&
    listed.length > 0 &&
    (osFilter === 'all' || currentDraft.os === osFilter)
  ) {
    const higher = listed.filter((entry) => scoreInBucket(entry, bucket)! > currentScore).length;
    const at = listed.filter((entry) => scoreInBucket(entry, bucket)! >= currentScore).length;
    entries.splice(at, 0, { ...currentDraft, rank: null, isCurrent: true, isShared: false });
    wouldBe = { rank: higher + 1, total: Math.max(total, higher + 1) };
  }

  const sharedRow = entries.find((entry) => entry.isCurrent && entry.isShared);
  let rank = sharedRow?.rank ?? null;
  let rankTotal = total;
  // Right after sharing, before the board reloads, the server's own answer stands in.
  if (
    rank === null &&
    isShared &&
    bucket === 'overall' &&
    osFilter === 'all' &&
    serverRank !== null &&
    serverRank > 0 &&
    serverTotal !== null &&
    serverTotal >= serverRank
  ) {
    rank = serverRank;
    rankTotal = serverTotal;
  }

  let rankBox: RankBox | null = null;
  if (rank !== null) {
    rankBox = {
      label: bucketLabel(bucket, tr),
      text: tr('benchmark.leaderboard.rankOf', {
        rank: formatNumber(rank),
        total: formatNumber(rankTotal),
      }),
      wouldBe: false,
    };
  } else if (wouldBe) {
    rankBox = {
      label: bucketLabel(bucket, tr),
      text: tr('benchmark.leaderboard.wouldBeRankOf', {
        rank: formatNumber(wouldBe.rank),
        total: formatNumber(wouldBe.total),
      }),
      wouldBe: true,
    };
  }

  return {
    bucket,
    score: currentScore,
    rank,
    total: rankTotal,
    wouldBe,
    rankBox,
    vsRefRatio,
    peerComparison,
    entries,
  };
}

export function windowLeaderboardEntries(
  entries: PlacedLeaderboardEntry[],
  query: string,
  limit = 12,
  tr: Translator = translate,
): WindowedLeaderboardResult {
  const tokens = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  const currentSearchLabel = `this computer ${tr('benchmark.thisComputer')}`;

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
            entry.isCurrent ? currentSearchLabel : '',
          ]
            .join(' ')
            .toLowerCase();
          return tokens.every((tok) => haystack.includes(tok));
        });

  // The unshared row is not a computer of the board: the foot counts the others.
  const counted = matched.filter((entry) => !(entry.isCurrent && !entry.isShared)).length;
  const done = (items: WindowedLeaderboardItem[], hasMore: boolean): WindowedLeaderboardResult => ({
    items,
    totalMatched: counted,
    shown: items.filter(
      (item) => item.type === 'entry' && !(item.entry.isCurrent && !item.entry.isShared),
    ).length,
    hasMore,
  });
  const asItems = (list: PlacedLeaderboardEntry[]): WindowedLeaderboardItem[] =>
    list.map((entry) => ({ type: 'entry', entry }));

  if (matched.length <= limit) return done(asItems(matched), false);
  if (tokens.length > 0) return done(asItems(matched.slice(0, limit)), true);

  const currentIdx = matched.findIndex((entry) => entry.isCurrent);
  if (currentIdx < 0 || currentIdx < limit) return done(asItems(matched.slice(0, limit)), true);

  // The top rows and a neighbourhood around this computer, so nobody hunts through hundreds.
  const topCount = Math.max(5, limit - 5);
  const around = limit - topCount;
  const aroundStart = Math.max(
    topCount,
    Math.min(currentIdx - Math.floor(around / 2), matched.length - around),
  );
  const aroundEnd = Math.min(matched.length, aroundStart + around);
  const items = asItems(matched.slice(0, topCount));
  const hiddenCount = aroundStart - topCount;
  if (hiddenCount > 0) {
    items.push({
      type: 'gap',
      hiddenCount,
      fromRank: matched[topCount].rank,
      toRank: matched[aroundStart - 1].rank,
      revealLimit: Math.min(matched.length, currentIdx + Math.ceil(around / 2) + 1),
    });
  }
  for (let i = aroundStart; i < aroundEnd; i += 1) items.push({ type: 'entry', entry: matched[i] });
  return done(items, aroundEnd < matched.length || hiddenCount > 0);
}

export function formatPlainBenchmarkSummary(
  summary: FairBenchmarkSummary,
  appVersion: string,
  tr: Translator = translate,
): string {
  const scoreValue = (score: number | null) =>
    score !== null ? formatNumber(score, { useGrouping: false }) : '—';
  const lines = [
    tr('benchmark.plainSummary.header', {
      version: appVersion,
      benchmarkVersion: summary.benchmarkVersion,
      suiteTier: summary.suiteTier,
    }),
    tr('benchmark.plainSummary.hardware', { hardware: summary.hardware.display }),
    tr('benchmark.plainSummary.overallScore', {
      score: scoreValue(summary.overallScore),
      reference: formatNumber(REF_SCORE),
    }),
    tr('benchmark.plainSummary.subScores', {
      cpu: scoreValue(summary.cpuScore),
      gpu: scoreValue(summary.gpuScore),
      npu: scoreValue(summary.npuScore),
    }),
    tr('benchmark.plainSummary.stability', {
      status: tr(
        summary.stable ? 'benchmark.plainSummary.stable' : 'benchmark.plainSummary.unstable',
      ),
      cv: formatFixed(summary.maxCvPercent, 1),
      thermal: summary.thermalState,
    }),
    '',
    tr('benchmark.plainSummary.tasksHeading'),
    ...summary.tasks.map((t) => {
      const rate = t.secondsPerInputMp
        ? tr('benchmark.plainSummary.rate', { seconds: formatFixed(t.secondsPerInputMp, 2) })
        : '—';
      const acc = t.verified
        ? t.psnrDb
          ? tr('benchmark.plainSummary.psnr', { db: formatFixed(t.psnrDb, 1) })
          : tr('benchmark.plainSummary.verified')
        : t.status;
      return tr('benchmark.plainSummary.taskLine', {
        label: t.label,
        device: t.deviceName,
        score: scoreValue(t.score),
        rate,
        accuracy: acc,
      });
    }),
  ];
  return lines.join('\n');
}
