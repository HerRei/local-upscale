import { formatRoughDuration, spokenRoughDuration } from './format';
import type { BenchmarkResult, DeviceInfo } from './types';

/** One speed the engine's own record of finished jobs holds (`model_speeds`). */
export interface SpeedEntry {
  model_id: string;
  /** Seconds per megapixel of the step's output; `run` for a step on one fixed-size picture. */
  unit: 'megapixel' | 'run';
  seconds: number;
  backend: string;
  updated: number;
}

/** The typical time of the user's own finished video, interpolation, edit and bundle jobs. */
export interface ModelRun {
  model_id: string;
  unit: 'frame' | 'edit' | 'photo';
  seconds: number;
  /** The workload it was measured on: sizes of a video, the size, steps and speed of an edit. */
  detail: {
    width?: number;
    height?: number;
    target_resolution?: number;
    output_scale?: number;
    step?: string;
    max_dimension?: number;
    steps?: number;
    speed?: string;
  };
}

export interface ModelSpeedsAnswer {
  speeds: SpeedEntry[];
  runs: ModelRun[];
}

export const NO_SPEEDS: ModelSpeedsAnswer = { speeds: [], runs: [] };

/** Where a time comes from: the user's own jobs, the Benchmark, another model's speed, or hardware. */
export type TimeBasis = 'jobs' | 'benchmark' | 'estimate' | 'hardware';

export interface HardwareContext {
  device?: DeviceInfo | null;
  systemRamBytes?: number;
}

export interface ModelTime {
  seconds: number;
  basis: TimeBasis;
  /** For an estimate: the model whose measured speed it was scaled from. */
  anchor?: string;
  /** DDColor: one run takes the same time for every photo. */
  perRun?: boolean;
}

/** The job a time is for. */
export interface Reference {
  /** Megapixels of output the time is for. */
  megapixels: number;
  /** The details' second line: `1 MP photo to 16 MP`. */
  job: string;
  /** The job as a rating row says it aloud after `for`: `a 1 MP photo`. */
  spoken: string;
}

export type ListKind = 'photos' | 'illustration' | 'fix' | 'job';

export interface TimedModel {
  model_id: string;
  architecture?: string;
  native_scale: number;
  relative_time?: number;
}

export interface JobPhoto {
  width: number;
  height: number;
}

/** The job a model's time is for: the list's own, or the selected photo when one is open. */
export function referenceFor(
  model: Pick<TimedModel, 'native_scale'>,
  jobPhoto?: JobPhoto,
): Reference {
  const scale = Math.max(1, model.native_scale);
  if (jobPhoto && jobPhoto.width > 0 && jobPhoto.height > 0) {
    return {
      megapixels: (jobPhoto.width * jobPhoto.height * scale * scale) / 1e6,
      job: `this photo, ${jobPhoto.width} × ${jobPhoto.height}`,
      spoken: 'this photo',
    };
  }
  if (scale > 1) {
    return {
      megapixels: scale * scale,
      job: `1 MP photo to ${scale * scale} MP`,
      spoken: 'a 1 MP photo',
    };
  }
  return { megapixels: 12, job: '12 MP photo', spoken: 'a 12 MP photo' };
}

/** What a list's head says the times are for; empty for a list that has no single job. */
export function timesHead(list: ListKind, hasJobPhoto: boolean): string {
  if (list === 'job') return hasJobPhoto ? 'times for this photo' : '';
  if (list === 'fix') return 'Times for a 12 MP photo';
  return list === 'illustration' ? 'Times for a 1 MP picture' : 'Times for a 1 MP photo';
}

interface Anchor {
  model_id: string;
  /** Seconds per megapixel of output. */
  speed: number;
  relative: number;
  neuralEngine: boolean;
  updated: number;
}

function usesCoreMl(backend: string): boolean {
  return backend.endsWith('+coreml');
}

/** Per output megapixel, what the Benchmark measured on the selected device for each model. */
function benchmarkSpeeds(
  benchmark: BenchmarkResult | null | undefined,
  deviceId: string,
): Map<string, number> {
  const found = new Map<string, number>();
  if (!benchmark) return found;
  for (const entry of benchmark.device_results ?? []) {
    const seconds = entry.seconds_per_input_mp;
    const modelId = entry.model_id ?? benchmark.model_id;
    if (entry.device !== deviceId || !modelId || !seconds || seconds <= 0) continue;
    const scale =
      benchmark.benchmarked_models?.find((model) => model.model_id === modelId)?.scale ||
      benchmark.scale ||
      1;
    if (!found.has(modelId)) found.set(modelId, seconds / (scale * scale));
  }
  return found;
}

export interface TimeInput {
  model: TimedModel;
  /** Every catalog model, for the anchors' `relative_time`. */
  catalog: TimedModel[];
  speeds: SpeedEntry[];
  benchmark?: BenchmarkResult | null;
  /** The device the speeds were asked for. */
  deviceId: string;
  /** Whether this model would run on the Neural Engine (Core ML); no estimate crosses it. */
  neuralEngine: boolean;
  reference: Reference;
  /** Optional host hardware info for cold-start estimates before any run or Benchmark. */
  hardware?: HardwareContext;
}

const M1_PRO_MPS_S_PER_OUTPUT_MP = 0.8337;
const M1_PRO_COREML_S_PER_OUTPUT_MP = 0.3878;

const FIXED_RUN_M1_PRO_SECONDS: Record<string, number> = {
  ddcolor_modelscope: 14.3,
  birefnet_general: 25.3,
  migan: 2.2,
  cidnet_lowlight: 6.8,
  localsr_faces_x1: 1.2,
  face_landmarker_bundle: 0.4,
  ppocrv4_text_detector: 0.5,
  localsr_diagnosis_v2: 0.4,
};

const FALLBACK_RELATIVE_TIME: Record<string, number> = {
  // Same width-64 NAFNet architecture (272 MB) as nafnet_gopro_deblur.
  nafnet_reds_deblur: 6.9,
};

/**
 * Duration multiplier relative to Apple M1 Pro 16 GB (`1.0` = M1 Pro speed, `< 1` = faster,
 * `> 1` = slower). Used only as a cold-start fallback until a real run is saved.
 */
export function hardwareDurationMultiplier(deviceId: string, hardware?: HardwareContext): number {
  const dev = hardware?.device;
  const type = (dev?.type ?? deviceId).toLowerCase();
  const name = (dev?.chip?.trim() || dev?.name || '').toLowerCase();
  if (type === 'cpu' || deviceId === 'cpu') {
    return 6.5;
  }
  if (type === 'mps' || deviceId === 'mps') {
    const genBoost = /\bm4\b/.test(name)
      ? 0.72
      : /\bm3\b/.test(name)
        ? 0.84
        : /\bm2\b/.test(name)
          ? 0.92
          : 1.0;
    if (/\bultra\b/.test(name)) return 0.36 * genBoost;
    if (/\bmax\b/.test(name)) return 0.56 * genBoost;
    if (/\bpro\b/.test(name)) return 1.0 * genBoost;
    return 1.45 * genBoost;
  }
  if (dev?.is_integrated) {
    return 2.2;
  }
  const vramGb = (dev?.total_memory ?? 0) / 1024 ** 3;
  if (vramGb >= 20) return 0.24;
  if (vramGb >= 14) return 0.38;
  if (vramGb >= 10) return 0.52;
  if (vramGb >= 7) return 0.76;
  if (vramGb > 0) return 1.15;
  return 0.75;
}

/**
 * The time of one job with a model on the selected device, and where it comes from: the
 * user's own jobs, then the Benchmark, then an estimate scaled from another model's measured
 * speed by the catalog's `relative_time`; otherwise none. One function serves the row and the
 * details, so they cannot disagree.
 */
export function modelTime(input: TimeInput): ModelTime | undefined {
  const { model, catalog, speeds, benchmark, deviceId, reference } = input;
  const own = speeds.find((entry) => entry.model_id === model.model_id);
  if (own?.unit === 'run') return { seconds: own.seconds, basis: 'jobs', perRun: true };
  if (own) return { seconds: own.seconds * reference.megapixels, basis: 'jobs' };
  const measured = benchmarkSpeeds(benchmark, deviceId);
  const benchmarked = measured.get(model.model_id);
  if (benchmarked) return { seconds: benchmarked * reference.megapixels, basis: 'benchmark' };
  // A step on a fixed picture cannot be scaled by megapixels, and a model not yet weighed
  // against Real-ESRGAN has no ratio to scale by unless cold-start hardware estimation is active.
  const rawRelative = model.relative_time ?? 0;
  const relative =
    rawRelative > 0
      ? rawRelative
      : input.hardware
        ? (FALLBACK_RELATIVE_TIME[model.model_id] ?? 0)
        : 0;
  if (model.architecture === 'DDColor' || relative <= 0) {
    if (input.hardware) {
      const fixedM1 =
        FIXED_RUN_M1_PRO_SECONDS[model.model_id] ??
        (model.architecture === 'DDColor' ? 14.3 : undefined);
      if (fixedM1 !== undefined) {
        const mult = hardwareDurationMultiplier(deviceId, input.hardware);
        return { seconds: fixedM1 * mult, basis: 'hardware', perRun: true };
      }
    }
    return undefined;
  }
  const weight = new Map(catalog.map((entry) => [entry.model_id, entry.relative_time ?? 0]));
  const jobs: Anchor[] = speeds
    .filter((entry) => entry.unit === 'megapixel' && entry.model_id !== model.model_id)
    .map((entry) => ({
      model_id: entry.model_id,
      speed: entry.seconds,
      relative: weight.get(entry.model_id) ?? 0,
      neuralEngine: usesCoreMl(entry.backend),
      updated: entry.updated,
    }));
  const fromBenchmark: Anchor[] = [...measured].map(([modelId, speed]) => ({
    model_id: modelId,
    speed,
    relative: weight.get(modelId) ?? 0,
    neuralEngine: false,
    updated: 0,
  }));
  const usable = (anchors: Anchor[]): Anchor[] =>
    anchors.filter((anchor) => anchor.relative > 0 && anchor.neuralEngine === input.neuralEngine);
  const nearest = (anchors: Anchor[]): Anchor | undefined =>
    [...anchors].sort(
      (left, right) =>
        Math.abs(left.relative - relative) - Math.abs(right.relative - relative) ||
        right.updated - left.updated,
    )[0];
  const anchor = nearest(usable(jobs)) ?? nearest(usable(fromBenchmark));
  if (anchor) {
    return {
      seconds: ((anchor.speed * relative) / anchor.relative) * reference.megapixels,
      basis: 'estimate',
      anchor: anchor.model_id,
    };
  }
  if (!input.hardware) return undefined;
  // Cross-backend Mac fallback (e.g. Benchmark ran on MPS while this model uses Core ML) or
  // pure hardware-profile baseline before any Benchmark/job has run.
  const crossAnchor = nearest(
    [...jobs, ...fromBenchmark].filter((candidate) => candidate.relative > 0),
  );
  if (crossAnchor && (deviceId === 'mps' || input.hardware.device?.type === 'mps')) {
    const backendRatio = input.neuralEngine
      ? M1_PRO_COREML_S_PER_OUTPUT_MP / M1_PRO_MPS_S_PER_OUTPUT_MP
      : M1_PRO_MPS_S_PER_OUTPUT_MP / M1_PRO_COREML_S_PER_OUTPUT_MP;
    return {
      seconds:
        ((crossAnchor.speed * backendRatio * relative) / crossAnchor.relative) *
        reference.megapixels,
      basis: 'hardware',
    };
  }
  const basePerOutputMp =
    (input.neuralEngine ? M1_PRO_COREML_S_PER_OUTPUT_MP : M1_PRO_MPS_S_PER_OUTPUT_MP) *
    hardwareDurationMultiplier(deviceId, input.hardware);
  return {
    seconds: basePerOutputMp * relative * reference.megapixels,
    basis: 'hardware',
  };
}

/** A rating as the row and the details show it. */
export interface TimeCell {
  title?: string;
  /** `≈ 12 s`. */
  text: string;
  /** Source and workload label. */
  basis: string;
  /** Read aloud in place of the two. */
  spoken: string;
  /** The duration alone, read aloud: `about 12 seconds`. */
  duration: string;
}

export function timeCell(
  time: ModelTime,
  reference: Reference,
  options?: { forVideo?: boolean },
): TimeCell | undefined {
  const perFrame = Boolean(options?.forVideo);
  const text = formatRoughDuration(time.seconds, perFrame);
  if (!text) return undefined;
  const isEstimate = time.basis === 'estimate' || time.basis === 'hardware';
  if (perFrame) {
    const basis =
      time.basis === 'hardware'
        ? 'per frame · rough estimate'
        : isEstimate
          ? 'per frame · estimate'
          : 'per frame · measured';
    const duration = spokenRoughDuration(time.seconds, true);
    return { text, basis, spoken: `${duration}, ${basis}`, duration };
  }
  const basis = time.basis === 'hardware' ? 'rough estimate' : isEstimate ? 'estimate' : 'measured';
  const job = time.perRun ? 'a photo' : reference.spoken;
  const duration = spokenRoughDuration(time.seconds);
  return { text, basis, spoken: `${duration} for ${job}, ${basis}`, duration };
}

/** The time of a video, interpolation, edit or photo-bundle model from the user's own saved jobs. */
export function runCell(run: ModelRun): TimeCell | undefined {
  if (run.unit === 'photo') {
    const text = formatRoughDuration(run.seconds);
    if (!text) return undefined;
    const duration = spokenRoughDuration(run.seconds);
    const job = run.detail.step === 'dereflect' ? 'a 12 MP photo' : 'a 1 MP photo';
    return {
      text,
      basis: 'measured',
      spoken: `${duration} for ${job}, measured`,
      duration,
    };
  }
  const perFrame = run.unit === 'frame';
  const text = formatRoughDuration(run.seconds, perFrame);
  if (!text) return undefined;
  const per = perFrame ? 'per frame' : 'per edit';
  const duration = spokenRoughDuration(run.seconds, perFrame);
  return { text, basis: `${per} · measured`, spoken: `${duration} ${per}, measured`, duration };
}

export interface BundleEstimate {
  cell: TimeCell;
  job: string;
  basisText: string;
}

/**
 * Cold-start hardware speed estimate for Video, Interpolation, Edit, Kandinsky, and WindowSeat
 * before the user has run that model. Once run once, `saved_model_runs` replaces this forever.
 */
export function hardwareBundleEstimate(
  kind: 'video' | 'interpolation' | 'edit' | 'photo_bundle' | 'reflection',
  modelId: string,
  deviceId: string,
  unitName: string,
  hardware?: HardwareContext,
  options?: { speed?: 'full' | 'lightning'; cpuOnly?: boolean },
): BundleEstimate | undefined {
  const mult = options?.cpuOnly ? 1.0 : hardwareDurationMultiplier(deviceId, hardware);
  const id = modelId.toLowerCase();
  if (kind === 'video') {
    if (id === 'kandinsky_vsr_2_q8') return undefined;
    let baseM1PerFrame = 38;
    if (id.includes('flashvsr')) baseM1PerFrame = 42;
    else if (id.includes('7b')) baseM1PerFrame = id.includes('q4') ? 68 : 82;
    else if (id.includes('3b')) baseM1PerFrame = id.includes('q4') ? 36 : 44;
    const seconds = Math.max(0.2, baseM1PerFrame * mult);
    const text = formatRoughDuration(seconds, true);
    if (!text) return undefined;
    const duration = spokenRoughDuration(seconds, true);
    return {
      cell: {
        text,
        basis: 'per frame · rough estimate',
        spoken: `${duration}, per frame, rough estimate`,
        duration,
      },
      job: '1080p target · per frame · rough estimate',
      basisText: `A rough estimate for ${unitName}.`,
    };
  }
  if (kind === 'interpolation') {
    const seconds = Math.max(0.05, 0.38 * mult);
    const text = formatRoughDuration(seconds, true);
    if (!text) return undefined;
    const duration = spokenRoughDuration(seconds, true);
    return {
      cell: {
        text,
        basis: 'per frame · rough estimate',
        spoken: `${duration}, per frame, rough estimate`,
        duration,
      },
      job: '1080p · per frame made · rough estimate',
      basisText: `A rough estimate for ${unitName}.`,
    };
  }
  if (kind === 'photo_bundle') {
    // VOSR 2.0 was measured at ~34.7 s for 4096^2 (25 tiles) on RX 9060 XT (ratio 0.38):
    // 3.65 s/tile * 25 tiles = 91.25 s at M1 Pro baseline (1.0).
    const baseM1 = id.includes('vosr') ? 25 * 3.65 : id.includes('bf16') ? 115 : 80;
    const seconds = Math.max(5, baseM1 * mult);
    const text = formatRoughDuration(seconds);
    if (!text) return undefined;
    const duration = spokenRoughDuration(seconds);
    return {
      cell: {
        text,
        basis: 'rough estimate',
        spoken: `${duration} for a 1 MP photo, rough estimate`,
        duration,
      },
      job: '1 MP photo to 16 MP',
      basisText: `A rough estimate for ${unitName}.`,
    };
  }
  if (kind === 'reflection') {
    const baseM1 = id.includes('q4') ? 125 : id.includes('q3') ? 105 : 85;
    const seconds = Math.max(5, baseM1 * mult);
    const text = formatRoughDuration(seconds);
    if (!text) return undefined;
    const duration = spokenRoughDuration(seconds);
    return {
      cell: {
        text,
        basis: 'rough estimate',
        spoken: `${duration} for a 12 MP photo, rough estimate`,
        duration,
      },
      job: '12 MP photo',
      basisText: `A rough estimate for ${unitName}.`,
    };
  }
  // kind === 'edit'
  let baseSeconds = 90;
  if (options?.cpuOnly || id.includes('mage_flow')) {
    baseSeconds = 90;
  } else if (id.includes('flux2_klein')) {
    baseSeconds = (id.includes('q8') ? 95 : 65) * mult;
  } else if (id.includes('flux3_image_klein')) {
    baseSeconds = (id.includes('q8') ? 190 : 140) * mult;
  } else if (id.includes('kandinsky_5_i2i')) {
    baseSeconds = 530 * mult;
  } else if (id.includes('qwen')) {
    const quantMult = id.includes('q8')
      ? 1.35
      : id.includes('q6') || id.includes('q5')
        ? 1.2
        : id.includes('q4')
          ? 1.05
          : 0.95;
    const stepBase = options?.speed === 'lightning' ? 210 : 620;
    baseSeconds = stepBase * quantMult * mult;
  } else {
    baseSeconds = 120 * mult;
  }
  const seconds = Math.max(5, baseSeconds);
  const text = formatRoughDuration(seconds);
  if (!text) return undefined;
  const duration = spokenRoughDuration(seconds);
  return {
    cell: {
      text,
      basis: 'per edit · rough estimate',
      spoken: `${duration}, per edit, rough estimate`,
      duration,
    },
    job:
      options?.speed === 'lightning'
        ? '4 steps · per edit · rough estimate'
        : 'default steps · per edit · rough estimate',
    basisText: `A rough estimate for ${unitName}.`,
  };
}

/** The run of a video or interpolation model, or an edit with the speed named. */
export function runOf(
  runs: ModelRun[],
  modelId: string,
  speed?: 'full' | 'lightning',
): ModelRun | undefined {
  return runs.find(
    (run) => run.model_id === modelId && (speed === undefined || run.detail.speed === speed),
  );
}

/** The details' second line under a run's time. */
export function runJob(
  kind: 'video' | 'interpolation' | 'edit' | 'photo_bundle' | 'reflection',
  run: ModelRun,
): string {
  const { width, height, target_resolution: target, max_dimension: size, steps } = run.detail;
  if (kind === 'video') {
    return `per frame · ${width} × ${height}${target ? ` to ${target}p` : ''}`;
  }
  if (kind === 'interpolation') return `per frame made · ${width} × ${height}`;
  if (kind === 'photo_bundle') return '1 MP photo to 16 MP';
  if (kind === 'reflection') return '12 MP photo';
  return `per edit · ${size} px, ${steps} steps`;
}

/** The sentence under the fit line that says where a classic model's time comes from. */
export function timeBasisText(
  time: ModelTime | undefined,
  unit: string,
  anchorName: string,
): string {
  if (!time) {
    return 'No time yet. It appears after one job with this model, or after the Benchmark in Settings.';
  }
  if (time.basis === 'hardware') {
    return `A rough estimate for ${unit}.`;
  }
  if (time.perRun) {
    return `Measured in your own jobs on ${unit}. The time does not depend on the photo's size.`;
  }
  if (time.basis === 'estimate') {
    return `Estimate, from how fast ${anchorName} ran on ${unit}. One job with this model replaces it.`;
  }
  return time.basis === 'benchmark'
    ? `Measured by the Benchmark on ${unit}.`
    : `Measured in your own jobs on ${unit}.`;
}

/** The sentence for a video, bundle or edit model. */
export function runBasisText(run: ModelRun | undefined, unit: string, without?: ModelRun): string {
  if (!run) return 'No time yet. It appears after two jobs with this model.';
  if (without && run.detail.speed === 'lightning') {
    return `With it ${formatRoughDuration(run.seconds)}, without ${formatRoughDuration(without.seconds)}, for a ${run.detail.max_dimension} px edit on ${unit}.`;
  }
  return `Measured in your own jobs on ${unit} and saved for future sessions.`;
}

/**
 * SPEC §12: Quote the right kind of time with its unit visible, or fall back honestly when no
 * defensible estimate exists (never reusing a GPU estimate on CPU fallback or an unmeasured
 * DirectML multiplier).
 */
export function formatPlanEstimateLine(
  kind: 'photo' | 'frame' | 'video',
  seconds: number | undefined,
  options?: { runsInParts?: boolean },
): string {
  const suffix = options?.runsInParts ? ' · Runs in parts · slower' : '';
  if (seconds === undefined || !Number.isFinite(seconds) || seconds <= 0) {
    const fallback = kind === 'photo' ? 'Time depends on the photo' : 'Time depends on the video';
    return `${fallback}${suffix}`;
  }
  const formatted = formatRoughDuration(seconds, kind === 'frame');
  if (!formatted) {
    const fallback = kind === 'photo' ? 'Time depends on the photo' : 'Time depends on the video';
    return `${fallback}${suffix}`;
  }
  const clean = formatted.replace(/^≈ /, '');
  const base = formatted.startsWith('under ')
    ? kind === 'photo'
      ? `${clean} for this photo`
      : kind === 'frame'
        ? `${clean} per frame`
        : `${clean} for this video`
    : kind === 'photo'
      ? `About ${clean} for this photo`
      : kind === 'frame'
        ? `About ${clean} per frame`
        : `About ${clean} for this video`;
  return `${base}${suffix}`;
}
