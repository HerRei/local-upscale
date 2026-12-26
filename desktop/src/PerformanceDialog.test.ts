// @vitest-environment jsdom
import { render } from '@testing-library/svelte';
import { beforeEach, describe, expect, it } from 'vitest';
import PerformanceDialog from './PerformanceDialog.svelte';
import { demoSnapshot } from './lib/demo';
import { setLocalePreference } from './lib/i18n';
import type { AppSnapshot, BenchmarkResult } from './lib/types';

function makeBaseSnapshot(withV4Engine = false): AppSnapshot {
  const snap = demoSnapshot();
  snap.capabilities.devices = [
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
  ];
  snap.capabilities.system_ram_total = 16 * 1024 ** 3;
  if (withV4Engine) {
    snap.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'fixture',
      engine_version: '0.8.0',
      features: ['benchmark_v4'],
      model_formats: [],
      video_engines: [],
    } as unknown as AppSnapshot['engine'];
  }
  return snap;
}

function makeV4Result(withTopLevelMeta = true): BenchmarkResult {
  const row = (
    preset: string,
    device: string,
    deviceType: string,
    deviceName: string,
    seconds: number,
    partScore: number,
    psnr: number | null,
    recommended = false,
  ) => ({
    device,
    device_type: deviceType,
    device_name: deviceName,
    device_slot: 0,
    preset,
    model_id: {
      quick: 'bench_v4_pulse_64x8',
      best: 'bench_v4_realplksr_64x28',
      cleanup: 'bench_v4_cleanup',
    }[preset],
    model_name: {
      quick: 'PULSE 64×8',
      best: 'RealPLKSR 64×28',
      cleanup: 'sharpen + de-halo',
    }[preset],
    thermal_state: 'nominal',
    warmup_iterations: 2,
    stable: true,
    cv_percent: 1.4,
    score: 1,
    seconds_per_input_mp: seconds,
    part_score: partScore,
    matched_cpu: true,
    psnr_db: psnr,
    status: 'ok',
    status_note: null,
    recommended,
    scenes: [],
  });

  return {
    workload_version: 'localsr-benchmark-v4',
    workload_check: 'ok',
    spec_digest: '2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13',
    completed_at_unix: 1796430000,
    stable: true,
    cv_percent: 1.5,
    thermal_state: 'nominal',
    total_elapsed_seconds: 62.4,
    result_elapsed_seconds: 62.4,
    cpu_threads: { physical_cores: 10, logical_cores: 10, recommended_threads: 8, tested: false },
    benchmarked_models: [],
    device_results: [
      row('quick', 'cpu', 'cpu', 'Apple M1 Pro', 0.7182, 500, null),
      row('quick', 'mps', 'mps', 'Apple M1 Pro', 0.3591, 1000, 58.1, true),
      row('quick', 'neural-engine', 'coreml', 'Apple Neural Engine', 0.3291, 1091, 53.2),
      row('best', 'cpu', 'cpu', 'Apple M1 Pro', 15.41, 500, null),
      row('best', 'mps', 'mps', 'Apple M1 Pro', 7.063, 1091, 99.1, true),
      row('cleanup', 'cpu', 'cpu', 'Apple M1 Pro', 0.04376, 1091, null),
    ],
    // v4 results carry v1 compatibility fields (benchmark_v4.with_v1_fields).
    score: 1091,
    median_inference_ms: 12.5,
    p95_inference_ms: 13.1,
    end_to_end_fps: 80,
    processed_megapixels_per_second: 2.1,
    device: 'mps',
    model_id: 'bench_v4_pulse_64x8',
    model_name: 'PULSE 64×8',
    scale: 4,
    ...(withTopLevelMeta
      ? {
          scores: { overall: 1091, cpu: 562, gpu: 1045, npu: 1091 },
          recommended_device: 'mps',
          recommended_device_name: 'Apple M1 Pro',
          recommended_device_seconds_per_input_mp: 1.59,
          recommended_cpu_threads: 8,
        }
      : {}),
  } as unknown as BenchmarkResult;
}

function dialogProps(snap: AppSnapshot, running = false) {
  return {
    snapshot: snap,
    settings: snap.settings,
    cancelling: false,
    downloadMap: new Map(),
    activeDevice: snap.capabilities.devices[0],
    shownEta: { job: null },
    crashReports: [],
    benchmarkScores: snap.latest_benchmark?.device_results ?? [],
    benchmarkSetup: 'idle' as const,
    benchmarkDownloadId: '',
    benchmarkError: '',
    benchmarkRemovalMessage: '',
    benchmarkAddedModels: [],
    benchmarkDownloadView: {
      missing: [],
      installed: [],
      added: [],
      downloading: '',
      progress: 0,
      removalBusy: false,
      removalMessage: '',
      onShortRun: () => {},
      onCancelDownload: () => {},
      onRemove: () => {},
      onKeep: () => {},
    },
    benchmarkInstalledPresets: [],
    benchmarkMissingPresets: [],
    benchmarkPresetModels: [],
    benchmarkRunning: running,
    benchmarkStartBlockReason: '',
    closeModal: () => {},
    openSettings: () => {},
    cancelWork: () => {},
    setBenchmarkAdded: () => {},
    reviewCrash: () => {},
    removeAllCrashes: () => {},
    runBenchmark: () => {},
    cancelBenchmarkDownload: () => {},
    removeBenchmarkModels: () => {},
    copyBenchmark: () => {},
    exportBenchmark: () => {},
  };
}

beforeEach(() => {
  setLocalePreference('en');
});

describe('PerformanceDialog', () => {
  it('renders a v4 result as Benchmark v4 rather than an older v1 benchmark', () => {
    const snap = makeBaseSnapshot(true);
    snap.latest_benchmark = makeV4Result(true);
    const view = render(PerformanceDialog, dialogProps(snap));
    const text = view.container.textContent ?? '';

    expect(text).toContain('Benchmark v4');
    expect(text).not.toContain('Benchmark v3');
    expect(text).not.toContain('Older v1 benchmark');
    expect(text).not.toContain('This is an older v1 result');
    expect(text).not.toContain('downloaded Quick and Best Quality preset models');
    expect(text).toContain('1,091');
    expect(text).toContain('Apple M1 Pro');
    expect(text).toContain('PULSE 64×8');
    expect(text).toContain('RealPLKSR 64×28');
    expect(text).toContain('sharpen + de-halo');
  });

  it('recognises a minimal v4 result even when engine features and top-level recommendation are absent', () => {
    const snap = makeBaseSnapshot(false);
    snap.latest_benchmark = makeV4Result(false);
    const view = render(PerformanceDialog, dialogProps(snap));
    const text = view.container.textContent ?? '';

    expect(text).toContain('Benchmark v4');
    expect(text).not.toContain('Older v1 benchmark');
    expect(text).not.toContain('This is an older v1 result');
    expect(text).not.toContain('No verified device');
    expect(text).toContain('Apple M1 Pro');
  });

  it('uses v4 eyebrow, intro, empty copy and running scope when the engine supports benchmark_v4', () => {
    const snap = makeBaseSnapshot(true);
    const emptyView = render(PerformanceDialog, dialogProps(snap, false));
    const emptyText = emptyView.container.textContent ?? '';
    expect(emptyText).toContain('Benchmark v4');
    expect(emptyText).not.toContain('Benchmark v3');
    expect(emptyText).not.toContain('v3 benchmark');
    expect(emptyText).not.toContain('downloaded Quick and Best Quality preset models');
    emptyView.unmount();

    const runningView = render(PerformanceDialog, dialogProps(snap, true));
    const runningText = runningView.container.textContent ?? '';
    expect(runningText).not.toContain('Preset models');
    expect(runningText).toContain('Workloads');
    expect(runningText).toContain('no downloads');
    runningView.unmount();
  });

  it('keeps v3, v2 and v1 handling intact', () => {
    const v3Snap = makeBaseSnapshot(false);
    v3Snap.latest_benchmark = {
      workload_version: 'localsr-benchmark-v3',
      recommended_device: 'mps',
      recommended_device_name: 'Apple M1 Pro',
      recommended_device_seconds_per_input_mp: 0.48,
      recommended_cpu_threads: 8,
      scale: 4,
      stable: true,
      cv_percent: 1.5,
      total_elapsed_seconds: 62.4,
      benchmarked_models: [
        {
          preset: 'quick',
          preset_label: 'Quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Quick ×4',
          scale: 4,
          recommended_device: 'mps',
          recommended_device_name: 'Apple M1 Pro',
          recommended_seconds_per_input_mp: 0.48,
        },
      ],
      device_results: [
        {
          device: 'mps',
          device_type: 'mps',
          device_name: 'Apple M1 Pro',
          preset: 'quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Quick ×4',
          thermal_state: 'nominal',
          warmup_iterations: 2,
          stable: true,
          cv_percent: 1.4,
          score: 33.3,
          seconds_per_input_mp: 0.48,
          matched_cpu: true,
          psnr_db: 58.1,
          status: 'ok',
          status_note: null,
          recommended: true,
          scenes: [],
        },
      ],
    } as unknown as BenchmarkResult;
    const v3View = render(PerformanceDialog, dialogProps(v3Snap));
    expect(v3View.container.textContent).toContain('Benchmark v3');
    expect(v3View.container.textContent).toContain('LocalSR Quick ×4');
    expect(v3View.container.textContent).not.toContain('Older v1 benchmark');
    v3View.unmount();

    const v2Snap = makeBaseSnapshot(false);
    v2Snap.latest_benchmark = {
      workload_version: 'localsr-benchmark-v2',
      stable: true,
      cv_percent: 2.1,
      system_score: 12.34,
      total_elapsed_seconds: 40,
      device_results: [],
    } as unknown as BenchmarkResult;
    const v2View = render(PerformanceDialog, dialogProps(v2Snap));
    expect(v2View.container.textContent).toContain('Older v2 benchmark');
    v2View.unmount();

    const v1Snap = makeBaseSnapshot(false);
    v1Snap.latest_benchmark = {
      workload_version: 'localsr-benchmark-v1',
      score: 42.5,
      median_inference_ms: 12.3,
      p95_inference_ms: 15.6,
      end_to_end_fps: 8.5,
      processed_megapixels_per_second: 4.123,
      device: 'mps',
      model_name: 'SPAN ×4',
      peak_memory_bytes: 0,
    } as unknown as BenchmarkResult;
    const v1View = render(PerformanceDialog, dialogProps(v1Snap));
    expect(v1View.container.textContent).toContain('Older v1 benchmark');
    expect(v1View.container.textContent).toContain('Legacy score');
    v1View.unmount();
  });
});
