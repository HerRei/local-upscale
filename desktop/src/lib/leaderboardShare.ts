import { writable } from 'svelte/store';
import { formatNumber } from './i18n/format';
import {
  normalizeHardwareKey,
  type LeaderboardEntry,
  type LeaderboardSubmission,
} from './benchmarkScore';

/** One line of "What is sent": a label, the values as they are sent, and the fields it covers. */
export interface ShareLine {
  label: string;
  value: string;
  /** Dotted paths of the leaf fields of the submission that this line shows. */
  fields: string[];
}

const number = (value: number) => formatNumber(value);

function duration(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(whole / 60);
  const rest = whole % 60;
  return minutes > 0 ? `${minutes} min ${rest} s` : `${rest} s`;
}

/**
 * The readable list of 4.3, built from the object that is sent. Every leaf field of the
 * submission belongs to one line (`submissionLeafPaths` and the test of this file keep it so),
 * and device names stand exactly as the system reported them.
 */
export function submissionLines(
  sub: LeaderboardSubmission,
  communityEntries: readonly LeaderboardEntry[] = [],
): ShareLine[] {
  const { cpu, gpu, npu } = sub.hardware;
  const modelCount = new Set((sub.model_speeds ?? []).map((row) => row.model_id)).size;
  const tier = sub.suite_tier === 'quick' ? 'quick test' : 'full test';
  const version = sub.benchmark_version.replace(/^localsr-benchmark-/, 'benchmark ');
  const scoreOf = (value: number | null) => (value === null ? 'none' : number(value));
  const heat = `thermal state ${sub.integrity.thermal_state}`;
  const hw = sub.hardware;
  const boardLabel = [
    cpu.name,
    ...(gpu
      ? [`${gpu.name}${gpu.vram_gb && !gpu.unified_memory ? ` (${gpu.vram_gb} GB)` : ''}`]
      : []),
    ...(npu ? [npu.name] : []),
    ...(hw.ram_gb ? [`${hw.ram_gb} GB ${hw.unified_memory ? 'Unified' : 'RAM'}`] : []),
    hw.os,
  ].join(' · ');
  const boardLabelChars = Array.from(boardLabel);
  const shownLabel =
    boardLabelChars.length <= 140
      ? boardLabel
      : `${boardLabelChars.slice(0, 139).join('').trimEnd()}…`;
  const subKey = normalizeHardwareKey({
    cpu: cpu.name,
    gpu: gpu?.name ?? null,
    npu: npu?.name ?? null,
    ramGb: hw.ram_gb,
    unifiedMemory: hw.unified_memory,
    os: hw.os,
    suiteTier: sub.suite_tier,
    benchmarkVersion: sub.benchmark_version,
  });
  const matchedGroup = communityEntries.find((entry) => normalizeHardwareKey(entry) === subKey);
  const listedAs =
    matchedGroup && matchedGroup.combo && matchedGroup.combo !== shownLabel
      ? `${matchedGroup.combo} (joins existing hardware row)`
      : shownLabel;
  const match =
    sub.integrity.min_psnr_db === null
      ? 'picture match: no dB value'
      : `picture match from ${sub.integrity.min_psnr_db} dB`;
  return [
    {
      label: 'Processor',
      value: [
        `${cpu.name}, ${cpu.physical_cores} cores`,
        ...(cpu.logical_cores !== cpu.physical_cores ? [`${cpu.logical_cores} threads`] : []),
        ...(cpu.avx2 ? ['AVX2'] : []),
      ].join(', '),
      fields: [
        'hardware.cpu.name',
        'hardware.cpu.physical_cores',
        'hardware.cpu.logical_cores',
        'hardware.cpu.avx2',
      ],
    },
    {
      label: 'Graphics',
      value: gpu
        ? [
            gpu.name,
            gpu.backend,
            ...(gpu.unified_memory ? ['shared memory'] : []),
            gpu.vram_gb !== null ? `${gpu.vram_gb} GB video memory` : 'video memory not named',
          ].join(', ')
        : 'none',
      fields: gpu
        ? [
            'hardware.gpu.name',
            'hardware.gpu.backend',
            'hardware.gpu.vram_gb',
            'hardware.gpu.unified_memory',
          ]
        : ['hardware.gpu'],
    },
    {
      label: 'NPU',
      value: npu ? [npu.name, npu.backend].join(', ') : 'none',
      fields: npu ? ['hardware.npu.name', 'hardware.npu.backend'] : ['hardware.npu'],
    },
    {
      label: 'Memory',
      value: `${sub.hardware.ram_gb} GB${sub.hardware.unified_memory ? ', shared with the graphics' : ''}`,
      fields: ['hardware.ram_gb', 'hardware.unified_memory'],
    },
    {
      label: 'System',
      value: [sub.hardware.os, sub.hardware.arch].filter(Boolean).join(', '),
      fields: ['hardware.os', 'hardware.arch'],
    },
    {
      label: 'LocalSR',
      value: `${sub.app_version}, ${version}, ${tier}, format ${sub.schema_version}`,
      fields: ['app_version', 'benchmark_version', 'suite_tier', 'schema_version'],
    },
    {
      label: 'Scores',
      value: `Overall ${number(sub.scores.overall)} · CPU ${scoreOf(sub.scores.cpu)} · GPU ${scoreOf(sub.scores.gpu)} · NPU ${scoreOf(sub.scores.npu)}`,
      fields: ['scores.overall', 'scores.cpu', 'scores.gpu', 'scores.npu'],
    },
    {
      label: 'Timings',
      value: `${sub.workloads.length} ${sub.workloads.length === 1 ? 'test' : 'tests'}: preset, model, device, score, seconds per megapixel, picture match, variation`,
      fields: [
        'workloads[].preset',
        'workloads[].model_id',
        'workloads[].device_type',
        'workloads[].score',
        'workloads[].seconds_per_input_mp',
        'workloads[].psnr_db',
        'workloads[].cv_percent',
      ],
    },
    ...(sub.schema_version === 2
      ? [
          {
            label: 'Model speeds',
            value: sub.model_speeds?.length
              ? `${modelCount} ${modelCount === 1 ? 'model' : 'models'}: model, device, precision, seconds per output megapixel, per run or per 1024 px tile, variation`
              : 'none',
            fields: sub.model_speeds?.length
              ? [
                  'model_speeds[].model_id',
                  'model_speeds[].device_type',
                  'model_speeds[].precision',
                  'model_speeds[].unit',
                  'model_speeds[].seconds',
                  'model_speeds[].cv_percent',
                ]
              : ['model_speeds'],
          },
        ]
      : []),
    {
      label: 'Run',
      value: `took ${duration(sub.integrity.elapsed_seconds)}, ${sub.integrity.stable ? 'steady' : 'not steady'}, ${heat}, variation up to ${sub.integrity.max_cv_percent}%, ${match}`,
      fields: [
        'integrity.elapsed_seconds',
        'integrity.stable',
        'integrity.thermal_state',
        'integrity.max_cv_percent',
        'integrity.min_psnr_db',
      ],
    },
    {
      label: 'Listed as',
      value: listedAs,
      fields: [],
    },
    {
      label: 'Submitted description',
      value: sub.hardware_combo,
      fields: ['hardware_combo'],
    },
  ];
}

/** Every leaf of the submission as a dotted path (`workloads[].psnr_db`); a null object is a leaf. */
export function submissionLeafPaths(sub: unknown): string[] {
  const paths = new Set<string>();
  const walk = (value: unknown, path: string): void => {
    if (Array.isArray(value)) {
      if (value.length === 0) paths.add(path);
      for (const item of value) walk(item, `${path}[]`);
    } else if (value !== null && typeof value === 'object') {
      for (const [key, item] of Object.entries(value)) walk(item, path ? `${path}.${key}` : key);
    } else {
      paths.add(path);
    }
  };
  walk(sub, '');
  return [...paths];
}

export type LeaderboardErrorCode = 'unreachable' | 'refused' | 'busy' | 'not_configured';
export interface LeaderboardFailure {
  code: LeaderboardErrorCode;
  /** The server's own plain-text reason for a refusal. */
  detail?: string;
}

const CODES: readonly string[] = ['unreachable', 'refused', 'busy', 'not_configured'];

/** The coded failure of a host call (C29). Anything else is read as unreachable, never shown. */
export function leaderboardFailure(error: unknown): LeaderboardFailure {
  if (error && typeof error === 'object' && 'code' in error) {
    const { code, detail } = error as { code: unknown; detail?: unknown };
    if (typeof code === 'string' && CODES.includes(code)) {
      return typeof detail === 'string' && detail
        ? { code: code as LeaderboardErrorCode, detail }
        : { code: code as LeaderboardErrorCode };
    }
  }
  return { code: 'unreachable' };
}

export function fetchFailureText(code: LeaderboardErrorCode): string {
  if (code === 'unreachable') return 'Could not reach the leaderboard. Check your connection.';
  if (code === 'not_configured') return 'This build has no leaderboard.';
  return 'The leaderboard is not available right now.';
}

export function submitFailureText(code: LeaderboardErrorCode): string {
  if (code === 'refused') return 'The leaderboard did not accept this result.';
  if (code === 'busy') return 'The leaderboard is busy. Try again later.';
  if (code === 'not_configured') return 'This build has no leaderboard.';
  return 'Could not confirm whether the result was shared.';
}

// The question of 4.3 comes once per finished run and only while the Benchmark panel is open.
// The window tells this module when a run ends; the panel asks it when it is on screen. Nothing
// here is stored: a restart forgets which runs were asked, and asks nothing about old results.

/** The `completed_at_unix` of a run that finished in this session and has not been asked yet. */
export const finishedBenchmarkRun = writable<number | null>(null);

const asked = new Set<number>();
let sawRunning = false;
let atStart = 0;

export function trackBenchmarkRun(running: boolean, completedAt: number): void {
  if (running) {
    if (!sawRunning) atStart = completedAt;
    sawRunning = true;
    return;
  }
  if (sawRunning && completedAt > 0 && completedAt !== atStart) {
    sawRunning = false;
    finishedBenchmarkRun.set(completedAt);
  }
}

export function wasBenchmarkAsked(completedAt: number): boolean {
  return asked.has(completedAt);
}

export function markBenchmarkAsked(completedAt: number): void {
  asked.add(completedAt);
  finishedBenchmarkRun.update((value) => (value === completedAt ? null : value));
}

/** For tests: forget every run this session asked about. */
export function forgetBenchmarkAsks(): void {
  asked.clear();
  sawRunning = false;
  atStart = 0;
  finishedBenchmarkRun.set(null);
}
