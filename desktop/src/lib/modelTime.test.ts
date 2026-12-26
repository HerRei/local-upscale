import { describe, expect, it } from 'vitest';
import {
  modelTime,
  referenceFor,
  runBasisText,
  runCell,
  runJob,
  timeBasisText,
  timeCell,
  timesHead,
  type ModelRun,
  type SpeedEntry,
  type TimedModel,
} from './modelTime';
import type { BenchmarkResult } from './types';

const catalog: TimedModel[] = [
  { model_id: 'real', native_scale: 4, relative_time: 1 },
  { model_id: 'light', native_scale: 4, relative_time: 0.5 },
  { model_id: 'heavy', native_scale: 4, relative_time: 4 },
  { model_id: 'unweighed', native_scale: 4, relative_time: 0 },
  { model_id: 'twice', native_scale: 2, relative_time: 0.8 },
  { model_id: 'colour', native_scale: 1, architecture: 'DDColor', relative_time: 0 },
];
const model = (id: string): TimedModel => catalog.find((entry) => entry.model_id === id)!;
const speed = (model_id: string, seconds: number, backend = 'mps', updated = 1): SpeedEntry => ({
  model_id,
  unit: 'megapixel',
  seconds,
  backend,
  updated,
});
const base = {
  catalog,
  benchmark: null,
  deviceId: 'mps',
  neuralEngine: false,
};
const sixteen = referenceFor({ native_scale: 4 });

function benchmark(modelId: string, device: string, perInputMp: number): BenchmarkResult {
  return {
    model_id: 'other',
    scale: 4,
    device_results: [{ device, model_id: modelId, seconds_per_input_mp: perInputMp }],
  } as unknown as BenchmarkResult;
}

describe('modelTime', () => {
  it('takes the own table entry as measured, seconds = speed × megapixels of the reference', () => {
    const time = modelTime({
      ...base,
      model: model('light'),
      speeds: [speed('light', 1.5)],
      reference: sixteen,
    });
    expect(time).toEqual({ seconds: 24, basis: 'jobs' });
  });

  it('counts a Benchmark result for the same model and device as measured, per output megapixel', () => {
    const input = {
      ...base,
      model: model('light'),
      speeds: [],
      reference: sixteen,
    };
    // 24 s per input megapixel at 4× is 1.5 s per output megapixel: 24 s for 16 MP.
    expect(modelTime({ ...input, benchmark: benchmark('light', 'mps', 24) })).toEqual({
      seconds: 24,
      basis: 'benchmark',
    });
    // Another device's result says nothing about this one.
    expect(modelTime({ ...input, benchmark: benchmark('light', 'cuda:0', 24) })).toBeUndefined();
  });

  it('estimates from the anchor with the nearest relative_time, own jobs before the Benchmark', () => {
    const input = { ...base, model: model('heavy'), reference: sixteen };
    // Nearest of the two anchors in jobs is `real` (1) to `heavy` (4), not `light` (0.5).
    const time = modelTime({ ...input, speeds: [speed('light', 1), speed('real', 2)] });
    expect(time?.basis).toBe('estimate');
    expect(time?.anchor).toBe('real');
    expect(time?.seconds).toBeCloseTo(((2 * 4) / 1) * 16);
    // The Benchmark's anchor is used only when no job of the table can anchor.
    const own = modelTime({
      ...input,
      speeds: [speed('light', 1)],
      benchmark: benchmark('real', 'mps', 8),
    });
    expect(own?.anchor).toBe('light');
    const fallback = modelTime({ ...input, speeds: [], benchmark: benchmark('real', 'mps', 8) });
    expect(fallback?.anchor).toBe('real');
    expect(fallback?.seconds).toBeCloseTo((8 / 16) * 4 * 16);
  });

  it('gives no time from an anchor on another backend or a model without a relative_time', () => {
    const input = { ...base, reference: sixteen };
    // A Neural Engine measurement says nothing about the Apple GPU, and the reverse.
    expect(
      modelTime({
        ...input,
        model: model('heavy'),
        speeds: [speed('real', 2, 'mps+coreml')],
      }),
    ).toBeUndefined();
    expect(
      modelTime({
        ...input,
        model: model('heavy'),
        neuralEngine: true,
        speeds: [speed('real', 2, 'mps')],
      }),
    ).toBeUndefined();
    expect(
      modelTime({
        ...input,
        model: model('heavy'),
        neuralEngine: true,
        speeds: [speed('real', 2, 'mps+coreml')],
      })?.basis,
    ).toBe('estimate');
    // Not yet weighed against Real-ESRGAN, or an anchor that is not.
    expect(
      modelTime({ ...input, model: model('unweighed'), speeds: [speed('real', 2)] }),
    ).toBeUndefined();
    expect(
      modelTime({ ...input, model: model('heavy'), speeds: [speed('unweighed', 2)] }),
    ).toBeUndefined();
  });

  it('counts a scoped Core ML run (+coreml-auto) as a Neural Engine anchor, as the Rust side does', () => {
    const input = { ...base, reference: sixteen, model: model('heavy') };
    const auto = [speed('real', 2, 'mps+coreml-auto')];
    expect(modelTime({ ...input, neuralEngine: true, speeds: auto })?.basis).toBe('estimate');
    expect(modelTime({ ...input, speeds: auto })).toBeUndefined();
  });

  it('gives DDColor its seconds per run for every photo size, and never an estimate', () => {
    const run: SpeedEntry = {
      model_id: 'colour',
      unit: 'run',
      seconds: 7,
      backend: 'cpu',
      updated: 1,
    };
    const small = modelTime({
      ...base,
      model: model('colour'),
      speeds: [run],
      reference: referenceFor({ native_scale: 1 }),
    });
    const large = modelTime({
      ...base,
      model: model('colour'),
      speeds: [run],
      reference: referenceFor({ native_scale: 1 }, { width: 8000, height: 6000 }),
    });
    expect(small).toEqual({ seconds: 7, basis: 'jobs', perRun: true });
    expect(large).toEqual(small);
    expect(
      modelTime({
        ...base,
        model: model('colour'),
        speeds: [speed('real', 2)],
        reference: sixteen,
      }),
    ).toBeUndefined();
  });

  it('counts 4 megapixels for a 2× model and 12 for a fix', () => {
    expect(referenceFor(model('twice'))).toEqual({
      megapixels: 4,
      job: '1 MP photo to 4 MP',
      spoken: 'a 1 MP photo',
    });
    expect(referenceFor({ native_scale: 1 })).toEqual({
      megapixels: 12,
      job: '12 MP photo',
      spoken: 'a 12 MP photo',
    });
    expect(referenceFor(model('light')).job).toBe('1 MP photo to 16 MP');
  });

  it('counts the selected photo when a job opened the library', () => {
    const reference = referenceFor(model('light'), { width: 4000, height: 3000 });
    expect(reference.megapixels).toBe(192);
    expect(reference.job).toBe('this photo, 4000 × 3000');
    const time = modelTime({
      ...base,
      model: model('light'),
      speeds: [speed('light', 1)],
      reference,
    });
    expect(time?.seconds).toBe(192);
    // A fix runs at the photo's own size.
    expect(referenceFor({ native_scale: 1 }, { width: 4000, height: 3000 }).megapixels).toBe(12);
  });

  it('a video job is timed for this frame (GUI round 2, #17)', () => {
    const reference = referenceFor(model('light'), { width: 768, height: 576 }, undefined, 'frame');
    expect(reference.job).toBe('this frame, 768 × 576');
    expect(reference.spoken).toBe('this frame');
    expect(reference.megapixels).toBeCloseTo((768 * 576 * 16) / 1e6);
    // A photo keeps its words.
    expect(referenceFor(model('light'), { width: 768, height: 576 }).job).toBe(
      'this photo, 768 × 576',
    );
  });
});

describe('the words of a time', () => {
  it('says what the list head and the cell read', () => {
    expect(timesHead('photos', false)).toBe('Times for a 1 MP photo');
    expect(timesHead('illustration', false)).toBe('Times for a 1 MP picture');
    expect(timesHead('fix', false)).toBe('Times for a 12 MP photo');
    expect(timesHead('job', true)).toBe('times for this photo');
    const measured = timeCell({ seconds: 12.4, basis: 'jobs' }, sixteen);
    expect(measured).toEqual({
      text: '≈ 10 s',
      basis: 'measured',
      spoken: 'about 10 seconds for a 1 MP photo, measured',
      duration: 'about 10 seconds',
    });
    expect(timeCell({ seconds: 80, basis: 'estimate', anchor: 'real' }, sixteen)).toEqual({
      text: '≈ 1 min',
      basis: 'estimate',
      spoken: 'about 1 minute for a 1 MP photo, estimate',
      duration: 'about 1 minute',
    });
  });

  it('words a run per frame or per edit', () => {
    const frame: ModelRun = {
      model_id: 'seed',
      unit: 'frame',
      seconds: 1.4,
      detail: { width: 480, height: 270, target_resolution: 1080 },
    };
    expect(runCell(frame)).toEqual({
      text: '≈ 1.4 s',
      basis: 'per frame · measured',
      spoken: 'about 1.4 seconds per frame, measured',
      duration: 'about 1.4 seconds',
    });
    expect(runJob('video', frame)).toBe('per frame · 480 × 270 to 1080p');
    expect(runJob('interpolation', { ...frame, detail: { width: 960, height: 540 } })).toBe(
      'per frame made · 960 × 540',
    );
    const edit: ModelRun = {
      model_id: 'qwen',
      unit: 'edit',
      seconds: 240,
      detail: { max_dimension: 768, steps: 40, speed: 'full' },
    };
    expect(runCell(edit)?.spoken).toBe('about 4 minutes per edit, measured');
    expect(runJob('edit', edit)).toBe('per edit · 768 px, 40 steps');
  });

  it('says where a time comes from', () => {
    expect(timeBasisText({ seconds: 1, basis: 'jobs' }, 'Apple M1 Pro', '')).toBe(
      'Measured in your own jobs on Apple M1 Pro.',
    );
    expect(timeBasisText({ seconds: 1, basis: 'benchmark' }, 'Apple M1 Pro', '')).toBe(
      'Measured by the Benchmark on Apple M1 Pro.',
    );
    expect(
      timeBasisText({ seconds: 1, basis: 'estimate', anchor: 'real' }, 'Apple M1 Pro', 'Real'),
    ).toBe(
      'Estimate, from how fast Real ran on Apple M1 Pro. One job with this model replaces it.',
    );
    expect(timeBasisText({ seconds: 7, basis: 'jobs', perRun: true }, 'CPU', '')).toBe(
      "Measured in your own jobs on CPU. The time does not depend on the photo's size.",
    );
    expect(timeBasisText(undefined, 'CPU', '')).toBe(
      'No time yet. It appears after one job with this model, or after the Benchmark in Settings.',
    );
    expect(runBasisText(undefined, 'CPU')).toBe(
      'No time yet. It appears after two jobs with this model.',
    );
    const lightning: ModelRun = {
      model_id: 'qwen',
      unit: 'edit',
      seconds: 25,
      detail: { max_dimension: 768, steps: 4, speed: 'lightning' },
    };
    const full: ModelRun = {
      ...lightning,
      seconds: 240,
      detail: { ...lightning.detail, speed: 'full' },
    };
    expect(runBasisText(lightning, 'Apple M1 Pro', full)).toBe(
      'With it ≈ 25 s, without ≈ 4 min, for a 768 px edit on Apple M1 Pro.',
    );
  });

  it('labels cold-start hardware estimates as rough', async () => {
    const { hardwareBundleEstimate } = await import('./modelTime');
    const m1Pro = {
      device: {
        id: 'mps',
        type: 'mps',
        name: 'Apple M1 Pro',
        total_memory: 16 * 1024 ** 3,
        free_memory: 12 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [256],
      },
    };
    const coremlEst = modelTime({
      ...base,
      model: model('light'),
      speeds: [],
      neuralEngine: true,
      reference: sixteen,
      hardware: m1Pro,
    });
    expect(coremlEst?.basis).toBe('hardware');
    expect(coremlEst?.seconds).toBeGreaterThan(0);

    const ddcolorEst = modelTime({
      ...base,
      model: model('colour'),
      speeds: [],
      reference: referenceFor({ native_scale: 1 }),
      hardware: m1Pro,
    });
    expect(ddcolorEst?.basis).toBe('hardware');
    expect(ddcolorEst?.perRun).toBe(true);

    const videoEst = hardwareBundleEstimate('video', 'seedvr2_3b_q4', 'mps', 'Apple M1 Pro', m1Pro);
    expect(videoEst?.cell.basis).toBe('per frame · estimate');
    const flashSeconds = ['flashvsr_plus_turbo', 'flashvsr_plus_base', 'flashvsr_v11'].map(
      (id) => hardwareBundleEstimate('video', id, 'mps', 'Apple M1 Pro', m1Pro)?.cell.duration,
    );
    expect(new Set(flashSeconds).size).toBe(3);
    expect(
      hardwareBundleEstimate('video', 'kandinsky_vsr_2_q8', 'mps', 'Apple M1 Pro', m1Pro),
    ).toBeUndefined();
    // Live ×2 runs on the Neural Engine at its measured rate, under the diffusion models' floor.
    const { LIVE_SECONDS_PER_FRAME, videoColdSecondsPerFrame } = await import('./modelTime');
    expect(LIVE_SECONDS_PER_FRAME).toBeLessThan(0.2);
    expect(videoColdSecondsPerFrame('localsr_live_x2_v1', 'mps')).toBe(LIVE_SECONDS_PER_FRAME);
    const liveEst = hardwareBundleEstimate(
      'video',
      'localsr_live_x2_v1',
      'mps',
      'Apple M1 Pro',
      m1Pro,
    );
    expect(liveEst?.cell.text).toMatch(/^≈ 0\.[1-9] s$/);
    expect(liveEst?.job).toBe('720p source · per frame · estimate');
    expect(liveEst?.basisText).toBe(
      'Measured on the Neural Engine of an M1 Pro, hardware encoding included.',
    );

    const videoClassicCell = timeCell(coremlEst!, sixteen, { forVideo: true });
    expect(videoClassicCell?.basis).toBe('per frame · estimate');
  });

  it('estimates FLUX.2 klein 4B on the CPU route in minutes, not GPU seconds', async () => {
    const { hardwareBundleEstimate } = await import('./modelTime');
    const cpu = (id: string) =>
      hardwareBundleEstimate('edit', id, 'cpu', 'CPU', undefined, { cpuOnly: true })?.cell.text;
    expect(cpu('flux2_klein_4b_q4_0')).toBe('≈ 3 min');
    expect(cpu('flux2_klein_4b_q8_0')).toBe('≈ 4 min');
    expect(cpu('mage_flow_edit_turbo_q6_k')).toBe('≈ 2 min');
    // On a GPU it keeps its GPU estimate (65 s on an M1 Pro, scaled by an unknown GPU's class).
    expect(
      hardwareBundleEstimate('edit', 'flux2_klein_4b_q4_0', 'mps', 'Apple M1 Pro')?.cell.text,
    ).toBe('≈ 2 min');
  });

  it('matches Apple M1 Pro from device.chip when device.name is generic Apple GPU (Metal)', async () => {
    const { hardwareBundleEstimate, hardwareDurationMultiplier } = await import('./modelTime');
    const m1ProReported = {
      device: {
        id: 'mps',
        type: 'mps',
        name: 'Apple GPU (Metal)',
        chip: 'Apple M1 Pro',
        total_memory: Math.round(11.84 * 1024 ** 3),
        free_memory: 8 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [256, 512],
      } as Parameters<typeof hardwareDurationMultiplier>[1] extends { device?: infer D }
        ? NonNullable<D> & { chip?: string }
        : never,
    };
    expect(hardwareDurationMultiplier('mps', m1ProReported)).toBe(1.0);

    const rx9060 = {
      device: {
        id: 'cuda:0',
        type: 'rocm',
        name: 'AMD Radeon RX 9060 XT (ROCm)',
        total_memory: 16 * 1024 ** 3,
        free_memory: 14 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [512],
      },
    };
    const vosrEst = hardwareBundleEstimate(
      'photo_bundle',
      'vosr_2',
      'cuda:0',
      'AMD Radeon RX 9060 XT',
      rx9060,
    );
    expect(vosrEst?.cell.text).toBe('≈ 35 s');
  });
  it('uses measured photo and reflection times on an M1 Pro', async () => {
    const { hardwareBundleEstimate } = await import('./modelTime');
    const device = {
      id: 'mps',
      type: 'mps',
      name: 'Apple M1 Pro',
      total_memory: 12 * 1024 ** 3,
      free_memory: 10 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [256],
    };
    const estimate = (kind: 'photo_bundle' | 'reflection', id: string) =>
      hardwareBundleEstimate(kind, id, 'mps', device.name, { device })?.cell.text;
    expect(estimate('photo_bundle', 'kandinsky_imagesr_2_q8')).toBe('≈ 11 min');
    expect(estimate('reflection', 'windowseat_q2')).toBe('≈ 5 min');
  });

  it('gives Apple M5 the same cold-start multiplier as M4 until measured', async () => {
    const { hardwareDurationMultiplier } = await import('./modelTime');
    const mac = (chip: string) => ({
      device: {
        id: 'mps',
        type: 'mps',
        name: 'Apple GPU (Metal)',
        chip,
        total_memory: 24 * 1024 ** 3,
        free_memory: 18 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [256, 512],
      },
    });
    expect(hardwareDurationMultiplier('mps', mac('Apple M5'))).toBeCloseTo(
      hardwareDurationMultiplier('mps', mac('Apple M4')),
    );
    expect(hardwareDurationMultiplier('mps', mac('Apple M5 Pro'))).toBeCloseTo(0.72);
    expect(hardwareDurationMultiplier('mps', mac('Apple M5 Max'))).toBeCloseTo(0.56 * 0.72);
  });
  it('times FlashVSR+ Turbo on ROCm by the RX 9060 XT runs, CUDA by the RTX 4060 Ti clip', async () => {
    const { hardwareBundleEstimate, videoColdSecondsPerFrame } = await import('./modelTime');
    // Lane 410 (RX 9060 XT, 29 frames 480×270 → 1920×1080): Turbo 1.150 vs v1.1 1.534 s/frame with the BF16
    // decoder (0.75×), 0.927 vs 1.313 with FP16 (0.71×). The CUDA ratio (42 / 79 s = 0.53×) is too fast there.
    const ratio = (type: string) =>
      videoColdSecondsPerFrame('flashvsr_plus_turbo', type)! /
      videoColdSecondsPerFrame('flashvsr_v11', type)!;
    expect(ratio('rocm')).toBeGreaterThanOrEqual(0.7);
    expect(ratio('rocm')).toBeLessThanOrEqual(0.75);
    // Lane 425 (RX 9060 XT, 45 frames, 6 and 15 tiles): Base 0.73-0.84× v1.1.
    const base =
      videoColdSecondsPerFrame('flashvsr_plus_base', 'rocm')! /
      videoColdSecondsPerFrame('flashvsr_v11', 'rocm')!;
    expect(base).toBeGreaterThanOrEqual(0.73);
    expect(base).toBeLessThanOrEqual(0.84);
    // Unmeasured elsewhere: keep the contributor's CUDA numbers.
    expect(videoColdSecondsPerFrame('flashvsr_plus_turbo', 'cuda')).toBe(13);
    expect(videoColdSecondsPerFrame('flashvsr_plus_base', 'cuda')).toBe(20);
    expect(videoColdSecondsPerFrame('flashvsr_v11', 'cuda')).toBe(25);
    expect(videoColdSecondsPerFrame('flashvsr_v11', 'rocm')).toBe(25);
    const card = (type: string) => ({
      device: {
        id: `${type}:0`,
        type,
        name: 'AMD Radeon RX 9060 XT',
        total_memory: 16 * 1024 ** 3,
        free_memory: 15 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: false,
        recommended_tile_sizes: [256],
      },
    });
    const cell = (type: string) =>
      hardwareBundleEstimate('video', 'flashvsr_plus_turbo', 'cuda:0', 'GPU', card(type))?.cell
        .text;
    expect(cell('rocm')).not.toBe(cell('cuda'));
  });

  it('applies the 0.5 Kandinsky card discount to discrete CUDA and ROCm GPUs, not integrated APUs', async () => {
    const { hardwareBundleSeconds, hardwareDurationMultiplier } = await import('./modelTime');
    const rocmApu = {
      device: {
        id: 'cuda:0',
        type: 'rocm',
        name: 'AMD Radeon 780M (ROCm)',
        total_memory: 16 * 1024 ** 3,
        free_memory: 5.6 * 1024 ** 3,
        supports_fp16: true,
        is_integrated: true,
        recommended_tile_sizes: [256, 512],
      },
    };
    expect(hardwareDurationMultiplier('cuda:0', rocmApu)).toBe(2.2);
    expect(
      hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_q8', 'cuda:0', rocmApu),
    ).toBeCloseTo(1430);
    expect(
      hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_bf16', 'cuda:0', rocmApu),
    ).toBeCloseTo(1980);
    expect(hardwareBundleSeconds('photo_bundle', 'vosr_2', 'cuda:0', rocmApu)).toBeCloseTo(
      25 * 3.65 * 2.2,
    );

    const smallApu = {
      device: {
        ...rocmApu.device,
        total_memory: 6 * 1024 ** 3,
      },
    };
    expect(
      hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_q8', 'cuda:0', smallApu),
    ).toBeCloseTo(1430);

    // Discrete ROCm and CUDA cards (and omitted hardware context) keep the 0.5x discount.
    const discreteRocm = {
      device: {
        ...rocmApu.device,
        name: 'AMD Radeon RX 9060 XT (ROCm)',
        free_memory: 14.4 * 1024 ** 3,
        is_integrated: false,
      },
    };
    const discreteCuda12 = {
      device: {
        ...discreteRocm.device,
        type: 'cuda',
        name: 'NVIDIA GeForce RTX 4070 (CUDA)',
        total_memory: 12 * 1024 ** 3,
        free_memory: 10.8 * 1024 ** 3,
      },
    };
    const discreteCuda6 = {
      device: {
        ...discreteCuda12.device,
        total_memory: 6 * 1024 ** 3,
        free_memory: 5.4 * 1024 ** 3,
      },
    };
    expect(
      hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_q8', 'cuda:0', discreteRocm),
    ).toBeCloseTo(650 * 0.38 * 0.5);
    expect(
      hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_q8', 'cuda:0', discreteCuda12),
    ).toBeCloseTo(650 * 0.52 * 0.5);
    expect(
      hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_q8', 'cuda:0', discreteCuda6),
    ).toBeCloseTo(650 * 1.15 * 1.6 * 0.5);
    expect(hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_q8', 'cuda:0')).toBeCloseTo(
      650 * 0.75 * 0.5,
    );
  });
});
