import { describe, expect, it } from 'vitest';
import {
  buildLeaderboardSubmission,
  computePlacement,
  extractHardwareCombo,
  formatPlainBenchmarkSummary,
  parseCommunityEntries,
  scoreForTask,
  summarizeBenchmark,
  weightedGeometricMean,
  windowLeaderboardEntries,
} from './benchmarkScore';
import type { BenchmarkResult, CapabilityInfo } from './types';

const MAC_CAPS: CapabilityInfo = {
  system_ram_total: 16 * 1024 ** 3,
  system_ram_available: 8 * 1024 ** 3,
  system_memory_pressure_percent: 42,
  system_memory_pressure_level: 'normal',
  system_compressed_memory: 0,
  system_swap_total: 0,
  system_swap_used: 0,
  devices: [
    {
      id: 'mps',
      type: 'mps',
      name: 'Apple M1 Pro',
      total_memory: 16 * 1024 ** 3,
      free_memory: 10 * 1024 ** 3,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [256],
      neural_engine: true,
    },
    {
      id: 'cpu',
      type: 'cpu',
      name: 'Apple M1 Pro',
      total_memory: 16 * 1024 ** 3,
      free_memory: 8 * 1024 ** 3,
      supports_fp16: false,
      is_integrated: true,
      recommended_tile_sizes: [256],
    },
  ],
};

function sampleV3Result(): BenchmarkResult {
  return {
    workload_version: 'localsr-benchmark-v3',
    recommended_device: 'mps',
    recommended_device_name: 'Apple M1 Pro',
    recommended_device_seconds_per_input_mp: 0.48,
    stable: true,
    cv_percent: 1.9,
    thermal_state: 'nominal',
    elapsed_seconds: 64.2,
    cpu_threads: {
      physical_cores: 10,
      logical_cores: 10,
      tested: false,
    },
    device_results: [
      {
        device: 'cpu',
        device_type: 'cpu',
        device_name: 'Apple M1 Pro',
        preset: 'quick',
        model_id: 'localsr_quick_x4_v1',
        model_name: 'LocalSR Quick ×4',
        seconds_per_input_mp: 0.96,
        score: 16.7,
        matched_cpu: true,
        psnr_db: null,
        cv_percent: 1.2,
        status: 'ok',
        status_note: '',
        recommended: false,
      },
      {
        device: 'mps',
        device_type: 'mps',
        device_name: 'Apple M1 Pro',
        preset: 'quick',
        model_id: 'localsr_quick_x4_v1',
        model_name: 'LocalSR Quick ×4',
        seconds_per_input_mp: 0.48,
        score: 33.3,
        matched_cpu: true,
        psnr_db: 58.1,
        cv_percent: 1.4,
        status: 'ok',
        status_note: '',
        recommended: true,
      },
      {
        device: 'neural-engine',
        device_type: 'coreml',
        device_name: 'Apple Neural Engine',
        preset: 'quick',
        model_id: 'localsr_quick_x4_v1',
        model_name: 'LocalSR Quick ×4',
        seconds_per_input_mp: 0.42,
        score: 38.1,
        matched_cpu: true,
        psnr_db: 52.3,
        cv_percent: 1.8,
        status: 'ok',
        status_note: '',
        recommended: false,
      },
      {
        device: 'mps',
        device_type: 'mps',
        device_name: 'Apple M1 Pro',
        preset: 'best',
        model_id: 'realplksr_nomoswebphoto_x4',
        model_name: 'RealPLKSR ×4',
        seconds_per_input_mp: 1.85,
        score: 8.6,
        matched_cpu: true,
        psnr_db: 56.4,
        cv_percent: 1.9,
        status: 'ok',
        status_note: '',
        recommended: true,
      },
      {
        device: 'cpu',
        device_type: 'cpu',
        device_name: 'Apple M1 Pro',
        preset: 'cleanup',
        model_id: 'builtin_cleanup',
        model_name: 'Pipeline & Cleanup',
        seconds_per_input_mp: 0.35,
        score: 2.86,
        matched_cpu: true,
        psnr_db: null,
        cv_percent: 0.9,
        status: 'ok',
        status_note: '',
        recommended: false,
      },
    ],
  } as unknown as BenchmarkResult;
}

describe('benchmarkScore', () => {
  it('computes reference-invariant geometric mean scores', () => {
    expect(scoreForTask('quick', 0.48)).toBe(1000);
    expect(scoreForTask('quick', 0.24)).toBe(2000);
    expect(
      weightedGeometricMean([
        { score: 1000, weight: 0.5 },
        { score: 4000, weight: 0.5 },
      ]),
    ).toBe(2000);
  });

  it('does not double-count unified memory on Apple Silicon', () => {
    const combo = extractHardwareCombo(MAC_CAPS, sampleV3Result());
    expect(combo.unifiedMemory).toBe(true);
    expect(combo.ramGb).toBe(16);
    expect(combo.gpuVramGb).toBeNull();
    expect(combo.npuName).toBe('Apple Neural Engine');
    expect(combo.display).toContain('16 GB Unified');
    expect(combo.display).not.toContain('16 GB · Metal');
  });

  it('computes separate CPU, GPU, NPU sub-scores and uses best verified device per task for Overall', () => {
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    expect(summary.suiteTier).toBe('standard');
    // NPU beats GPU on Quick (0.42 vs 0.48 s/MP -> ~1143 pts), GPU runs Best (1000 pts), CPU runs Cleanup (1000 pts)
    expect(summary.npuScore).toBeGreaterThan(1100);
    expect(summary.gpuScore).toBe(1000);
    expect(summary.overallScore).toBeGreaterThan(1000);
    expect(summary.uploadEligible).toBe(true);
  });

  it('disqualifies mismatched PSNR devices and strips PII from LeaderboardSubmission', () => {
    const res = sampleV3Result();
    res.device_results![2].matched_cpu = false;
    res.device_results![2].status = 'mismatch';
    res.device_results![2].status_note = '/Users/secretuser/private/traceback';
    const summary = summarizeBenchmark(res, MAC_CAPS)!;
    expect(summary.npuScore).toBeNull();

    const payload = buildLeaderboardSubmission(summary, '0.7.0', false)!;
    const rawJson = JSON.stringify(payload);
    expect(rawJson).not.toContain('secretuser');
    expect(rawJson).not.toContain('status_note');
    expect(payload.hardware.ram_gb).toBe(16);
    expect(payload.hardware.gpu?.vram_gb).toBeNull();
    expect(payload.scores.npu).toBeNull();
  });

  it('computes placement against reference leaderboard and formats plain text summary', () => {
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    const place = computePlacement(summary, 'overall');
    expect(place.rank).toBeGreaterThanOrEqual(1);
    expect(place.percentile).toBeGreaterThan(0);
    expect(place.entries.some((e) => e.isCurrent)).toBe(true);

    const text = formatPlainBenchmarkSummary(summary, '0.7.0');
    expect(text).toContain('LocalSR 0.7.0 Benchmark');
    expect(text).toContain('Apple M1 Pro');
  });

  it('avoids duplicate backend parentheses in hardware combo and ignores legacy v2.1 reports', () => {
    const capsWithParen = {
      ...MAC_CAPS,
      devices: [{ ...MAC_CAPS.devices[0], name: 'Apple M1 Pro (Metal)' }, MAC_CAPS.devices[1]],
    };
    const hw = extractHardwareCombo(capsWithParen);
    expect(hw.display).toContain('Apple M1 Pro (Metal)');
    expect(hw.display).not.toContain('(Metal) (Metal)');

    const legacyReport = {
      ...sampleV3Result(),
      workload_version: 'localsr-benchmark-v2.1',
    };
    expect(summarizeBenchmark(legacyReport, MAC_CAPS)).toBeNull();
  });

  it('aggregates duplicate community uploads by median and windows large boards around This machine', () => {
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    const sub1 = buildLeaderboardSubmission(summary, '0.7.0', false)!;
    const sub2 = { ...sub1, scores: { ...sub1.scores, overall: 1120 } };
    const sub3 = { ...sub1, scores: { ...sub1.scores, overall: 980 } };
    const manyFaster = Array.from({ length: 30 }, (_, idx) => ({
      id: `fast-${idx}`,
      combo: `Workstation GPU #${idx + 1}`,
      cpu: `Threadripper #${idx + 1}`,
      gpu: `RTX GPU #${idx + 1}`,
      ram_gb: 64,
      os: 'Linux',
      overall: 5000 - idx * 50,
      gpu_score: 5200 - idx * 50,
      cpu_score: 1400,
    }));

    const parsed = parseCommunityEntries([sub1, sub2, sub3, ...manyFaster]);
    const m1Peer = parsed.find((e) => e.cpu === 'Apple M1 Pro');
    expect(m1Peer?.runs).toBe(3);
    expect(m1Peer?.minOverall).toBe(980);
    expect(m1Peer?.maxOverall).toBe(1120);

    const place = computePlacement(summary, 'overall', {
      communityEntries: parsed,
      source: 'community',
      isUploaded: true,
    });
    expect(place.communityCount).toBe(31);
    expect(place.communityRuns).toBe(33);
    expect(place.peerComparison?.runs).toBe(3);
    expect(place.rank).toBeGreaterThan(25);
    // Even in the lower half of a 32-entry board, headline never claims a bogus "Top 99%"
    expect(place.rankHeadline).toContain(`#${place.rank}`);

    const win = windowLeaderboardEntries(place.entries, '', 10);
    expect(win.items.some((i) => i.type === 'gap')).toBe(true);
    expect(win.items.some((i) => i.type === 'entry' && i.entry.isCurrent === true)).toBe(true);

    // Search preserves true rank rather than resetting to #1
    const filtered = windowLeaderboardEntries(place.entries, 'this machine', 10);
    expect(filtered.items).toHaveLength(1);
    expect(filtered.items[0].type === 'entry' && filtered.items[0].entry.rank).toBe(place.rank);
  });

  it('keeps header rankSubline equal to the current entry rank including on exact ties', () => {
    const base = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    for (const score of [353, 340, 1000, 640]) {
      const summary = { ...base, overallScore: score, cpuScore: score };
      for (const bucket of ['overall', 'cpu'] as const) {
        const place = computePlacement(summary, bucket);
        const current = place.entries.find((entry) => entry.isCurrent);
        expect(current).toBeDefined();
        expect(place.rank).toBe(current!.rank);
        expect(place.rankSubline).toContain(`#${current!.rank} of ${place.entries.length}`);
      }
    }
  });
});
