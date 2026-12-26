import { get } from 'svelte/store';
import { beforeEach, describe, expect, it } from 'vitest';
import type { LeaderboardEntry, LeaderboardSubmission } from './benchmarkScore';
import {
  finishedBenchmarkRun,
  forgetBenchmarkAsks,
  fetchFailureText,
  leaderboardFailure,
  markBenchmarkAsked,
  submissionLeafPaths,
  submissionLines,
  submitFailureText,
  trackBenchmarkRun,
  wasBenchmarkAsked,
} from './leaderboardShare';

function submission(over: Partial<LeaderboardSubmission> = {}): LeaderboardSubmission {
  return {
    schema_version: 1,
    benchmark_version: 'localsr-benchmark-v3',
    app_version: '0.8.0',
    suite_tier: 'standard',
    hardware_combo: 'Apple M3 Pro, Apple M3 Pro GPU (MLX), Apple Neural Engine, 36 GB Unified',
    hardware: {
      cpu: { name: 'Apple M3 Pro', physical_cores: 12, logical_cores: 12, avx2: false },
      gpu: { name: 'Apple M3 Pro GPU', backend: 'MLX', vram_gb: null, unified_memory: true },
      npu: { name: 'Apple Neural Engine', backend: 'Core ML' },
      ram_gb: 36,
      unified_memory: true,
      os: 'macOS',
      arch: 'arm64',
    },
    scores: { overall: 1840, cpu: 910, gpu: 1790, npu: 1620 },
    workloads: [
      {
        preset: 'quick',
        model_id: 'localsr_quick_x4_v1',
        device_type: 'mps',
        score: 1790,
        seconds_per_input_mp: 0.27,
        psnr_db: 55.1,
        cv_percent: 1.2,
      },
      {
        preset: 'cleanup',
        model_id: 'builtin_cleanup',
        device_type: 'cpu',
        score: 910,
        seconds_per_input_mp: 0.38,
        psnr_db: null,
        cv_percent: 0.9,
      },
    ],
    integrity: {
      stable: true,
      max_cv_percent: 1.2,
      min_psnr_db: 55.1,
      thermal_state: 'nominal',
      elapsed_seconds: 192,
    },
    ...over,
  };
}

describe('the readable list of what is sent', () => {
  it('covers every leaf field of the submission (a new field fails this test)', () => {
    const variants = [
      submission(),
      submission({
        hardware: { ...submission().hardware, gpu: null, npu: null },
      }),
    ];
    for (const sub of variants) {
      const covered = new Set(submissionLines(sub).flatMap((line) => line.fields));
      const missing = submissionLeafPaths(sub).filter((path) => !covered.has(path));
      expect(missing).toEqual([]);
    }
  });

  it('describes every model-speed leaf for empty and populated schema 2', () => {
    const row = {
      model_id: 'model_x4',
      device_type: 'mps',
      precision: 'fp16',
      unit: 'tile1024',
      seconds: 4,
      cv_percent: 2,
    };
    for (const speeds of [[], [row]]) {
      const sub = {
        ...submission(),
        schema_version: 2,
        model_speeds: speeds,
      } as unknown as LeaderboardSubmission;
      const lines = submissionLines(sub);
      const covered = new Set(lines.flatMap((line) => line.fields));
      expect(submissionLeafPaths(sub).filter((path) => !covered.has(path))).toEqual([]);
      const line = lines.find((entry) => entry.label === 'Model speeds');
      expect(line?.value).toBe(
        speeds.length
          ? '1 model: model, device, precision, seconds per output megapixel, per run or per 1024 px tile, variation'
          : 'none',
      );
      expect(lines.findIndex((entry) => entry.label === 'Model speeds')).toBe(
        lines.findIndex((entry) => entry.label === 'Timings') + 1,
      );
    }
  });

  it('describes every leaf of a schema 3 body, with or without model type speeds', () => {
    const row = {
      profile_id: 'plksr_b4243d4d',
      device_type: 'mps',
      precision: 'fp32',
      unit: 'out_mp' as const,
      seconds: 0.41,
      cv_percent: 2,
    };
    for (const arch of [[], [row, { ...row, device_type: 'coreml', precision: 'fp16' }]]) {
      const base = submission();
      const sub: LeaderboardSubmission = {
        ...base,
        schema_version: 3,
        benchmark_version: 'localsr-benchmark-v4',
        workloads: base.workloads.map((workload) => ({ ...workload, device_slot: 0 })),
        integrity: { ...base.integrity, workload_check: 'ok' },
        sweep_revision: arch.length ? 1 : 0,
        arch_speeds: arch,
      };
      const lines = submissionLines(sub);
      const covered = new Set(lines.flatMap((line) => line.fields));
      expect(submissionLeafPaths(sub).filter((path) => !covered.has(path))).toEqual([]);
      expect(lines.find((line) => line.label === 'Model type speeds')?.value).toBe(
        arch.length
          ? '1 model type: type, device, precision, seconds per output megapixel, per run or per 1024 px tile, variation'
          : 'none',
      );
      expect(lines.some((line) => line.label === 'Model speeds')).toBe(false);
    }
  });

  it('counts a model once when it was timed on two devices', () => {
    const one = {
      model_id: 'model_x4',
      device_type: 'mps',
      precision: 'float16',
      unit: 'out_mp' as const,
      seconds: 1,
      cv_percent: 2,
    };
    const sub = {
      ...submission(),
      schema_version: 2 as const,
      model_speeds: [one, { ...one, device_type: 'coreml' }],
    };
    expect(submissionLines(sub).find((line) => line.label === 'Model speeds')?.value).toMatch(
      /^1 model:/,
    );
  });

  it('shows the values verbatim, one line per group', () => {
    const lines = submissionLines(submission());
    const by = Object.fromEntries(lines.map((line) => [line.label, line.value]));
    expect(by.Processor).toBe('Apple M3 Pro, 12 cores');
    expect(by.Graphics).toContain('Apple M3 Pro GPU');
    expect(by.Graphics).toContain('MLX');
    expect(by.Graphics).toContain('shared memory');
    expect(by.NPU).toContain('Apple Neural Engine');
    expect(by.Memory).toContain('36 GB');
    expect(by.System).toBe('macOS, arm64');
    expect(by.LocalSR).toContain('0.8.0');
    expect(by.LocalSR).toContain('benchmark v3');
    expect(by.LocalSR).toContain('full test');
    expect(by.Scores).toBe('Overall 1,840 · CPU 910 · GPU 1,790 · NPU 1,620');
    expect(by.Timings).toContain('2 tests');
    expect(by.Run).toContain('3 min 12 s');
    expect(by.Run).toContain('steady');
    expect(by.Run).toContain('thermal state nominal');
    expect(by['Listed as']).toContain('Apple M3 Pro');
  });

  it('reads none for a missing device and names a quick or unsteady run', () => {
    const sub = submission({
      suite_tier: 'quick',
      hardware: { ...submission().hardware, gpu: null, npu: null },
      scores: { overall: 1200, cpu: 1200, gpu: null, npu: null },
      integrity: {
        stable: false,
        max_cv_percent: 9.1,
        min_psnr_db: null,
        thermal_state: 'serious',
        elapsed_seconds: 59,
      },
    });
    const by = Object.fromEntries(submissionLines(sub).map((line) => [line.label, line.value]));
    expect(by.Graphics).toBe('none');
    expect(by.NPU).toBe('none');
    expect(by.LocalSR).toContain('quick test');
    expect(by.Scores).toBe('Overall 1,200 · CPU 1,200 · GPU none · NPU none');
    expect(by.Run).toContain('not steady');
    expect(by.Run).toContain('serious');
  });

  it('shows renamed devices exactly as the system reports them', () => {
    const sub = submission();
    sub.hardware.cpu.name = 'Kitchen-PC <b>9</b>';
    const line = submissionLines(sub).find((l) => l.label === 'Processor')!;
    expect(line.value).toContain('Kitchen-PC <b>9</b>');
  });
});

describe('failures are codes, never the raw error', () => {
  it('reads the code of a host failure and falls back to unreachable', () => {
    expect(leaderboardFailure({ code: 'busy' })).toEqual({ code: 'busy' });
    expect(leaderboardFailure({ code: 'refused', detail: 'Rejected: x' })).toEqual({
      code: 'refused',
      detail: 'Rejected: x',
    });
    expect(leaderboardFailure('error sending request for url (https://x)')).toEqual({
      code: 'unreachable',
    });
    expect(leaderboardFailure(new Error('boom'))).toEqual({ code: 'unreachable' });
    expect(leaderboardFailure({ code: 'bogus' })).toEqual({ code: 'unreachable' });
  });

  it('has the spec sentence for each code', () => {
    expect(fetchFailureText('unreachable')).toBe(
      'Could not reach the leaderboard. Check your connection.',
    );
    expect(fetchFailureText('refused')).toBe('The leaderboard is not available right now.');
    expect(fetchFailureText('busy')).toBe('The leaderboard is not available right now.');
    expect(fetchFailureText('not_configured')).toBe('This build has no leaderboard.');
    expect(submitFailureText('unreachable')).toBe(
      'Could not confirm whether the result was shared.',
    );
    expect(submitFailureText('refused')).toBe('The leaderboard did not accept this result.');
    expect(submitFailureText('busy')).toBe('The leaderboard is busy. Try again later.');
  });
});

describe('the question waits for the Benchmark panel', () => {
  beforeEach(() => {
    forgetBenchmarkAsks();
    trackBenchmarkRun(false, 0);
  });

  it('announces a run that finished in this session, once', () => {
    trackBenchmarkRun(false, 100);
    expect(get(finishedBenchmarkRun)).toBeNull();
    trackBenchmarkRun(true, 100);
    trackBenchmarkRun(true, 100);
    expect(get(finishedBenchmarkRun)).toBeNull();
    // the result lands a tick after the run stops
    trackBenchmarkRun(false, 100);
    expect(get(finishedBenchmarkRun)).toBeNull();
    trackBenchmarkRun(false, 200);
    expect(get(finishedBenchmarkRun)).toBe(200);
  });

  it('a result already there when the app starts is never announced', () => {
    trackBenchmarkRun(false, 100);
    trackBenchmarkRun(false, 100);
    expect(get(finishedBenchmarkRun)).toBeNull();
  });

  it('remembers that a run was asked, for this session only', () => {
    expect(wasBenchmarkAsked(200)).toBe(false);
    markBenchmarkAsked(200);
    expect(wasBenchmarkAsked(200)).toBe(true);
    forgetBenchmarkAsks();
    expect(wasBenchmarkAsked(200)).toBe(false);
  });
});

describe('sharing details match the public result', () => {
  it('shows the server hardware label derived from the submitted fields', () => {
    const sub = submission();
    const by = Object.fromEntries(submissionLines(sub).map((line) => [line.label, line.value]));
    expect(by['Listed as']).toBe(
      'Apple M3 Pro · Apple M3 Pro GPU · Apple Neural Engine · 36 GB Unified · macOS',
    );
    expect(by['Submitted description']).toBe(sub.hardware_combo);
  });

  it('describes null picture match, shared video memory and thermal state accurately', () => {
    const sub = submission();
    sub.integrity.min_psnr_db = null;
    sub.integrity.thermal_state = 'unknown';
    sub.hardware.gpu!.vram_gb = 16;
    const by = Object.fromEntries(submissionLines(sub).map((line) => [line.label, line.value]));
    expect(by.Run).toContain('picture match: no dB value');
    expect(by.Run).toContain('thermal state unknown');
    expect(by.Graphics).toContain('16 GB video memory');
    expect(by.Graphics).toContain('shared memory');
  });

  it('does not claim a timed out submission was never sent', () => {
    expect(submitFailureText('unreachable')).toBe(
      'Could not confirm whether the result was shared.',
    );
  });

  it('notes when the submission joins an existing hardware group with a different canonical spelling', () => {
    const sub = submission({
      hardware: {
        cpu: { name: 'LABEL-TARGET-M9', physical_cores: 12, logical_cores: 12, avx2: false },
        gpu: {
          name: 'LABEL-TARGET-M9 GPU',
          backend: 'Metal',
          vram_gb: null,
          unified_memory: true,
        },
        npu: null,
        ram_gb: 36,
        unified_memory: true,
        os: 'macOS',
        arch: 'arm64',
      },
    });
    const canonical = 'Label Target M9 · Label Target M9 · 36 GB Unified · macOS';
    const board: LeaderboardEntry[] = [
      {
        id: 'comm-1',
        key: 'board:0',
        combo: canonical,
        cpu: 'Label Target M9',
        gpu: 'Label Target M9',
        gpuBackend: 'Metal',
        npu: null,
        ramGb: 36,
        unifiedMemory: true,
        os: 'macOS',
        overall: 1800,
        gpuScore: 1750,
        cpuScore: 900,
        npuScore: null,
        runs: 2,
        suiteTier: 'standard',
        benchmarkVersion: 'localsr-benchmark-v3',
      },
    ];
    const joined = Object.fromEntries(
      submissionLines(sub, board).map((line) => [line.label, line.value]),
    );
    expect(joined['Listed as']).toContain(canonical);
    expect(joined['Listed as']).toContain('joins existing hardware row');

    // Exact same spelling needs no extra note.
    const exactSub = submission();
    const exactCombo =
      'Apple M3 Pro · Apple M3 Pro GPU · Apple Neural Engine · 36 GB Unified · macOS';
    const exactBoard: LeaderboardEntry[] = [
      {
        ...board[0],
        combo: exactCombo,
        cpu: 'Apple M3 Pro',
        gpu: 'Apple M3 Pro GPU',
        npu: 'Apple Neural Engine',
      },
    ];
    const exact = Object.fromEntries(
      submissionLines(exactSub, exactBoard).map((line) => [line.label, line.value]),
    );
    expect(exact['Listed as']).toBe(exactCombo);
  });
});
