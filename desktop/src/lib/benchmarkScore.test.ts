import { describe, expect, it } from 'vitest';
import {
  boardVersionFor,
  buildLeaderboardSubmission,
  cleanCpuName,
  comparableBoardEntries,
  computePlacement,
  rankEntries,
  extractHardwareCombo,
  formatPlainBenchmarkSummary,
  normalizeHardwareKey,
  parseCommunityEntries,
  scoreForTask,
  summarizeBenchmark,
  weightedGeometricMean,
  windowLeaderboardEntries,
} from './benchmarkScore';
import * as benchmarkScoreModule from './benchmarkScore';
import cpuNames from './cpu-names.fixture.json';
import serverAnswer from './leaderboard-server-answer.json';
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
  it('uses the calibration for each workload version without changing stored v3 scores', () => {
    const old = sampleV3Result();
    const calibrated = { ...sampleV3Result(), workload_version: 'localsr-benchmark-v3.1' };
    const oldSummary = summarizeBenchmark(old, MAC_CAPS)!;
    const newSummary = summarizeBenchmark(calibrated, MAC_CAPS)!;
    expect(oldSummary.tasks.find((task) => task.preset === 'best')?.score).toBe(1000);
    expect(newSummary.tasks.find((task) => task.preset === 'best')?.score).toBe(3408);
    expect(
      summarizeBenchmark({ ...old, workload_version: 'localsr-benchmark-v3.2' }, MAC_CAPS),
    ).toBeNull();
  });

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

  it('names an Apple Silicon Mac by its chip, as the engine reports the devices', () => {
    // The engine calls the CPU device "CPU" and the GPU "Apple GPU (Metal)"; the chip's name
    // comes with the GPU. Without it every Apple Silicon Mac would share one board row.
    const caps = {
      system_ram_total: 16 * 1024 ** 3,
      devices: [
        {
          id: 'mps',
          type: 'mps',
          name: 'Apple GPU (Metal)',
          chip: 'Apple M1 Pro',
          total_memory: 12 * 1024 ** 3,
          is_integrated: true,
          neural_engine: true,
        },
        { id: 'cpu', type: 'cpu', name: 'CPU', total_memory: 16 * 1024 ** 3 },
      ],
    } as unknown as CapabilityInfo;
    const combo = extractHardwareCombo(caps, sampleV3Result());
    expect(combo.cpuName).toBe('Apple M1 Pro');
    expect(combo.gpuName).toBe('Apple M1 Pro');
    expect(combo.display).toMatch(
      /^Apple M1 Pro \(10c\) · Apple M1 Pro \(Metal\) · Apple Neural Engine · 16 GB Unified · /,
    );
    // A PC's CPU keeps the name the engine gives it.
    const pc = {
      system_ram_total: 32 * 1024 ** 3,
      devices: [
        {
          id: 'cuda:0',
          type: 'cuda',
          name: 'NVIDIA GeForce RTX 4070',
          total_memory: 12 * 1024 ** 3,
        },
        { id: 'cpu', type: 'cpu', name: 'CPU', total_memory: 32 * 1024 ** 3 },
      ],
    } as unknown as CapabilityInfo;
    expect(extractHardwareCombo(pc).cpuName).toBe('CPU');
  });

  it('names every CPU by the brand the engine reads, with tidy spaces', () => {
    // Every Windows and Linux CPU used to be "CPU": the CPU board could not name it, and
    // machines with different processors but the same GPU merged into one group.
    const pc = {
      system_ram_total: 32 * 1024 ** 3,
      devices: [
        {
          id: 'cuda:0',
          type: 'cuda',
          // Some drivers report names with two spaces; the server refuses those.
          name: 'NVIDIA  GeForce RTX 4070 ',
          total_memory: 12 * 1024 ** 3,
        },
        {
          id: 'cpu',
          type: 'cpu',
          name: 'CPU',
          chip: 'AMD Ryzen 9  7950X',
          total_memory: 32 * 1024 ** 3,
        },
      ],
    } as unknown as CapabilityInfo;
    const combo = extractHardwareCombo(pc, sampleV3Result());
    expect(combo.cpuName).toBe('AMD Ryzen 9 7950X');
    expect(combo.gpuName).toBe('NVIDIA GeForce RTX 4070');
    expect(combo.display).toMatch(/^AMD Ryzen 9 7950X \(10c\) · NVIDIA GeForce RTX 4070 \(12 GB/);
    expect(combo.display).not.toMatch(/ {2}/);
  });

  it('cleans CPU names as the engine and the server do', () => {
    for (const [raw, clean] of cpuNames.cases as Array<[string, string]>) {
      expect(cleanCpuName(raw), raw).toBe(clean);
      expect(cleanCpuName(clean), clean).toBe(clean);
    }
    // The board groups a registry string with its clean name, as the server does.
    const key = (cpu: string) =>
      normalizeHardwareKey({
        cpu,
        gpu: null,
        npu: null,
        ramGb: 16,
        unifiedMemory: false,
        os: 'Windows',
      });
    expect(key('Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz')).toBe(key('Intel Core i7-8700K'));
  });

  it('computes separate CPU, GPU, NPU sub-scores and uses best verified device per task for Overall', () => {
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    expect(summary.suiteTier).toBe('standard');
    // NPU beats GPU on Quick (0.42 vs 0.48 s/MP -> ~1143 pts), GPU runs Best (1000 pts), CPU runs Cleanup (1000 pts)
    expect(summary.npuScore).toBe(1143);
    expect(summary.cpuScore).toBe(600);
    expect(summary.gpuScore).toBe(1000);
    expect(summary.overallScore).toBe(1058);
    // v3 results stay readable here; the leaderboard takes v4 only (benchmarkV4.test.ts).
    expect(summary.uploadEligible).toBe(false);
    expect(summary.ineligibleReason).toContain('older version');
  });

  it('disqualifies mismatched PSNR devices and sends no v3 result', () => {
    const res = sampleV3Result();
    res.device_results![2].matched_cpu = false;
    res.device_results![2].status = 'mismatch';
    res.device_results![2].status_note = '/Users/secretuser/private/traceback';
    const summary = summarizeBenchmark(res, MAC_CAPS)!;
    expect(summary.npuScore).toBeNull();
    // What a v4 upload leaves out is tested in benchmarkV4.test.ts.
    expect(buildLeaderboardSubmission(summary, '0.7.0', false)).toBeNull();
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

  it('formats the plain summary without naming a reference machine as an entry', () => {
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    const text = formatPlainBenchmarkSummary(summary, '0.8.0');
    expect(text).toContain('Overall score: 1058 (1,000 is a fixed reference score)');
    expect(text).toBe(`LocalSR 0.8.0 Benchmark (localsr-benchmark-v3 · standard)
Hardware: Apple M1 Pro (10c) · Apple M1 Pro (Metal) · Apple Neural Engine · 16 GB Unified · Linux (arm64)
Overall score: 1058 (1,000 is a fixed reference score)
CPU: 600 · GPU: 1000 · NPU: 1143
Stability: Stable (max CV 1.9%, thermal: nominal)

Tasks:
  - Quick upscale (LocalSR Quick ×4) [Apple M1 Pro]: 500 pts (0.96 s/MP, verified)
  - Quick upscale (LocalSR Quick ×4) [Apple M1 Pro]: 1000 pts (0.48 s/MP, 58.1 dB)
  - Quick upscale (LocalSR Quick ×4) [Apple Neural Engine]: 1143 pts (0.42 s/MP, 52.3 dB)
  - Best upscale (RealPLKSR ×4) [Apple M1 Pro]: 1000 pts (1.85 s/MP, 56.4 dB)
  - Pipeline & clean-up (Pipeline & Cleanup) [Apple M1 Pro]: 1000 pts (0.35 s/MP, verified)`);
  });
});

// ---------------------------------------------------------------------------------------------
// The public leaderboard (spec section 4): no invented entries, the server's order and ties.
// ---------------------------------------------------------------------------------------------

function boardEntries() {
  return parseCommunityEntries(serverAnswer.board.entries);
}

function mySummary(score: number, os = 'macOS') {
  const base = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
  return {
    ...base,
    overallScore: score,
    cpuScore: score,
    gpuScore: score,
    npuScore: score,
    hardware: { ...base.hardware, os, cpuName: 'My Own Chip', gpuName: 'My Own Chip' },
  };
}

describe('public leaderboard placement', () => {
  it('has no bundled entries: nothing exists without a fetch', () => {
    expect('REFERENCE_LEADERBOARD' in benchmarkScoreModule).toBe(false);
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    const place = computePlacement(summary, 'overall');
    expect(place.entries).toEqual([]);
    expect(place.rankBox).toBeNull();
    expect(place.wouldBe).toBeNull();
  });

  it('an empty board gives no row and no rank, not even for the own unshared result', () => {
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
    const place = computePlacement(summary, 'overall', { communityEntries: [], isShared: false });
    expect(place.entries).toHaveLength(0);
    expect(place.rankBox).toBeNull();
  });

  it('ties share a rank (1, 2, 2, 4) and are listed by name', () => {
    const mk = (id: string, combo: string, overall: number) => ({
      id,
      key: id,
      combo,
      cpu: combo,
      gpu: null,
      npu: null,
      ramGb: 8,
      unifiedMemory: false,
      os: 'Linux',
      overall,
      gpuScore: null,
      cpuScore: overall,
      npuScore: null,
    });
    const ranked = rankEntries(
      [mk('z', 'Zeta', 900), mk('t', 'top', 1200), mk('a', 'alpha', 900), mk('l', 'low', 100)],
      'overall',
    );
    expect(ranked.map((e) => [e.combo, e.rank])).toEqual([
      ['top', 1],
      ['alpha', 2],
      ['Zeta', 2],
      ['low', 4],
    ]);
  });

  it.each(['overall', 'gpu', 'cpu', 'npu'] as const)(
    'gives the server page the same order and ranks in %s, for every system filter (C28)',
    (bucket) => {
      for (const os of ['all', 'macOS', 'Windows', 'Linux'] as const) {
        const place = computePlacement(null, bucket, {
          communityEntries: boardEntries(),
          osFilter: os,
        });
        expect(place.entries.map((e) => [e.id, e.rank])).toEqual(serverAnswer.expected[bucket][os]);
      }
    },
  );

  it('keeps the own unshared row at "–" and never shifts another rank', () => {
    const board = boardEntries();
    const without = computePlacement(null, 'overall', { communityEntries: board });
    const score = without.entries[5].overall; // lands among the ties of the sixth entry
    const withMine = computePlacement(mySummary(score), 'overall', {
      communityEntries: board,
      isShared: false,
    });
    const mine = withMine.entries.find((e) => e.isCurrent)!;
    expect(mine.rank).toBeNull();
    expect(mine.isShared).toBe(false);
    const others = withMine.entries.filter((e) => !e.isCurrent);
    expect(others.map((e) => [e.id, e.rank])).toEqual(without.entries.map((e) => [e.id, e.rank]));
    const higher = without.entries.filter((e) => e.overall > score).length;
    expect(withMine.wouldBe).toEqual({ rank: higher + 1, total: board.length });
    expect(withMine.rankBox).toEqual({
      label: 'Overall',
      text: `would be ${higher + 1} of ${board.length}`,
      wouldBe: true,
    });
    // the row stands behind every entry with the same score
    const at = withMine.entries.indexOf(mine);
    expect(withMine.entries.slice(0, at).every((e) => e.overall >= score)).toBe(true);
    expect(withMine.entries.slice(at + 1).every((e) => e.overall < score)).toBe(true);
  });

  it('a score below the whole board reads "would be" with a total that contains it', () => {
    const board = boardEntries();
    const place = computePlacement(mySummary(1), 'overall', { communityEntries: board });
    expect(place.wouldBe).toEqual({ rank: board.length + 1, total: board.length + 1 });
  });

  it('marks the shared result as This computer with its real rank', () => {
    const board = boardEntries();
    const first = board.find((e) => e.cpu === 'Zeta Box')!;
    const summary = mySummary(first.overall);
    summary.hardware = {
      ...summary.hardware,
      cpuName: first.cpu,
      gpuName: first.gpu ?? '',
      npuName: first.npu ?? '',
      ramGb: first.ramGb,
      unifiedMemory: first.unifiedMemory,
      os: first.os,
    };
    const place = computePlacement(summary, 'overall', {
      communityEntries: board,
      isShared: true,
    });
    const mine = place.entries.filter((e) => e.isCurrent);
    expect(mine).toHaveLength(1);
    expect(mine[0].id).toBe(first.id);
    expect(mine[0].isShared).toBe(true);
    expect(mine[0].rank).not.toBeNull();
    expect(place.rankBox?.text).toBe(`${mine[0].rank} of ${board.length}`);
    expect(place.entries).toHaveLength(board.length);
  });

  it('ranks inside the chosen category and system filter', () => {
    const board = boardEntries();
    const place = computePlacement(mySummary(1500), 'npu', {
      communityEntries: board,
      osFilter: 'macOS',
    });
    const inMac = serverAnswer.expected.npu.macOS.length;
    expect(place.entries.filter((e) => !e.isCurrent)).toHaveLength(inMac);
    expect(place.wouldBe?.total).toBe(inMac);
    expect(place.rankBox?.label).toBe('NPU');
  });

  it('search does not renumber', () => {
    const place = computePlacement(null, 'overall', { communityEntries: boardEntries() });
    const target = place.entries[9];
    const found = windowLeaderboardEntries(place.entries, target.cpu, 12);
    const row = found.items.find((i) => i.type === 'entry' && i.entry.id === target.id);
    expect(row && row.type === 'entry' && row.entry.rank).toBe(target.rank);
  });

  it('shows 12 rows: the top 7 and 5 around the own row with a gap line', () => {
    const board = boardEntries();
    const place = computePlacement(mySummary(1), 'overall', { communityEntries: board });
    const win = windowLeaderboardEntries(place.entries, '', 12);
    const entries = win.items.filter((i) => i.type === 'entry');
    expect(entries).toHaveLength(12);
    expect(win.items.filter((i) => i.type === 'gap')).toHaveLength(1);
    expect(win.items[7].type).toBe('gap');
    expect(entries.slice(0, 7).map((i) => i.type === 'entry' && i.entry.rank)).toEqual(
      place.entries.slice(0, 7).map((e) => e.rank),
    );
    expect(entries.at(-1)?.type === 'entry' && entries.at(-1)!.entry.isCurrent).toBe(true);
    // 23 rows in all, 12 shown, 11 hidden between rank 8 and the last community entry
    const gap = win.items[7];
    expect(gap.type === 'gap' && gap.hiddenCount).toBe(place.entries.length - 12);
  });

  it('counts the others for the same hardware as peers, not the own shared run', () => {
    const board = boardEntries();
    const peer = board.find((e) => (e.runs ?? 1) === 3)!;
    const summary = mySummary(peer.overall + 20);
    summary.hardware = {
      ...summary.hardware,
      cpuName: peer.cpu,
      gpuName: peer.gpu ?? '',
      npuName: peer.npu ?? '',
      ramGb: peer.ramGb,
      unifiedMemory: peer.unifiedMemory,
      os: peer.os,
    };
    const unshared = computePlacement(summary, 'overall', { communityEntries: board });
    expect(unshared.peerComparison?.runs).toBe(3);
    const shared = computePlacement(summary, 'overall', {
      communityEntries: board,
      isShared: true,
    });
    expect(shared.peerComparison?.runs).toBe(2);
  });
});

describe('a hostile or broken board answer', () => {
  const row = (over: Record<string, unknown> = {}) => ({
    id: 'x',
    hardware_combo: 'Box',
    hardware: { cpu: { name: 'Box' }, os: 'macOS', ram_gb: 16 },
    scores: { overall: 1000 },
    runs: 1,
    ...over,
  });

  it('keeps all valid rows', () => {
    const rows = Array.from({ length: 1500 }, (_, i) =>
      row({ id: `r${i}`, hardware: { cpu: { name: `Box ${i}` }, os: 'macOS', ram_gb: 16 } }),
    );
    expect(parseCommunityEntries(rows)).toHaveLength(1500);
  });

  it('reads only numbers and numeric text, never an object or an array', () => {
    const hostile = {
      valueOf() {
        throw new Error('boom');
      },
    };
    const rows = [
      row({ id: 'a', scores: { overall: hostile } }),
      row({ id: 'b', scores: { overall: [1500] } }),
      row({ id: 'c', scores: { overall: { n: 1 } } }),
      row({ id: 'd', hardware: { cpu: { name: 'D' }, os: 'macOS', ram_gb: hostile } }),
      row({ id: 'e', hardware: { cpu: { name: 'E' }, os: 'macOS', ram_gb: [16] } }),
      row({ id: 'f', runs: [9], hardware: { cpu: { name: 'F' }, os: 'macOS', ram_gb: 8 } }),
      row({ id: 'g', hardware: { cpu: { name: 'G' }, gpu: { name: 'G', vram_gb: hostile } } }),
    ];
    let parsed: ReturnType<typeof parseCommunityEntries> = [];
    expect(() => {
      parsed = parseCommunityEntries(rows);
    }).not.toThrow();
    expect(parsed.map((entry) => entry.cpu).sort()).toEqual(['D', 'E', 'F', 'G']);
    const byCpu = (cpu: string) => parsed.find((entry) => entry.cpu === cpu)!;
    expect(byCpu('E').ramGb).toBe(0);
    expect(byCpu('F').runs).toBe(1);
    expect(byCpu('G').gpuVramGb).toBeNull();
  });

  it('still accepts numeric text from an older server', () => {
    const [entry] = parseCommunityEntries([row({ scores: { overall: '1234' }, runs: '3' })]);
    expect(entry.overall).toBe(1234);
    expect(entry.runs).toBe(3);
  });

  it('gives every row its own key made here, whatever ids the server sends', () => {
    const rows = ['A', 'B', 'C'].map((name) =>
      row({
        id: 'same',
        hardware: { cpu: { name }, os: 'macOS', ram_gb: 16 },
        hardware_combo: name,
      }),
    );
    const entries = parseCommunityEntries(rows);
    expect(entries).toHaveLength(3);
    const keys = entries.map((entry) => entry.key);
    expect(new Set(keys).size).toBe(3);
    for (const key of keys) {
      expect(key.startsWith('board:')).toBe(true);
      expect(key).not.toContain('same');
    }
  });

  it('keeps the own row key apart from every board key', () => {
    const board = parseCommunityEntries([row({ id: 'this-machine' })]);
    const place = computePlacement(mySummary(1), 'overall', { communityEntries: board });
    const keys = place.entries.map((entry) => entry.key);
    expect(new Set(keys).size).toBe(keys.length);
  });
});

it('keeps every returned community group beyond 1200', () => {
  const row = serverAnswer.board.entries[0];
  const rows = Array.from({ length: 1201 }, (_, i) => ({
    ...row,
    id: `group-${i}`,
    hardware_combo: `Chip ${i}`,
    hardware: { ...row.hardware, cpu: { name: `Chip ${i}` } },
  }));
  expect(parseCommunityEntries(rows)).toHaveLength(1201);
});

it('keeps leaderboard comparisons within the benchmark version', () => {
  const first = serverAnswer.board.entries[0];
  const entries = parseCommunityEntries([
    { ...first, id: 'old', benchmark_version: 'localsr-benchmark-v3' },
    {
      ...first,
      id: 'new',
      benchmark_version: 'localsr-benchmark-v3.1',
      scores: { ...first.scores, overall: 8000 },
    },
  ]);
  expect(entries).toHaveLength(2);
  const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;
  const placement = computePlacement(summary, 'overall', { communityEntries: entries });
  expect(placement.total).toBe(1);
  expect(placement.entries.every((entry) => entry.isCurrent || entry.id === 'old')).toBe(true);
});

it('agrees with the shared version and calibration fixture', async () => {
  const fixture = await import('./benchmark-versions.fixture.json');
  const version = fixture.engine_workload_version as keyof typeof fixture.references;
  expect(benchmarkScoreModule.BENCHMARK_REFERENCES[version]).toEqual(fixture.references[version]);
  expect(
    benchmarkScoreModule.scoreForTask('restoration', 1, fixture.engine_workload_version),
  ).toBeNull();
  expect(benchmarkScoreModule.scoreForTask('restoration', 1, 'localsr-benchmark-v3')).toBe(1200);
});

describe('boardVersionFor and comparableBoardEntries', () => {
  it('picks the summary benchmark version when present and filters matching board entries', () => {
    const entries = [
      { id: 'old', benchmarkVersion: 'localsr-benchmark-v3' },
      { id: 'missing', benchmarkVersion: undefined },
      { id: 'new', benchmarkVersion: 'localsr-benchmark-v3.1' },
    ];
    const summary = summarizeBenchmark(sampleV3Result(), MAC_CAPS)!;

    expect(boardVersionFor(summary, entries)).toBe('localsr-benchmark-v3');
    expect(comparableBoardEntries(entries, 'localsr-benchmark-v3').map((e) => e.id)).toEqual([
      'old',
      'missing',
    ]);
    expect(comparableBoardEntries(entries, 'localsr-benchmark-v3.1').map((e) => e.id)).toEqual([
      'new',
    ]);
  });

  it('defaults to v3.1 when no summary exists and the board has v3.1 entries, else v3', () => {
    const v3Only = [{ id: 'old', benchmarkVersion: 'localsr-benchmark-v3' }];
    const mixed = [
      { id: 'old', benchmarkVersion: 'localsr-benchmark-v3' },
      { id: 'new', benchmarkVersion: 'localsr-benchmark-v3.1' },
    ];

    expect(boardVersionFor(null, v3Only)).toBe('localsr-benchmark-v3');
    expect(boardVersionFor(null, mixed)).toBe('localsr-benchmark-v3.1');
  });

  it('shows the v4 board when there is no local result and the board has v4 rows', () => {
    const entries = [
      { id: 'old', benchmarkVersion: 'localsr-benchmark-v3.1' },
      { id: 'new', benchmarkVersion: 'localsr-benchmark-v4' },
    ];
    expect(boardVersionFor(null, entries)).toBe('localsr-benchmark-v4');
    expect(boardVersionFor(null, [])).toBe('localsr-benchmark-v4');
  });
});
