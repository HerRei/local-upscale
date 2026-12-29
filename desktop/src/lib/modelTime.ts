import { formatRoughDuration, spokenRoughDuration } from './format';
import { formatNumber, translate, type Translator } from './i18n';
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

/**
 * The job a model's time is for: the list's own, or the selected photo when one is open. A
 * video job (`unit` `frame`) is timed for one frame of the video: `this frame, 768 × 576`.
 */
export function referenceFor(
  model: Pick<TimedModel, 'native_scale'>,
  jobPhoto?: JobPhoto,
  tr: Translator = translate,
  unit: 'photo' | 'frame' = 'photo',
): Reference {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const scale = Math.max(1, model.native_scale);
  if (jobPhoto && jobPhoto.width > 0 && jobPhoto.height > 0) {
    const size = { width: fmtInt(jobPhoto.width), height: fmtInt(jobPhoto.height) };
    return {
      megapixels: (jobPhoto.width * jobPhoto.height * scale * scale) / 1e6,
      job:
        unit === 'frame'
          ? tr('modelLibrary.time.job.thisFrame', size)
          : tr('modelLibrary.time.job.thisPhoto', size),
      spoken:
        unit === 'frame'
          ? tr('modelLibrary.context.thisFrame')
          : tr('modelLibrary.context.thisPhoto'),
    };
  }
  if (scale > 1) {
    return {
      megapixels: scale * scale,
      job: tr('modelLibrary.time.job.1mpTo', { outputMp: fmtInt(scale * scale) }),
      spoken: tr('modelLibrary.time.spoken.a1mpPhoto'),
    };
  }
  return {
    megapixels: 12,
    job: tr('modelLibrary.time.job.12mp'),
    spoken: tr('modelLibrary.time.spoken.a12mpPhoto'),
  };
}

/** What a list's head says the times are for; empty for a list that has no single job. */
export function timesHead(
  list: ListKind,
  hasJobPhoto: boolean,
  tr: Translator = translate,
): string {
  if (list === 'job') return hasJobPhoto ? tr('modelLibrary.time.head.job') : '';
  if (list === 'fix') return tr('modelLibrary.time.head.fix');
  return list === 'illustration'
    ? tr('modelLibrary.time.head.illustration')
    : tr('modelLibrary.time.head.photos');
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
  // `+coreml-auto` is a scoped Core ML run (Compact on the M1 Pro); Rust's speeds.rs counts both.
  return backend.endsWith('+coreml') || backend.endsWith('+coreml-auto');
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
  // Measured on Apple M1 Pro PyTorch MPS (halo 32 / 48) until AMD ROCm runs are combined.
  winky_v2_fast_x4: 0.055,
  winky_v2_detailed_x4: 0.3,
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
    // M5 uses M4's multiplier as a stand-in until measured.
    const genBoost = /\bm[45]\b/.test(name)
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
  const backendFactor = /^(directml|openvino)/.test(type) ? 1.5 : 1;
  const vramGb = (dev?.total_memory ?? 0) / 1024 ** 3;
  if (vramGb >= 20) return 0.24 * backendFactor;
  if (vramGb >= 14) return 0.38 * backendFactor;
  if (vramGb >= 10) return 0.52 * backendFactor;
  if (vramGb >= 7) return 0.76 * backendFactor;
  if (vramGb > 0) return 1.15 * backendFactor;
  return 0.75 * backendFactor;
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
  /** True for wide basis labels (`per edit · rough estimate`) that need compact typography. */
  longBasis?: boolean;
}

export function timeCell(
  time: ModelTime,
  reference: Reference,
  options?: { forVideo?: boolean },
  tr: Translator = translate,
): TimeCell | undefined {
  const perFrame = Boolean(options?.forVideo);
  const text = formatRoughDuration(time.seconds, perFrame, tr);
  if (!text) return undefined;
  const isEstimate = time.basis === 'estimate' || time.basis === 'hardware';
  if (perFrame) {
    const basis =
      time.basis === 'hardware'
        ? tr('modelLibrary.time.cell.perFrameRough')
        : isEstimate
          ? tr('modelLibrary.time.cell.perFrameEstimate')
          : tr('modelLibrary.time.cell.perFrameMeasured');
    const duration = spokenRoughDuration(time.seconds, true, tr);
    return {
      text,
      basis,
      spoken: tr('modelLibrary.time.spoken.durationBasis', { duration, basis }),
      duration,
    };
  }
  const basis =
    time.basis === 'hardware'
      ? tr('modelLibrary.time.cell.roughEstimate')
      : isEstimate
        ? tr('modelLibrary.time.cell.estimate')
        : tr('modelLibrary.time.cell.measured');
  const job = time.perRun ? tr('modelLibrary.time.spoken.aPhoto') : reference.spoken;
  const duration = spokenRoughDuration(time.seconds, false, tr);
  return {
    text,
    basis,
    spoken: tr('modelLibrary.time.spoken.durationForJob', { duration, job, basis }),
    duration,
  };
}

/** The time of a video, interpolation, edit or photo-bundle model from the user's own saved jobs. */
export function runCell(run: ModelRun, tr: Translator = translate): TimeCell | undefined {
  if (run.unit === 'photo') {
    const text = formatRoughDuration(run.seconds, false, tr);
    if (!text) return undefined;
    const duration = spokenRoughDuration(run.seconds, false, tr);
    const job =
      run.detail.step === 'dereflect'
        ? tr('modelLibrary.time.spoken.a12mpPhoto')
        : tr('modelLibrary.time.spoken.a1mpPhoto');
    const basis = tr('modelLibrary.time.cell.measured');
    return {
      text,
      basis,
      spoken: tr('modelLibrary.time.spoken.durationForJob', { duration, job, basis }),
      duration,
    };
  }
  const perFrame = run.unit === 'frame';
  const text = formatRoughDuration(run.seconds, perFrame, tr);
  if (!text) return undefined;
  const duration = spokenRoughDuration(run.seconds, perFrame, tr);
  return {
    text,
    basis: perFrame
      ? tr('modelLibrary.time.cell.perFrameMeasured')
      : tr('modelLibrary.time.cell.perEditMeasured'),
    spoken: perFrame
      ? tr('modelLibrary.time.spoken.perFrameMeasured', { duration })
      : tr('modelLibrary.time.spoken.perEditMeasured', { duration }),
    duration,
  };
}

export interface BundleEstimate {
  cell: TimeCell;
  job: string;
  basisText: string;
}

export type BundleKind = 'video' | 'interpolation' | 'edit' | 'photo_bundle' | 'reflection';

/**
 * Seconds per frame of a video model on an M1 Pro before `hardwareDurationMultiplier`. FlashVSR+ is scaled from
 * v1.1: on CUDA by one 1920×1024 clip on an RTX 4060 Ti (v1.1 79 s, Turbo 42 s, Base 63 s); Turbo on ROCm by
 * the RX 9060 XT runs (29 frames 480×270 → 1080p: 0.71× v1.1 with the FP16 decoder, 0.75× with BF16; 45
 * frames: 0.68-0.80×). Base measured 0.73-0.84× v1.1 there (45 frames), so its CUDA 0.8× holds on ROCm.
 */
/**
 * Live ×2 (Labs) per 720p frame on an M1 Pro, hardware encoding included
 * (`scripts/live_video_bench.py`). It runs on the Neural Engine, so the GPU multiplier and the
 * 0.2 s floor of the diffusion models do not apply.
 */
export const LIVE_SECONDS_PER_FRAME = 0.05;

export function videoColdSecondsPerFrame(modelId: string, deviceType = ''): number {
  const id = modelId.toLowerCase();
  if (id === 'localsr_live_x2_v1') return LIVE_SECONDS_PER_FRAME;
  const rocm = deviceType.toLowerCase().startsWith('rocm');
  if (id.includes('flashvsr_plus_turbo')) return rocm ? 18 : 13;
  if (id.includes('flashvsr_plus_base')) return 20;
  if (id.includes('flashvsr')) return 25;
  if (id.includes('7b')) return id.includes('q4') ? 68 : 82;
  if (id.includes('3b')) return id.includes('q4') ? 36 : 44;
  return 38;
}

/**
 * Cold-start seconds for one reference job of a bundle model: a 1080p frame (video,
 * interpolation), a 720p frame (Live ×2), a 1 MP photo enlarged to 16 MP (photo bundles),
 * a 12 MP photo (reflection) or one edit. Undefined where no estimate exists.
 * `hardwareTiersDrift.test.ts` holds these against the measured runs in `hardwareMeasurements.json`.
 */
export function hardwareBundleSeconds(
  kind: BundleKind,
  modelId: string,
  deviceId: string,
  hardware?: HardwareContext,
  options?: { speed?: 'full' | 'lightning'; cpuOnly?: boolean },
): number | undefined {
  const mult = options?.cpuOnly ? 1.0 : hardwareDurationMultiplier(deviceId, hardware);
  const id = modelId.toLowerCase();
  if (kind === 'video') {
    if (id === 'kandinsky_vsr_2_q8') return undefined;
    if (id === 'localsr_live_x2_v1') return LIVE_SECONDS_PER_FRAME;
    const baseM1PerFrame = videoColdSecondsPerFrame(id, hardware?.device?.type ?? deviceId);
    return Math.max(0.2, baseM1PerFrame * mult);
  }
  if (kind === 'interpolation') return Math.max(0.05, 0.38 * mult);
  if (kind === 'photo_bundle' && id === 'seedvr2_recover_3b_q4') {
    // Recover (Labs): 25 s model load per photo + 16 MP of result. Seconds per output MP:
    // Tesla T4 9.6-10.4 (CUDA, scaled by the card class against the T4's 0.38), Radeon VII
    // 20-22 (ROCm, any card: the RX 9060 XT is not measured), M1 Pro 50 (16 GB, lane 441: 1 MP
    // in ~64 s, 12 MP in 601 s, 4 MP in 1.1 MP passes 420 s). Mirrors estimate.rs.
    const type = (hardware?.device?.type ?? deviceId).toLowerCase();
    const perMp = type === 'rocm' ? 22 : type.startsWith('cuda') ? (10.5 * mult) / 0.38 : 50 * mult;
    return 25 + 16 * perMp;
  }
  if (kind === 'photo_bundle') {
    if (id.startsWith('steppe_2_1_recursive_')) {
      const baseM1 = id.endsWith('_500m') ? 30 : id.endsWith('_100m') ? 18 : 14;
      return Math.max(5, baseM1 * mult);
    }
    // VOSR 2.0 was measured at ~34.7 s for 4096^2 (25 tiles) on RX 9060 XT (ratio 0.38):
    // 3.65 s/tile * 25 tiles = 91.25 s at M1 Pro baseline (1.0).
    // ImageSR at 4× uses about 30 tiles; the M1 Pro's newer MLX path took
    // 20–21 s/tile. Streamed small cards need extra time for host transfers and banded
    // decode.
    const discrete = deviceId.startsWith('cuda') && !hardware?.device?.is_integrated;
    const streaming =
      !id.includes('vosr') &&
      discrete &&
      (hardware?.device?.total_memory ?? Infinity) < 8 * 1024 ** 3
        ? 1.6
        : 1;
    // On a graphics card ImageSR gains more on the M1 Pro than the classic models do: the RX
    // 9060 XT took 2.6 s a 1024 px tile (lane 400) where the M1 Pro takes 20–21 s, and a
    // 0.75 MP photo at 4× took 34.7 s in all (examples.json). Halved, it stays on the slow
    // side of both until other cards are measured.
    const diffusionCard = discrete && !id.includes('vosr') ? 0.5 : 1;
    const baseM1 = id.includes('vosr') ? 25 * 3.65 : id.includes('bf16') ? 900 : 650;
    return Math.max(5, baseM1 * mult * streaming * diffusionCard);
  }
  if (kind === 'reflection') {
    const baseM1 = id.includes('q4') ? 400 : id.includes('q3') ? 320 : 300;
    return Math.max(5, baseM1 * mult);
  }
  // kind === 'edit'
  let baseSeconds = 90;
  if (options?.cpuOnly && id.includes('flux2_klein')) {
    // FLUX.2 klein 4B on the CPU route at 512 px: the 8-thread time measured with real weights
    // (175 s for Q4_0 on a loaded Core Ultra 7 270K Plus), for eight-core desktops. Mirrors
    // estimate.rs::klein_cpu_seconds.
    baseSeconds = id.includes('q8') ? 210 : 180;
  } else if (options?.cpuOnly || id.includes('mage_flow')) {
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
  return Math.max(5, baseSeconds);
}

/**
 * Cold-start hardware speed estimate for Video, Interpolation, Edit, Kandinsky, and WindowSeat
 * before the user has run that model. Once run once, `saved_model_runs` replaces this forever.
 */
export function hardwareBundleEstimate(
  kind: BundleKind,
  modelId: string,
  deviceId: string,
  unitName: string,
  hardware?: HardwareContext,
  options?: { speed?: 'full' | 'lightning'; cpuOnly?: boolean },
  tr: Translator = translate,
): BundleEstimate | undefined {
  const seconds = hardwareBundleSeconds(kind, modelId, deviceId, hardware, options);
  if (seconds === undefined) return undefined;
  const basisText = tr('modelLibrary.time.basis.hardware', { unit: unitName });
  if (kind === 'video' || kind === 'interpolation') {
    const text = formatRoughDuration(seconds, true, tr);
    if (!text) return undefined;
    const duration = spokenRoughDuration(seconds, true, tr);
    const live = kind === 'video' && modelId.toLowerCase() === 'localsr_live_x2_v1';
    return {
      cell: {
        text,
        basis: tr('modelLibrary.time.cell.perFrameRough'),
        spoken: tr('modelLibrary.time.spoken.perFrameRough', { duration }),
        duration,
      },
      job: live
        ? tr('modelLibrary.time.job.liveCold')
        : kind === 'video'
          ? tr('modelLibrary.time.job.videoCold')
          : tr('modelLibrary.time.job.interpCold'),
      basisText: live ? tr('modelLibrary.time.basis.liveMeasured') : basisText,
    };
  }
  const text = formatRoughDuration(seconds, false, tr);
  if (!text) return undefined;
  const duration = spokenRoughDuration(seconds, false, tr);
  if (kind === 'photo_bundle' || kind === 'reflection') {
    const basis = tr('modelLibrary.time.cell.roughEstimate');
    return {
      cell: {
        text,
        basis,
        spoken: tr('modelLibrary.time.spoken.durationForJob', {
          duration,
          job:
            kind === 'photo_bundle'
              ? tr('modelLibrary.time.spoken.a1mpPhoto')
              : tr('modelLibrary.time.spoken.a12mpPhoto'),
          basis,
        }),
        duration,
      },
      job:
        kind === 'photo_bundle'
          ? tr('modelLibrary.time.job.1mpTo', {
              outputMp: formatNumber(16, { useGrouping: false }),
            })
          : tr('modelLibrary.time.job.12mp'),
      basisText,
    };
  }
  return {
    cell: {
      text,
      basis: tr('modelLibrary.time.cell.perEditRough'),
      spoken: tr('modelLibrary.time.spoken.perEditRough', { duration }),
      duration,
      longBasis: true,
    },
    job:
      options?.speed === 'lightning'
        ? tr('modelLibrary.time.job.editLightning')
        : tr('modelLibrary.time.job.editDefault'),
    basisText,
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
  tr: Translator = translate,
): string {
  const fmtInt = (n: number | undefined) =>
    n === undefined ? '' : formatNumber(n, { useGrouping: false });
  const { width, height, target_resolution: target, max_dimension: size, steps } = run.detail;
  if (kind === 'video') {
    return target
      ? tr('modelLibrary.time.job.videoRunTarget', {
          width: fmtInt(width),
          height: fmtInt(height),
          target: fmtInt(target),
        })
      : tr('modelLibrary.time.job.videoRun', {
          width: fmtInt(width),
          height: fmtInt(height),
        });
  }
  if (kind === 'interpolation') {
    return tr('modelLibrary.time.job.interpRun', {
      width: fmtInt(width),
      height: fmtInt(height),
    });
  }
  if (kind === 'photo_bundle') {
    return tr('modelLibrary.time.job.1mpTo', {
      outputMp: formatNumber(16, { useGrouping: false }),
    });
  }
  if (kind === 'reflection') return tr('modelLibrary.time.job.12mp');
  return tr('modelLibrary.time.job.editRun', {
    size: fmtInt(size),
    steps: tr('modelExample.partnerSteps', {
      count: steps ?? 0,
      formatted: fmtInt(steps),
    }),
  });
}

/** The sentence under the fit line that says where a classic model's time comes from. */
export function timeBasisText(
  time: ModelTime | undefined,
  unit: string,
  anchorName: string,
  tr: Translator = translate,
): string {
  if (!time) {
    return tr('modelLibrary.time.basis.none');
  }
  if (time.basis === 'hardware') {
    return tr('modelLibrary.time.basis.hardware', { unit });
  }
  if (time.perRun) {
    return tr('modelLibrary.time.basis.perRun', { unit });
  }
  if (time.basis === 'estimate') {
    return tr('modelLibrary.time.basis.estimate', { anchor: anchorName, unit });
  }
  return time.basis === 'benchmark'
    ? tr('modelLibrary.time.basis.benchmark', { unit })
    : tr('modelLibrary.time.basis.jobs', { unit });
}

/** The sentence for a video, bundle or edit model. */
export function runBasisText(
  run: ModelRun | undefined,
  unit: string,
  without?: ModelRun,
  tr: Translator = translate,
): string {
  if (!run) return tr('modelLibrary.time.basis.noneRun');
  if (without && run.detail.speed === 'lightning') {
    return tr('modelLibrary.time.basis.lightningCompare', {
      withTime: formatRoughDuration(run.seconds, false, tr),
      withoutTime: formatRoughDuration(without.seconds, false, tr),
      size:
        run.detail.max_dimension !== undefined
          ? formatNumber(run.detail.max_dimension, { useGrouping: false })
          : '',
      unit,
    });
  }
  return tr('modelLibrary.time.basis.jobsSaved', { unit });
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
  tr: Translator = translate,
): string {
  const suffix = options?.runsInParts ? tr('modelLibrary.time.plan.runsInPartsSuffix') : '';
  if (seconds === undefined || !Number.isFinite(seconds) || seconds <= 0) {
    const fallback =
      kind === 'photo'
        ? tr('modelLibrary.time.plan.dependsPhoto')
        : tr('modelLibrary.time.plan.dependsVideo');
    return `${fallback}${suffix}`;
  }
  const formatted = formatRoughDuration(seconds, kind === 'frame', tr);
  if (!formatted) {
    const fallback =
      kind === 'photo'
        ? tr('modelLibrary.time.plan.dependsPhoto')
        : tr('modelLibrary.time.plan.dependsVideo');
    return `${fallback}${suffix}`;
  }
  const underOne = kind !== 'frame' && seconds < 1;
  const clean = formatted.replace(/^≈ /, '');
  const base = underOne
    ? kind === 'photo'
      ? tr('modelLibrary.time.plan.underPhoto', { time: clean })
      : tr('modelLibrary.time.plan.underVideo', { time: clean })
    : kind === 'photo'
      ? tr('modelLibrary.time.plan.aboutPhoto', { time: clean })
      : kind === 'frame'
        ? tr('modelLibrary.time.plan.aboutFrame', { time: clean })
        : tr('modelLibrary.time.plan.aboutVideo', { time: clean });
  return `${base}${suffix}`;
}
