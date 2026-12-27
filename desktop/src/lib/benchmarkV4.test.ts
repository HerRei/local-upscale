import { describe, expect, it, vi } from 'vitest';

vi.mock('./platform', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./platform')>()),
  detectPlatform: () => 'macos',
}));

import {
  BENCHMARK_REFERENCES,
  BENCHMARK_V4,
  V4_BUCKET_PARTS,
  buildLeaderboardSubmission,
  normalizeHardwareKey,
  scoreForTask,
  summarizeBenchmark,
} from './benchmarkScore';
import fixture from './leaderboard-submission-v4.fixture.json';
import partScores from './v4-part-scores.fixture.json';
import stability from './v4-stability.fixture.json';
import versions from './benchmark-versions.fixture.json';
import type { BenchmarkResult, CapabilityInfo, LeaderboardArchSpeed } from './types';

const CAPS = {
  system_ram_total: 16 * 1024 ** 3,
  devices: [
    { id: 'cpu', type: 'cpu', name: 'Apple M1 Pro', total_memory: 16 * 1024 ** 3 },
    {
      id: 'mps',
      type: 'mps',
      name: 'Apple M1 Pro GPU',
      total_memory: 16 * 1024 ** 3,
      is_integrated: true,
      neural_engine: true,
    },
  ],
} as unknown as CapabilityInfo;

function row(
  preset: string,
  device: string,
  deviceType: string,
  seconds: number,
  partScore: number,
  psnr: number | null,
  cv: number,
  slot = 0,
) {
  return {
    device,
    device_type: deviceType,
    device_name: device === 'neural-engine' ? 'Apple Neural Engine' : 'Apple M1 Pro',
    device_slot: slot,
    preset,
    model_id: versions.workload_ids[preset as keyof typeof versions.workload_ids],
    model_name: preset,
    seconds_per_input_mp: seconds,
    part_score: partScore,
    score: 1,
    matched_cpu: true,
    psnr_db: psnr,
    cv_percent: cv,
    status: 'ok',
    status_note: null,
    stable: true,
    thermal_state: 'nominal',
    warmup_iterations: 2,
    scenes: [],
  };
}

/** The M1 Pro result the upload fixture was written from. */
function m1ProResult(): BenchmarkResult {
  return {
    workload_version: BENCHMARK_V4,
    workload_check: 'ok',
    spec_digest: '2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13',
    stable: true,
    cv_percent: 2.05,
    thermal_state: 'nominal',
    result_elapsed_seconds: 402.5,
    cpu_threads: { physical_cores: 8, logical_cores: 10, tested: true },
    sweep_revision: 1,
    scores: { overall: 1003, cpu: 153, gpu: 779, npu: 1003 },
    device_results: [
      row('quick', 'cpu', 'cpu', 3.001, 120, null, 1.21),
      row('quick', 'mps', 'mps', 0.598, 601, 104.37, 0.88),
      row('quick', 'neural-engine', 'coreml', 0.3582, 1003, 52.41, 1.46),
      row('best', 'cpu', 'cpu', 76.55, 101, null, 0.52),
      row('best', 'mps', 'mps', 7.683, 1003, 99.12, 0.31),
      row('cleanup', 'cpu', 'cpu', 0.0476, 1003, null, 2.05),
    ],
  } as unknown as BenchmarkResult;
}

describe('benchmark v4', () => {
  it('scores a part with the very expression the engine and the server use', () => {
    // 1000 * (ref / s) and 1000 * ref / s round differently for these seconds; the app showed
    // and uploaded one score, the engine and the board computed the other.
    for (const [part, seconds, score] of partScores.cases as Array<[string, number, number]>) {
      expect(scoreForTask(part, seconds, BENCHMARK_V4), `${part} ${seconds}`).toBe(score);
    }
  });

  it.each(stability.cases)(
    'checks v4 stability ($stable) and upload limit ($upload_eligible) at $cv_percent%',
    (sample) => {
      const result = m1ProResult();
      result.stable = sample.stable;
      result.cv_percent = sample.cv_percent;
      result.device_results![0].stable = sample.stable;
      result.device_results![0].cv_percent = sample.cv_percent;
      const summary = summarizeBenchmark(result, CAPS)!;
      expect(summary.stable).toBe(sample.stable);
      expect(summary.uploadEligible).toBe(sample.upload_eligible);
    },
  );

  it('requires measured CVs and enforces the 5% steady badge vs 10% upload limit', () => {
    const result = m1ProResult();
    result.device_results![0].cv_percent = null;
    expect(summarizeBenchmark(result, CAPS)!.uploadEligible).toBe(false);
    result.device_results![0].cv_percent = 5;
    result.cv_percent = 5;
    result.stable = false;
    const roundedFiveUnsteady = summarizeBenchmark(result, CAPS)!;
    expect(roundedFiveUnsteady.stable).toBe(false);
    expect(roundedFiveUnsteady.uploadEligible).toBe(true);
    result.device_results![0].cv_percent = 8.44;
    result.cv_percent = 8.44;
    const desktopRun = summarizeBenchmark(result, CAPS)!;
    expect(desktopRun.stable).toBe(false);
    expect(desktopRun.uploadEligible).toBe(true);
    const sub = buildLeaderboardSubmission(desktopRun, '0.8.1-beta', true)!;
    expect(sub.integrity.stable).toBe(false);
    expect(sub.integrity.max_cv_percent).toBe(8.44);
    // Forged stability flags in either direction are rejected locally just like the server.
    result.stable = true;
    expect(summarizeBenchmark(result, CAPS)!.uploadEligible).toBe(false);
    result.device_results![0].cv_percent = 4.99;
    result.cv_percent = 4.99;
    result.stable = false;
    expect(summarizeBenchmark(result, CAPS)!.uploadEligible).toBe(false);
    result.device_results![0].cv_percent = 10.01;
    result.cv_percent = 10.01;
    expect(summarizeBenchmark(result, CAPS)!.uploadEligible).toBe(false);
  });

  it('scores the reference Mac as the engine does', () => {
    const summary = summarizeBenchmark(m1ProResult(), CAPS)!;
    expect(summary.benchmarkVersion).toBe(BENCHMARK_V4);
    expect(summary.overallScore).toBe(1003);
    expect(summary.cpuScore).toBe(153);
    expect(summary.gpuScore).toBe(779);
    expect(summary.npuScore).toBe(1003);
    expect(summary.tasks.map((task) => task.score)).toEqual([120, 601, 1003, 101, 1003, 1003]);
    expect(summary.uploadEligible).toBe(true);
  });

  it('builds exactly the schema 3 body the leaderboard server is tested with', () => {
    const summary = summarizeBenchmark(m1ProResult(), CAPS)!;
    const arch = fixture.arch_speeds as LeaderboardArchSpeed[];
    expect(buildLeaderboardSubmission(summary, '0.8.0', false, arch)).toEqual(fixture);
  });

  it('never mixes two devices into one bucket score', () => {
    const result = m1ProResult();
    result.device_results = [
      row('quick', 'cuda:0', 'cuda', 0.2, 1796, 60, 1),
      row('best', 'cuda:1', 'cuda', 4.0, 1927, 60, 1, 1),
      row('quick', 'cpu', 'cpu', 3.001, 120, null, 1.21),
      row('best', 'cpu', 'cpu', 76.55, 101, null, 0.52),
      row('cleanup', 'cpu', 'cpu', 0.0476, 1003, null, 2.05),
    ] as never;
    const summary = summarizeBenchmark(result, CAPS)!;
    expect(summary.gpuScore).toBeNull();
    expect(summary.overallScore).not.toBeNull();
  });

  it('needs all three parts for an overall score', () => {
    const result = m1ProResult();
    result.device_results = result.device_results!.filter((r) => r.preset !== 'cleanup');
    expect(summarizeBenchmark(result, CAPS)!.overallScore).toBeNull();
  });

  it('uploads only a checked v4 result from a computer that kept its speed', () => {
    const failed = { ...m1ProResult(), workload_check: 'failed' };
    expect(summarizeBenchmark(failed, CAPS)!.uploadEligible).toBe(false);
    const mixed = { ...m1ProResult(), thermal_state: 'mixed' };
    expect(summarizeBenchmark(mixed, CAPS)!.uploadEligible).toBe(false);
    // A v4 result from before the spec digest was part of the result.
    const undigested = { ...m1ProResult(), spec_digest: undefined };
    expect(summarizeBenchmark(undigested, CAPS)!.uploadEligible).toBe(false);
    const old = { ...m1ProResult(), workload_version: 'localsr-benchmark-v3.1' };
    const summary = summarizeBenchmark(old, CAPS)!;
    expect(summary.uploadEligible).toBe(false);
    expect(buildLeaderboardSubmission(summary, '0.8.0')).toBeNull();
  });

  it('drops a mismatched device and sends nothing private', () => {
    const result = m1ProResult();
    const ne = result.device_results![2];
    ne.matched_cpu = false;
    ne.status = 'mismatch';
    ne.status_note = '/Users/secretuser/private/traceback';
    const summary = summarizeBenchmark(result, CAPS)!;
    expect(summary.npuScore).toBeNull();
    const payload = buildLeaderboardSubmission(summary, '0.8.0', false)!;
    const raw = JSON.stringify(payload);
    expect(raw).not.toContain('secretuser');
    expect(raw).not.toContain('status_note');
    expect(payload.hardware.ram_gb).toBe(16);
    expect(payload.hardware.gpu?.vram_gb).toBeNull();
    expect(payload.scores.npu).toBeNull();
    expect(payload.workloads.map((w) => w.device_type)).not.toContain('coreml');
  });

  it('keeps one GPU through two backends apart, as the server groups them', () => {
    const row = {
      cpu: 'AMD Ryzen 7 7800X3D',
      gpu: 'NVIDIA GeForce RTX 4070',
      npu: null,
      ramGb: 32,
      unifiedMemory: false,
      os: 'Windows',
      suiteTier: 'standard' as const,
      benchmarkVersion: BENCHMARK_V4,
    };
    expect(normalizeHardwareKey({ ...row, gpuBackend: 'CUDA' })).not.toBe(
      normalizeHardwareKey({ ...row, gpuBackend: 'DirectML' }),
    );
    expect(normalizeHardwareKey({ ...row, gpuBackend: 'CUDA' })).toBe(
      normalizeHardwareKey({ ...row, gpuBackend: ' cuda ' }),
    );
  });

  it('agrees with the engine on the frozen constants', () => {
    expect(versions.engine_workload_version).toBe(BENCHMARK_V4);
    expect(BENCHMARK_REFERENCES[BENCHMARK_V4]).toEqual(versions.references[BENCHMARK_V4]);
    expect(V4_BUCKET_PARTS).toEqual(versions.bucket_parts);
  });
});
