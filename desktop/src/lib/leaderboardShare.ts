import { writable } from 'svelte/store';
import { formatNumber, translate, type Translator } from './i18n';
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
const plainNumber = (value: number) => formatNumber(value, { useGrouping: false });

function duration(seconds: number, tr: Translator): string {
  const whole = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(whole / 60);
  const rest = whole % 60;
  return minutes > 0
    ? tr('benchmark.share.durationMinutesSeconds', {
        minutes: plainNumber(minutes),
        seconds: plainNumber(rest),
      })
    : tr('benchmark.share.durationSeconds', { seconds: plainNumber(rest) });
}

/**
 * The readable list of 4.3, built from the object that is sent. Every leaf field of the
 * submission belongs to one line (`submissionLeafPaths` and the test of this file keep it so),
 * and device names stand exactly as the system reported them.
 */
export function submissionLines(
  sub: LeaderboardSubmission,
  communityEntries: readonly LeaderboardEntry[] = [],
  tr: Translator = translate,
): ShareLine[] {
  const { cpu, gpu, npu } = sub.hardware;
  const modelCount = new Set((sub.model_speeds ?? []).map((row) => row.model_id)).size;
  const archCount = new Set((sub.arch_speeds ?? []).map((row) => row.profile_id)).size;
  const tier =
    sub.suite_tier === 'quick' ? tr('benchmark.share.tierQuick') : tr('benchmark.share.tierFull');
  const version = sub.benchmark_version.startsWith('localsr-benchmark-')
    ? tr('benchmark.share.benchmarkVersion', {
        version: sub.benchmark_version.slice('localsr-benchmark-'.length),
      })
    : sub.benchmark_version;
  const none = tr('benchmark.share.none');
  const scoreOf = (value: number | null) => (value === null ? none : number(value));
  const heat = tr('benchmark.share.thermalState', { state: sub.integrity.thermal_state });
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
    gpuBackend: gpu?.backend ?? null,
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
      ? tr('benchmark.share.joinsHardwareRow', { label: matchedGroup.combo })
      : shownLabel;
  const match =
    sub.integrity.min_psnr_db === null
      ? tr('benchmark.share.pictureMatchNone')
      : tr('benchmark.share.pictureMatchDb', { db: plainNumber(sub.integrity.min_psnr_db) });
  return [
    {
      label: tr('benchmark.share.field.processor'),
      value: [
        tr('benchmark.share.cpuCores', {
          name: cpu.name,
          count: cpu.physical_cores,
          formatted: plainNumber(cpu.physical_cores),
        }),
        ...(cpu.logical_cores !== cpu.physical_cores
          ? [
              tr('benchmark.share.cpuThreads', {
                count: cpu.logical_cores,
                formatted: plainNumber(cpu.logical_cores),
              }),
            ]
          : []),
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
      label: tr('benchmark.share.field.graphics'),
      value: gpu
        ? [
            gpu.name,
            gpu.backend,
            ...(gpu.unified_memory ? [tr('benchmark.share.sharedMemory')] : []),
            gpu.vram_gb !== null
              ? tr('benchmark.share.videoMemory', { gb: plainNumber(gpu.vram_gb) })
              : tr('benchmark.share.videoMemoryNotNamed'),
          ].join(', ')
        : none,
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
      value: npu ? [npu.name, npu.backend].join(', ') : none,
      fields: npu ? ['hardware.npu.name', 'hardware.npu.backend'] : ['hardware.npu'],
    },
    {
      label: tr('benchmark.share.field.memory'),
      value: sub.hardware.unified_memory
        ? tr('benchmark.share.memoryShared', { gb: plainNumber(sub.hardware.ram_gb) })
        : tr('benchmark.share.memory', { gb: plainNumber(sub.hardware.ram_gb) }),
      fields: ['hardware.ram_gb', 'hardware.unified_memory'],
    },
    {
      label: tr('benchmark.share.field.system'),
      value: [sub.hardware.os, sub.hardware.arch].filter(Boolean).join(', '),
      fields: ['hardware.os', 'hardware.arch'],
    },
    {
      label: 'LocalSR',
      value: tr('benchmark.share.appInfo', {
        appVersion: sub.app_version,
        benchmarkVersion: version,
        tier,
        schemaVersion: plainNumber(sub.schema_version),
      }),
      fields: ['app_version', 'benchmark_version', 'suite_tier', 'schema_version'],
    },
    {
      label: tr('benchmark.share.field.scores'),
      value: tr('benchmark.share.scoresSummary', {
        overall: number(sub.scores.overall),
        cpu: scoreOf(sub.scores.cpu),
        gpu: scoreOf(sub.scores.gpu),
        npu: scoreOf(sub.scores.npu),
      }),
      fields: ['scores.overall', 'scores.cpu', 'scores.gpu', 'scores.npu'],
    },
    {
      label: tr('benchmark.share.field.timings'),
      value: tr('benchmark.share.timingsSummary', {
        count: sub.workloads.length,
        formatted: plainNumber(sub.workloads.length),
      }),
      fields: [
        'workloads[].preset',
        'workloads[].model_id',
        'workloads[].device_type',
        ...(sub.schema_version === 3 ? ['workloads[].device_slot'] : []),
        'workloads[].score',
        'workloads[].seconds_per_input_mp',
        'workloads[].psnr_db',
        'workloads[].cv_percent',
      ],
    },
    ...(sub.schema_version === 2
      ? [
          {
            label: tr('benchmark.share.field.modelSpeeds'),
            value: sub.model_speeds?.length
              ? tr('benchmark.share.modelSpeedsSummary', {
                  count: modelCount,
                  formatted: plainNumber(modelCount),
                })
              : none,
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
    ...(sub.schema_version === 3
      ? [
          {
            label: tr('benchmark.share.field.archSpeeds'),
            value: sub.arch_speeds?.length
              ? tr('benchmark.share.archSpeedsSummary', {
                  count: archCount,
                  formatted: plainNumber(archCount),
                })
              : none,
            fields: [
              'sweep_revision',
              ...(sub.arch_speeds?.length
                ? [
                    'arch_speeds[].profile_id',
                    'arch_speeds[].device_type',
                    'arch_speeds[].precision',
                    'arch_speeds[].unit',
                    'arch_speeds[].seconds',
                    'arch_speeds[].cv_percent',
                  ]
                : ['arch_speeds']),
            ],
          },
        ]
      : []),
    {
      label: tr('benchmark.share.field.run'),
      value: tr('benchmark.share.runSummary', {
        duration: duration(sub.integrity.elapsed_seconds, tr),
        stability: tr(
          sub.integrity.stable ? 'benchmark.share.steady' : 'benchmark.share.notSteady',
        ),
        heat,
        cv: plainNumber(sub.integrity.max_cv_percent),
        match,
      }),
      fields: [
        'integrity.elapsed_seconds',
        'integrity.stable',
        'integrity.thermal_state',
        'integrity.max_cv_percent',
        'integrity.min_psnr_db',
        ...(sub.schema_version === 3 ? ['integrity.workload_check', 'spec_digest'] : []),
      ],
    },
    {
      label: tr('benchmark.share.field.listedAs'),
      value: listedAs,
      fields: [],
    },
    {
      label: tr('benchmark.share.field.submittedDescription'),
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

export function fetchFailureText(code: LeaderboardErrorCode, tr: Translator = translate): string {
  if (code === 'unreachable') return tr('benchmark.leaderboard.error.unreachable');
  if (code === 'not_configured') return tr('benchmark.leaderboard.error.notConfigured');
  return tr('benchmark.leaderboard.error.unavailable');
}

export function submitFailureText(code: LeaderboardErrorCode, tr: Translator = translate): string {
  if (code === 'refused') return tr('benchmark.share.error.refused');
  if (code === 'busy') return tr('benchmark.share.error.busy');
  if (code === 'not_configured') return tr('benchmark.leaderboard.error.notConfigured');
  return tr('benchmark.share.error.unconfirmed');
}

// The question of 4.3 comes once per finished run and only while the Benchmark panel is open.
// The window tells this module when a run ends; the panel asks it when it is on screen. Nothing
// here is stored: a restart forgets which runs were asked, and asks nothing about old results.

export const UPLOADED_BENCHMARK_STORAGE_KEY = 'localsr.benchmark.uploaded.v1';

export function readUploadedBenchmarkCompletedAt(): number | null {
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(UPLOADED_BENCHMARK_STORAGE_KEY);
  } catch (err) {
    if (err instanceof Error) raw = null;
  }
  if (!raw) return null;
  let parsed: { completedAtUnix?: unknown };
  try {
    parsed = JSON.parse(raw) as { completedAtUnix?: unknown };
  } catch (err) {
    if (err instanceof SyntaxError) return null;
    throw err;
  }
  return typeof parsed?.completedAtUnix === 'number' && parsed.completedAtUnix > 0
    ? parsed.completedAtUnix
    : null;
}

/** The `completed_at_unix` of a run that finished in this session and has not been asked yet. */
export const finishedBenchmarkRun = writable<number | null>(null);

/** Explicit click on "Share score…" in the bottom status bar for a finished run. */
export const requestedBenchmarkShare = writable<number | null>(null);

/** Bumped whenever a benchmark upload record is persisted to localStorage. */
export const persistedBenchmarkUploadRevision = writable<number>(0);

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

export function requestBenchmarkShare(completedAt: number): void {
  if (completedAt > 0) requestedBenchmarkShare.set(completedAt);
}

export function notifyBenchmarkUploaded(): void {
  persistedBenchmarkUploadRevision.update((n) => n + 1);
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
  requestedBenchmarkShare.set(null);
}
