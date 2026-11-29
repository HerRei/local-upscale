import { formatRoughDuration, spokenRoughDuration } from './format';
import type { BenchmarkResult } from './types';

/** One speed the engine's own record of finished jobs holds (`model_speeds`). */
export interface SpeedEntry {
  model_id: string;
  /** Seconds per megapixel of the step's output; `run` for a step on one fixed-size picture. */
  unit: 'megapixel' | 'run';
  seconds: number;
  backend: string;
  updated: number;
}

/** The typical time of the user's own finished video, interpolation and edit jobs. */
export interface ModelRun {
  model_id: string;
  unit: 'frame' | 'edit';
  seconds: number;
  /** The workload it was measured on: sizes of a video, the size, steps and speed of an edit. */
  detail: {
    width?: number;
    height?: number;
    target_resolution?: number;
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

/** Where a time comes from: the user's own jobs, the Benchmark, or another model's speed. */
export type TimeBasis = 'jobs' | 'benchmark' | 'estimate';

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
  // against Real-ESRGAN has no ratio to scale by.
  const relative = model.relative_time ?? 0;
  if (model.architecture === 'DDColor' || relative <= 0) return undefined;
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
  if (!anchor) return undefined;
  return {
    seconds: ((anchor.speed * relative) / anchor.relative) * reference.megapixels,
    basis: 'estimate',
    anchor: anchor.model_id,
  };
}

/** A rating as the row and the details show it. */
export interface TimeCell {
  /** `≈ 12 s`. */
  text: string;
  /** `measured here`, `estimate`, `per frame`, `per edit`. */
  basis: string;
  /** Read aloud in place of the two. */
  spoken: string;
  /** The duration alone, read aloud: `about 12 seconds`. */
  duration: string;
}

export function timeCell(time: ModelTime, reference: Reference): TimeCell | undefined {
  const text = formatRoughDuration(time.seconds);
  if (!text) return undefined;
  const basis = time.basis === 'estimate' ? 'estimate' : 'measured here';
  const job = time.perRun ? 'a photo' : reference.spoken;
  const duration = spokenRoughDuration(time.seconds);
  return { text, basis, spoken: `${duration} for ${job}, ${basis}`, duration };
}

/** The time of a video, interpolation or edit model from the user's own finished jobs. */
export function runCell(run: ModelRun): TimeCell | undefined {
  const perFrame = run.unit === 'frame';
  const text = formatRoughDuration(run.seconds, perFrame);
  if (!text) return undefined;
  const per = perFrame ? 'per frame' : 'per edit';
  const duration = spokenRoughDuration(run.seconds, perFrame);
  return { text, basis: per, spoken: `${duration} ${per}`, duration };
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
export function runJob(kind: 'video' | 'interpolation' | 'edit', run: ModelRun): string {
  const { width, height, target_resolution: target, max_dimension: size, steps } = run.detail;
  if (kind === 'video') {
    return `per frame · ${width} × ${height}${target ? ` to ${target}p` : ''}`;
  }
  if (kind === 'interpolation') return `per frame made · ${width} × ${height}`;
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

/** The sentence for a video or edit model, which have measured times only. */
export function runBasisText(run: ModelRun | undefined, unit: string, without?: ModelRun): string {
  if (!run) return 'No time yet. It appears after two jobs with this model.';
  if (without && run.detail.speed === 'lightning') {
    return `With it ${formatRoughDuration(run.seconds)}, without ${formatRoughDuration(without.seconds)}, for a ${run.detail.max_dimension} px edit on ${unit}.`;
  }
  return `Measured in your own jobs on ${unit}.`;
}
