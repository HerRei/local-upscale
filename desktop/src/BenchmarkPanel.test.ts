// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import BenchmarkPanel from './BenchmarkPanel.svelte';
import { demoSnapshot } from './lib/demo';
import type { AppSnapshot, BenchmarkResult } from './lib/types';

function makeSnapshot(withBenchmark = false): AppSnapshot {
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
      stable: true,
      cv_percent: 1.5,
      thermal_state: 'nominal',
      total_elapsed_seconds: 62.4,
      cpu_threads: { physical_cores: 10, logical_cores: 10, recommended_threads: 8, tested: false },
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
          scenes: [],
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
          scenes: [],
        },
        {
          device: 'neural-engine',
          device_type: 'coreml',
          device_name: 'Apple Neural Engine',
          preset: 'quick',
          model_id: 'localsr_quick_x4_v1',
          model_name: 'LocalSR Quick ×4',
          thermal_state: 'nominal',
          warmup_iterations: 2,
          stable: true,
          cv_percent: 1.5,
          score: 36.2,
          seconds_per_input_mp: 0.44,
          matched_cpu: true,
          psnr_db: 53.2,
          status: 'ok',
          status_note: null,
          recommended: false,
          scenes: [],
        },
      ],
    } as unknown as BenchmarkResult;
  }
  return snap;
}

describe('BenchmarkPanel', () => {
  it('shows hardware combo and Run benchmark CTA before a run', () => {
    render(BenchmarkPanel, { snapshot: makeSnapshot(false) });
    expect(screen.getAllByText(/Apple M1 Pro/).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Run benchmark' })).toBeTruthy();
    expect(screen.getByText('Leaderboard placement')).toBeTruthy();
  });

  it('automatically prompts to upload after a benchmark finishes and lets user inspect JSON or keep local', async () => {
    const onSubmitLeaderboard = vi.fn(async () => ({
      status: 'endpoint_not_configured' as const,
      message: "The public LocalSR leaderboard server isn't live yet.",
    }));
    const { rerender } = render(BenchmarkPanel, {
      snapshot: makeSnapshot(false),
      running: true,
      onSubmitLeaderboard,
    });
    expect(screen.queryByRole('dialog')).toBeNull();

    // Benchmark finishes -> upload consent prompt opens automatically.
    await rerender({ snapshot: makeSnapshot(true), running: false, onSubmitLeaderboard });
    const dialog = screen.getByRole('dialog', {
      name: 'Upload benchmark to the LocalSR leaderboard?',
    });
    expect(dialog).toBeTruthy();

    // Inspect exact JSON payload
    await fireEvent.click(screen.getByRole('button', { name: 'Inspect exact JSON payload' }));
    expect(dialog.querySelector('pre')?.textContent).toContain('"schema_version": 1');

    // Submit calls handler and shows honest status
    await fireEvent.click(screen.getByRole('button', { name: 'Upload anonymously' }));
    expect(onSubmitLeaderboard).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/leaderboard server isn't live yet/i)).toBeTruthy();

    // Keep local closes the dialog
    await fireEvent.click(screen.getByRole('button', { name: 'Keep local' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('hydrates live community uploads, filters by OS/search with true ranks, and remembers uploaded state', async () => {
    localStorage.clear();
    const community = [
      {
        id: 'c-4080',
        combo: 'Ryzen 7 7800X3D, RTX 4080 (16 GB), 32 GB RAM, Windows',
        cpu: 'AMD Ryzen 7 7800X3D',
        gpu: 'NVIDIA GeForce RTX 4080',
        gpu_vram_gb: 16,
        ram_gb: 32,
        os: 'Windows',
        overall: 3420,
        gpu_score: 3600,
        cpu_score: 1180,
        runs: 14,
        min_overall: 3310,
        max_overall: 3510,
      },
      {
        id: 'c-m2max',
        combo: 'Apple M2 Max, 32 GB Unified, macOS',
        cpu: 'Apple M2 Max',
        gpu: 'Apple M2 Max GPU',
        npu: 'Apple Neural Engine',
        ram_gb: 32,
        unified_memory: true,
        os: 'macOS',
        overall: 1980,
        gpu_score: 2050,
        cpu_score: 940,
        npu_score: 1290,
        runs: 6,
      },
    ];
    const onSubmitLeaderboard = vi.fn(async () => ({
      status: 'uploaded' as const,
      message: 'Anonymous benchmark result submitted to the LocalSR leaderboard.',
      rank: 5,
      percentile: 78,
      total_entries: 22,
      entries: community,
    }));

    render(BenchmarkPanel, {
      snapshot: makeSnapshot(true),
      running: false,
      onSubmitLeaderboard,
    });

    await fireEvent.click(screen.getByRole('button', { name: 'Upload to leaderboard…' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Upload anonymously' }));
    expect(await screen.findByText(/submitted to the LocalSR leaderboard/i)).toBeTruthy();
    await fireEvent.click(screen.getByRole('button', { name: 'Close' }));

    // Hero CTA now reflects uploaded state and community runs appear with sample counts
    expect(screen.getByRole('button', { name: 'Uploaded' })).toBeTruthy();
    expect(screen.getByText('14 runs')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Community (2)' })).toBeTruthy();

    // Filter to Community only + search for M2 Max preserves rank #2 behind RTX 4080 (#1)
    await fireEvent.click(screen.getByRole('button', { name: 'Community (2)' }));
    const search = screen.getByLabelText('Filter leaderboard hardware');
    await fireEvent.input(search, { target: { value: 'M2 Max' } });
    expect(screen.getByText('#2')).toBeTruthy();
    expect(screen.queryByText('14 runs')).toBeNull();
  });
});
