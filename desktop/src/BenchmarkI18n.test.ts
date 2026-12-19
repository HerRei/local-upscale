// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import BenchmarkPanel from './BenchmarkPanel.svelte';
import BenchmarkStudio from './BenchmarkStudio.svelte';
import PerformanceDialog from './PerformanceDialog.svelte';
import { benchmarkOneMpExample, benchmarkSceneLabel } from './lib/benchmark';
import {
  buildLeaderboardSubmission,
  computePlacement,
  formatEntryHardware,
  formatPlainBenchmarkSummary,
  parseCommunityEntries,
  summarizeBenchmark,
} from './lib/benchmarkScore';
import { demoSnapshot } from './lib/demo';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import serverAnswer from './lib/leaderboard-server-answer.json';
import {
  fetchFailureText,
  forgetBenchmarkAsks,
  submissionLines,
  submitFailureText,
} from './lib/leaderboardShare';
import type { AppSnapshot, BenchmarkResult } from './lib/types';

function makeSnapshot(withBenchmark = true): AppSnapshot {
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
  if (withBenchmark) {
    snap.latest_benchmark = {
      workload_version: 'localsr-benchmark-v3',
      completed_at_unix: 1796430000,
      recommended_device: 'mps',
      recommended_device_name: 'Apple M1 Pro',
      recommended_device_seconds_per_input_mp: 0.48,
      recommended_cpu_threads: 8,
      scale: 4,
      stable: true,
      cv_percent: 1.5,
      thermal_state: 'nominal',
      total_elapsed_seconds: 62.4,
      cpu_threads: { physical_cores: 10, logical_cores: 10, recommended_threads: 8, tested: false },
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
          device: 'cpu',
          device_type: 'cpu',
          device_name: 'Apple M1 Pro',
          preset: 'quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Quick ×4',
          thermal_state: 'nominal',
          warmup_iterations: 2,
          stable: true,
          cv_percent: 1.1,
          score: 16.5,
          seconds_per_input_mp: 0.96,
          matched_cpu: true,
          psnr_db: null,
          status: 'ok',
          status_note: null,
          recommended: false,
          scenes: [
            {
              scene_id: 's1-classroom',
              megapixels_per_second: 16.5,
              seconds_per_input_mp: 0.96,
              median_ms: 960,
              iterations: 4,
            },
          ],
        },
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
          scenes: [
            {
              scene_id: 's2-gallery',
              megapixels_per_second: 33.3,
              seconds_per_input_mp: 0.48,
              median_ms: 480,
              iterations: 6,
            },
          ],
        },
      ],
    } as unknown as BenchmarkResult;
  }
  return snap;
}

/** The same Mac's result as benchmark v4 reports it (the version the leaderboard takes). */
function makeV4Snapshot(): AppSnapshot {
  const snap = makeSnapshot(true);
  const result = snap.latest_benchmark!;
  const part = (preset: string, device: string, deviceType: string, seconds: number) => ({
    ...result.device_results![1],
    device,
    device_type: deviceType,
    device_slot: 0,
    preset,
    model_id: preset === 'best' ? 'bench_v4_realplksr_64x28' : 'bench_v4_cleanup',
    seconds_per_input_mp: seconds,
    psnr_db: deviceType === 'cpu' ? null : 99.1,
    recommended: false,
  });
  snap.latest_benchmark = {
    ...result,
    workload_version: 'localsr-benchmark-v4',
    workload_check: 'ok',
    spec_digest: '2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13',
    device_results: [
      ...result.device_results!.map((row) => ({
        ...row,
        device_slot: 0,
        model_id: 'bench_v4_pulse_64x8',
      })),
      part('best', 'cpu', 'cpu', 15.41),
      part('best', 'mps', 'mps', 7.063),
      part('cleanup', 'cpu', 'cpu', 0.04376),
    ],
  } as unknown as BenchmarkResult;
  return snap;
}

/** The server's rows as a v4 board lists them. */
const v4Entries = () =>
  serverAnswer.board.entries.map((entry) => ({
    ...entry,
    benchmark_version: 'localsr-benchmark-v4',
  }));

function enablePseudo(): void {
  localStorage.setItem('localsr.i18n.pseudo', '1');
  setLocalePreference('pseudo');
}

beforeEach(() => {
  localStorage.clear();
  forgetBenchmarkAsks();
  resetLocaleForTests();
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  resetLocaleForTests();
});

describe('Lane B benchmark & performance i18n extraction', () => {
  it('pseudo-localizes lib/benchmark.ts, lib/benchmarkScore.ts, and lib/leaderboardShare.ts', () => {
    enablePseudo();
    expect(benchmarkOneMpExample(0.48, 4)).toMatch(/^\[.+\]$/);
    expect(benchmarkSceneLabel('s1-classroom')).toMatch(/^\[.+\]$/);
    expect(benchmarkSceneLabel('s2-gallery')).toMatch(/^\[.+\]$/);
    expect(benchmarkSceneLabel('s3-gallery-encode')).toMatch(/^\[.+\]$/);

    const snap = makeV4Snapshot();
    const summary = summarizeBenchmark(snap.latest_benchmark, snap.capabilities)!;
    expect(summary.tasks[0].label).toMatch(/^\[.+\]$/);
    const entries = parseCommunityEntries(v4Entries());
    const hw = formatEntryHardware({ ...entries[0], runs: 3 });
    expect(hw.details).toContain('[');
    const place = computePlacement(summary, 'overall', { communityEntries: entries });
    expect(place.rankBox?.label).toMatch(/^\[.+\]$/);
    expect(place.rankBox?.text).toMatch(/^\[.+\]$/);

    const plain = formatPlainBenchmarkSummary(summary, '0.8.0');
    expect(plain.split('\n')[0]).toMatch(/^\[.+\]$/);

    const sub = buildLeaderboardSubmission(summary, '0.8.0', false, [])!;
    const lines = submissionLines(sub, entries);
    expect(lines.find((line) => line.fields.includes('hardware.cpu.name'))?.label).toMatch(
      /^\[.+\]$/,
    );
    expect(fetchFailureText('unreachable')).toMatch(/^\[.+\]$/);
    expect(submitFailureText('refused')).toMatch(/^\[.+\]$/);
  });

  it('pseudo-localizes BenchmarkStudio.svelte', () => {
    enablePseudo();
    const view = render(BenchmarkStudio, { running: false });
    const text = view.container.textContent ?? '';
    expect(text).not.toContain('Run the benchmark to see the model render.');
    expect(text).not.toContain('Preset model');
    expect(view.container.querySelector('section')?.getAttribute('aria-label')).toMatch(/^\[.+\]$/);
  });

  it('pseudo-localizes BenchmarkPanel.svelte summary, leaderboard, and share dialog', async () => {
    enablePseudo();
    const snap = makeV4Snapshot();
    const view = render(BenchmarkPanel, {
      snapshot: snap,
      initialCommunityEntries: v4Entries(),
      onShareSpeeds: async () => [],
    });
    const text = view.container.textContent ?? '';
    expect(text).not.toContain('This computer');
    expect(text).not.toContain('Overall score');
    expect(text).not.toContain('Task breakdown');
    expect(text).not.toContain('Public leaderboard');
    expect(text).not.toContain('Run again');
    expect(text).not.toContain('Copy summary');
    expect(text).not.toContain('Share this result…');

    const shareButton = [...view.container.querySelectorAll('button')].find((btn) =>
      btn.textContent?.includes('Šĥåŕë'),
    );
    expect(shareButton).toBeTruthy();
    await fireEvent.click(shareButton!);
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).not.toContain('Share this result on the public leaderboard?');
    expect(dialog.textContent).not.toContain('What is sent');
    expect(dialog.textContent).not.toContain("Don't share");
  });

  it('pseudo-localizes PerformanceDialog.svelte across crash reports, v3 benchmark, and live hardware', () => {
    enablePseudo();
    const snap = makeSnapshot(true);
    const view = render(PerformanceDialog, {
      snapshot: snap,
      settings: snap.settings,
      cancelling: false,
      downloadMap: new Map(),
      activeDevice: snap.capabilities.devices[0],
      shownEta: { job: null },
      crashReports: [],
      benchmarkScores: snap.latest_benchmark?.device_results ?? [],
      benchmarkSetup: 'idle',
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
      benchmarkRunning: false,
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
    });
    const text = view.container.textContent ?? '';
    expect(text).not.toContain('Stored crash reports:');
    expect(text).not.toContain('CPU & GPU Benchmarks');
    expect(text).not.toContain('Recommended device');
    expect(text).not.toContain('Scene breakdown');
    expect(text).not.toContain('Live hardware');
    expect(text).not.toContain('Waiting for a job');
  });

  it('updates BenchmarkPanel live when switching between en and pseudo', async () => {
    setLocalePreference('en');
    const snap = makeSnapshot(true);
    const view = render(BenchmarkPanel, {
      snapshot: snap,
      initialCommunityEntries: serverAnswer.board.entries,
    });
    expect(view.container.textContent).toContain('Overall score');
    expect(view.container.textContent).toContain('Public leaderboard');
    expect(view.container.textContent).toContain('Task breakdown');

    enablePseudo();
    await vi.waitFor(() => {
      expect(view.container.textContent).not.toContain('Overall score');
      expect(view.container.textContent).not.toContain('Public leaderboard');
      expect(view.container.textContent).not.toContain('Task breakdown');
    });

    setLocalePreference('en');
    await vi.waitFor(() => {
      expect(view.container.textContent).toContain('Overall score');
      expect(view.container.textContent).toContain('Public leaderboard');
      expect(view.container.textContent).toContain('Task breakdown');
    });
  });

  it('pseudo-localizes PerformanceDialog.svelte v2, v1, empty, and running states', () => {
    enablePseudo();
    const baseProps = (snap: AppSnapshot, running = false) => ({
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
    });

    // Empty + running scope
    const emptySnap = makeSnapshot(false);
    const emptyView = render(PerformanceDialog, baseProps(emptySnap, false));
    expect(emptyView.container.textContent).not.toContain('No benchmark result yet');
    emptyView.unmount();

    const runView = render(PerformanceDialog, baseProps(emptySnap, true));
    expect(runView.container.textContent).not.toContain('Benchmark scope');
    expect(runView.container.textContent).not.toContain('All available devices');
    runView.unmount();

    // v2 legacy result
    const v2Snap = makeSnapshot(false);
    v2Snap.latest_benchmark = {
      workload_version: 'localsr-benchmark-v2',
      stable: true,
      cv_percent: 2.1,
      system_score: 12.34,
      total_elapsed_seconds: 40,
      reference_label: 'M1 Pro',
      reference_ratio: 1.25,
      device_results: [
        {
          device: 'mps',
          device_type: 'mps',
          device_name: 'Apple M1 Pro',
          score: 12.34,
          stable: true,
          cv_percent: 2.1,
          thermal_state: 'nominal',
          completed_at_unix: 1796430000,
          scenes: [
            {
              scene_id: 's3-gallery-encode',
              megapixels_per_second: 12.34,
              median_ms: 80,
              encode_ms: 15,
              iterations: 5,
            },
          ],
        },
      ],
    } as unknown as BenchmarkResult;
    const v2View = render(PerformanceDialog, baseProps(v2Snap, false));
    expect(v2View.container.textContent).not.toContain('Older v2 benchmark');
    expect(v2View.container.textContent).not.toContain('Compared with reference');
    expect(v2View.container.textContent).not.toContain('Hardware results');
    v2View.unmount();

    // v1 legacy result
    const v1Snap = makeSnapshot(false);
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
    const v1View = render(PerformanceDialog, baseProps(v1Snap, false));
    expect(v1View.container.textContent).not.toContain('Legacy score');
    expect(v1View.container.textContent).not.toContain('Peak process memory');
    expect(v1View.container.textContent).not.toContain('Not reliably available');
    v1View.unmount();
  });
});
