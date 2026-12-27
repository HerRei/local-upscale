// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { get } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import BenchmarkPanel from './BenchmarkPanel.svelte';
import { demoSnapshot } from './lib/demo';
import serverAnswer from './lib/leaderboard-server-answer.json';
import { forgetBenchmarkAsks } from './lib/leaderboardShare';
import { choosePresetModel } from './lib/plan';
import { setLocalePreference, t } from './lib/i18n';
import { timeText } from './lib/timeText';
import type { AppSnapshot, BenchmarkResult, Estimate } from './lib/types';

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
      model_name: { quick: 'LocalSR Quick ×4', best: 'RealPLKSR ×4', cleanup: 'Clean-up' }[preset],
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
    snap.latest_benchmark = {
      workload_version: 'localsr-benchmark-v4',
      workload_check: 'ok',
      spec_digest: '2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13',
      completed_at_unix: 1796430000,
      stable: true,
      cv_percent: 1.5,
      thermal_state: 'nominal',
      total_elapsed_seconds: 62.4,
      cpu_threads: { physical_cores: 10, logical_cores: 10, recommended_threads: 8, tested: false },
      device_results: [
        row('quick', 'cpu', 'cpu', 'Apple M1 Pro', 0.7182, 500, null),
        row('quick', 'mps', 'mps', 'Apple M1 Pro', 0.3591, 1000, 58.1, true),
        row('quick', 'neural-engine', 'coreml', 'Apple Neural Engine', 0.3291, 1091, 53.2),
        row('best', 'cpu', 'cpu', 'Apple M1 Pro', 15.41, 500, null),
        row('best', 'mps', 'mps', 'Apple M1 Pro', 7.063, 1091, 99.1, true),
        row('cleanup', 'cpu', 'cpu', 'Apple M1 Pro', 0.04376, 1091, null),
      ],
    } as unknown as BenchmarkResult;
  }
  return snap;
}

/** The server's rows as a v4 board lists them (the board takes v4 results only). */
const v4 = <T extends object>(entries: T[]) =>
  entries.map((entry) => ({ ...entry, benchmark_version: 'localsr-benchmark-v4' }));
const board = () => ({
  status: 'ok' as const,
  message: '',
  entries: v4(serverAnswer.board.entries),
  total_runs: serverAnswer.board.total_runs,
  updated_at: '2026-12-12T14:00:00Z',
  leaderboard_url: 'https://leaderboard.localsr.com/',
});
/** The board's row of this computer, as the server lists the hardware after the result is shared. */
const ownEntry = () => ({
  id: 'comm-own',
  benchmark_version: 'localsr-benchmark-v4',
  hardware_combo:
    'Apple M1 Pro · Apple M1 Pro (Metal) · Apple Neural Engine · 16 GB Unified · Linux',
  suite_tier: 'standard',
  hardware: {
    cpu: { name: 'Apple M1 Pro' },
    gpu: { name: 'Apple M1 Pro', backend: 'Metal', vram_gb: null, unified_memory: true },
    npu: { name: 'Apple Neural Engine' },
    ram_gb: 16,
    unified_memory: true,
    os: 'Linux',
  },
  scores: { overall: 1091, cpu: 562, gpu: 1045, npu: 1091 },
  runs: 1,
  min_overall: 1091,
  max_overall: 1091,
  app_version: '0.8.0',
});
const uploaded = (extra: object = {}) => ({
  status: 'uploaded' as const,
  message: 'Thanks. Your result is on the leaderboard.',
  rank: 9,
  total_entries: 23,
  leaderboard_url: 'https://leaderboard.localsr.com/',
  ...extra,
});

/** A panel whose run has just finished in this session, so the question is asked. */
async function finishedRun(props: Record<string, unknown> = {}) {
  const view = render(BenchmarkPanel, {
    snapshot: makeSnapshot(false),
    running: true,
    ...props,
  });
  await view.rerender({ snapshot: makeSnapshot(true), running: false, ...props });
  return view;
}

beforeEach(() => {
  localStorage.clear();
  forgetBenchmarkAsks();
});

describe('benchmark v4 in the window', () => {
  const estimate = (seconds: number, source: Estimate['source']) => ({
    seconds,
    low: seconds,
    high: seconds,
    source,
    measured_at: 1797040000,
    parts: [],
  });
  const v4Snapshot = (withBenchmark = false) => {
    const snap = makeSnapshot(withBenchmark);
    snap.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'fixture',
      engine_version: '0',
      features: [...(snap.engine?.features ?? []), 'benchmark_v4', 'benchmark_gpu_only'],
      model_formats: [],
      video_engines: [],
    } as unknown as AppSnapshot['engine'];
    return snap;
  };
  const plan = {
    score: estimate(180, 'catalog'),
    model_speeds: { models: 12, estimate: estimate(120, 'catalog') },
    kandinsky: { installed: true, estimate: estimate(60, 'catalog') },
  };
  const rows = [
    {
      model_id: 'one',
      name: 'One',
      group: 'upscale' as const,
      role: 'Quick',
      device_id: 'mps',
      device_name: 'Apple GPU',
      estimate: estimate(10, 'benchmark'),
      state: 'measured' as const,
    },
    {
      model_id: 'two',
      name: 'Two',
      group: 'upscale' as const,
      role: 'Best',
      device_id: 'mps',
      device_name: 'Apple GPU',
      estimate: estimate(40, 'arch'),
      state: 'idle' as const,
      installed: false,
    },
    {
      model_id: 'three',
      name: 'Three',
      group: 'fix' as const,
      role: 'Noise',
      device_id: 'mps',
      device_name: 'Apple GPU',
      estimate: estimate(90, 'catalog'),
      state: 'idle' as const,
      installed: false,
    },
  ];

  // The plan as the host sends it before a first run: rough estimates, half to twice the figure.
  const roughPlan = {
    score: { ...estimate(180, 'catalog'), low: 90, high: 360 },
    model_speeds: { models: 12, estimate: { ...estimate(120, 'catalog'), low: 60, high: 240 } },
    kandinsky: null,
  };

  it('has no tick: every run also times each kind of model, explained in one tip', async () => {
    render(BenchmarkPanel, { snapshot: v4Snapshot(), onPlan: async () => plan });
    expect(await screen.findByText(/Takes about 5 min/)).toBeTruthy();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText('Estimate speeds for all models')).toBeNull();
    expect(screen.queryByText(/min more/)).toBeNull();
    expect(screen.queryByLabelText('Include Kandinsky')).toBeNull();
    expect(screen.queryByText('Time each installed model')).toBeNull();
    const note = screen.getByText(/Takes about 5 min/).closest('.benchmark-hw-note');
    const tips = note?.querySelectorAll('.help-tip-text') ?? [];
    expect(tips).toHaveLength(1);
    expect(tips[0].textContent).toMatch(/each kind of upscale and fix model/);
    expect(tips[0].textContent).toMatch(/does not change the score/);
  });

  it('gives a first run one figure from this computer, not a range', async () => {
    render(BenchmarkPanel, { snapshot: v4Snapshot(), onPlan: async () => roughPlan });
    const line = await screen.findByText(/Takes about/);
    expect(line.textContent).toMatch(/Takes about 5 min\./);
    expect(line.textContent).not.toMatch(/ to |–/);
  });

  it.each([
    [412.3, 7],
    [25, 1],
    [3750, 63],
  ])("uses the last run's measured time (%s s) for the whole run", async (seconds, minutes) => {
    const snap = v4Snapshot(true);
    snap.latest_benchmark!.total_elapsed_seconds = seconds;
    snap.latest_benchmark!.sweep_revision = 1;
    render(BenchmarkPanel, { snapshot: snap, onPlan: async () => roughPlan });
    const line = await screen.findByText(/Takes about/);
    expect(line.textContent).toContain(`Takes about ${minutes} min.`);
  });

  it('adds the model-type estimate to a last run that did not time model types', async () => {
    // A run from before every run timed model types: its 62 s were the score alone.
    render(BenchmarkPanel, { snapshot: v4Snapshot(true), onPlan: async () => roughPlan });
    const line = await screen.findByText(/Takes about/);
    expect(line.textContent).toMatch(/Takes about 3 min\./);
  });

  it('shows model types as waiting during a run, also after the old tick was cleared', async () => {
    localStorage.setItem('localsr.benchmark.model-speeds', 'false');
    const snap = v4Snapshot();
    snap.runtime.active_job_id = 'benchmark-1';
    snap.runtime.benchmark = {
      phase: 'quick',
      phases: [
        { id: 'quick', state: 'running' },
        { id: 'best', state: 'waiting' },
        { id: 'cleanup', state: 'waiting' },
        { id: 'model_speeds', state: 'waiting' },
      ],
    };
    render(BenchmarkPanel, {
      snapshot: snap,
      running: true,
      onPlan: async () => plan,
      onRows: async () => rows.map((row) => ({ ...row, state: 'idle' as const })),
    });
    const table = await screen.findByRole('table', {
      name: 'How long models take on this computer',
    });
    await waitFor(() => expect(within(table).getAllByText('waiting').length).toBeGreaterThan(0));
  });

  it('lists models that are not downloaded and names the source of each time', async () => {
    render(BenchmarkPanel, { snapshot: v4Snapshot(true), onRows: async () => rows });
    const table = await screen.findByRole('table', {
      name: 'How long models take on this computer',
    });
    expect(within(table).getByRole('columnheader', { name: 'Source' })).toBeTruthy();
    expect(within(table).getByRole('rowheader', { name: /Two/ }).textContent).toContain(
      'Not downloaded',
    );
    expect(within(table).getByRole('rowheader', { name: 'One' }).textContent).not.toContain(
      'Not downloaded',
    );
    const archCell = within(table).getByTitle(
      'Estimated from speed tests of similar models on this computer.',
    );
    expect(archCell.textContent).toContain('estimate');
    // After a run: what was measured and what is an estimate; rough estimates are not counted.
    expect(screen.getByText(/1 measured · 1 estimated · shorter is faster/)).toBeTruthy();
  });

  it('names rows as the library does, without the catalog role suffix (D2-06)', async () => {
    const snap = v4Snapshot(true);
    render(BenchmarkPanel, {
      snapshot: snap,
      onRows: async () => [
        { ...rows[0], model_id: 'span_photo_x4', name: 'SPAN 4x NomosUni — Quick' },
        { ...rows[1], model_id: 'not_in_catalog', name: 'Real-ESRGAN ×2 — Compact' },
      ],
    });
    const table = await screen.findByRole('table', {
      name: 'How long models take on this computer',
    });
    expect(within(table).getByRole('rowheader', { name: 'SPAN ×4 NomosUni' })).toBeTruthy();
    expect(
      within(table).getByRole('rowheader', { name: /^Real-ESRGAN ×2/ }).textContent,
    ).not.toContain('—');
  });

  it('keeps estimated ranges in the non-wrapping time column', async () => {
    render(BenchmarkPanel, {
      snapshot: v4Snapshot(),
      onRows: async () => [
        { ...rows[1], estimate: { ...estimate(100, 'catalog'), low: 40, high: 180 } },
      ],
    });
    const time = await screen.findByRole('cell', { name: '≈ 40 s to 3 min' });
    expect(time.classList.contains('speed-time')).toBe(true);
  });

  it('says which model type it is testing while the phase runs', async () => {
    const snap = v4Snapshot();
    snap.runtime.benchmark = {
      phase: 'model_speeds',
      phases: [{ id: 'model_speeds', state: 'running' }],
      model_index: 4,
      model_total: 12,
    } as never;
    render(BenchmarkPanel, { snapshot: snap, running: true, onRows: async () => rows });
    expect(await screen.findByText('Testing model types · 4 of 12')).toBeTruthy();
  });
});

describe('benchmark model timing controls', () => {
  it('shows model speed rows with accessible measured and estimate descriptions', async () => {
    const estimate = (seconds: number, source: 'benchmark' | 'catalog') => ({
      seconds,
      low: seconds,
      high: seconds,
      source,
      measured_at: 1797040000,
      parts: [],
    });
    const rows = [
      {
        model_id: 'one',
        name: 'One',
        group: 'upscale' as const,
        role: 'Quick',
        device_id: 'mps',
        device_name: 'Apple GPU',
        estimate: estimate(10, 'benchmark'),
        state: 'measured' as const,
      },
      {
        model_id: 'two',
        name: 'Two',
        group: 'fix' as const,
        role: 'Noise',
        device_id: 'mps',
        device_name: 'Apple GPU',
        estimate: estimate(100, 'catalog'),
        state: 'idle' as const,
      },
    ];
    render(BenchmarkPanel, { snapshot: makeSnapshot(), onRows: async () => rows });
    const table = await screen.findByRole('table', {
      name: 'How long models take on this computer',
    });
    expect(within(table).getByRole('rowheader', { name: 'One' })).toBeTruthy();
    expect(within(table).getByText(/measured/)).toBeTruthy();
    expect(within(table).getByText('estimate')).toBeTruthy();
    // The column says where each time comes from: measured, or a rough estimate (GUI check 18 Dec).
    expect(within(table).getByRole('columnheader', { name: 'Source' })).toBeTruthy();
  });

  it('marks Kandinsky skipped when it was not opted in', async () => {
    const row = {
      model_id: 'kandinsky_imagesr_2_q8',
      name: 'Kandinsky',
      group: 'redraw' as const,
      role: '',
      device_id: 'mps',
      device_name: 'GPU',
      estimate: {
        seconds: 80,
        low: 80,
        high: 80,
        source: 'catalog' as const,
        measured_at: null,
        parts: [],
      },
      state: 'waiting' as const,
    };
    render(BenchmarkPanel, { snapshot: makeSnapshot(), running: true, onRows: async () => [row] });
    const table = await screen.findByRole('table', {
      name: 'How long models take on this computer',
    });
    expect(within(table).getByText('skipped')).toBeTruthy();
  });

  it('keeps row order when the panel opens during a run and new measurements arrive', async () => {
    const snap = makeSnapshot();
    const estimate = (seconds: number) => ({
      seconds,
      low: seconds,
      high: seconds,
      source: 'benchmark' as const,
      measured_at: null,
      parts: [],
    });
    let rows = [10, 20].map((seconds, i) => ({
      model_id: `model_${i}`,
      name: `Model ${i}`,
      group: 'upscale' as const,
      role: '',
      device_id: 'mps',
      device_name: 'GPU',
      estimate: estimate(seconds),
      state: 'measured' as const,
    }));
    const view = render(BenchmarkPanel, {
      snapshot: snap,
      running: true,
      onRows: async () => rows,
    });
    await screen.findByRole('rowheader', { name: 'Model 1' });
    const names = () =>
      [...view.container.querySelectorAll('th[scope=row]')].map((node) => node.textContent?.trim());
    expect(names()).toEqual(['Model 0', 'Model 1']);
    rows = [
      { ...rows[0], estimate: estimate(50) },
      { ...rows[1], estimate: estimate(1) },
    ];
    await view.rerender({ snapshot: { ...snap, runtime: { ...snap.runtime, speed_revision: 1 } } });
    await waitFor(() =>
      expect(
        [...view.container.querySelectorAll('.speed-bar')].some((bar) =>
          bar.getAttribute('style')?.includes('84.9'),
        ),
      ).toBe(true),
    );
    expect(names()).toEqual(['Model 0', 'Model 1']);
  });

  it('uses the preset role rather than the catalog description in the speed table', async () => {
    const snap = makeSnapshot();
    const model = choosePresetModel(snap, 'upscale', 'quick', 'photo', {})!;
    const row = {
      model_id: model.model_id,
      name: model.name,
      group: 'upscale' as const,
      role: 'Everyday photos',
      device_id: 'mps',
      device_name: 'GPU',
      estimate: {
        seconds: 5,
        low: 5,
        high: 5,
        source: 'benchmark' as const,
        measured_at: null,
        parts: [],
      },
      state: 'measured' as const,
    };
    render(BenchmarkPanel, { snapshot: snap, onRows: async () => [row] });
    const table = await screen.findByRole('table', {
      name: 'How long models take on this computer',
    });
    expect(within(table).getByText('Quick')).toBeTruthy();
    expect(within(table).queryByText('Everyday photos')).toBeNull();
  });

  it('announces only phases during a run even without a leaderboard', async () => {
    const snap = makeSnapshot();
    snap.runtime.benchmark = { phase: 'quick', phases: [{ id: 'quick', state: 'running' }] };
    render(BenchmarkPanel, { snapshot: snap, running: true, onCheckConfigured: async () => false });
    await screen.findByText('This build has no leaderboard.');
    expect(screen.getAllByRole('status')).toHaveLength(1);
    expect(screen.getByRole('status').textContent).toContain('Quick running');
  });

  it('keeps unmeasured models visible when forgetting removes the only estimate', async () => {
    let known = true;
    const onRows = async () => [
      {
        model_id: 'one',
        name: 'One',
        group: 'upscale' as const,
        role: '',
        device_id: 'mps',
        device_name: 'GPU',
        estimate: known
          ? {
              seconds: 5,
              low: 5,
              high: 5,
              source: 'benchmark' as const,
              measured_at: null,
              parts: [],
            }
          : null,
        state: known ? ('measured' as const) : ('idle' as const),
      },
    ];
    render(BenchmarkPanel, {
      snapshot: makeSnapshot(),
      onRows,
      onForget: async () => {
        known = false;
      },
    });
    await fireEvent.click(await screen.findByRole('button', { name: 'Forget measured speeds…' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Forget' }));
    await screen.findByText('Measured speeds forgotten.');
    const table = screen.getByRole('table', { name: 'How long models take on this computer' });
    expect(within(table).getByRole('rowheader', { name: 'One' })).toBeTruthy();
    expect(within(table).getByText('not measured')).toBeTruthy();
  });

  it('allows forgetting after a probe has finished', async () => {
    const snap = makeSnapshot();
    snap.runtime.speed_probe = {
      state: 'done',
      scope_key: 'test',
      done: 1,
      total: 1,
      fraction: 1,
      current_model_id: '',
      items: [],
    };
    const row = {
      model_id: 'one',
      name: 'One',
      group: 'upscale' as const,
      role: '',
      device_id: 'mps',
      device_name: 'GPU',
      estimate: {
        seconds: 5,
        low: 5,
        high: 5,
        source: 'benchmark' as const,
        measured_at: null,
        parts: [],
      },
      state: 'measured' as const,
    };
    render(BenchmarkPanel, { snapshot: snap, onRows: async () => [row] });
    const button = await screen.findByRole('button', { name: 'Forget measured speeds…' });
    expect((button as HTMLButtonElement).disabled).toBe(false);
  });

  it('shows a version-specific empty state when only older board results exist', async () => {
    const snap = makeSnapshot(true);
    snap.latest_benchmark!.workload_version = 'localsr-benchmark-v3.1';
    render(BenchmarkPanel, { snapshot: snap, initialCommunityEntries: serverAnswer.board.entries });
    expect(await screen.findByText('No results yet for Benchmark v3.1')).toBeTruthy();
  });

  it('dates speeds learned from jobs', async () => {
    const estimate = {
      seconds: 5,
      low: 5,
      high: 5,
      source: 'job' as const,
      measured_at: Math.floor(Date.now() / 1000) - 86400,
      parts: [
        {
          model_id: 'one',
          stage: 'upscale',
          seconds: 5,
          source: 'job' as const,
          measured_at: Math.floor(Date.now() / 1000) - 86400,
          samples: 2,
        },
      ],
    };
    render(BenchmarkPanel, {
      snapshot: makeSnapshot(),
      onRows: async () => [
        {
          model_id: 'one',
          name: 'One',
          group: 'upscale',
          role: '',
          device_id: 'mps',
          device_name: 'GPU',
          estimate,
          state: 'measured',
        },
      ],
    });
    expect(await screen.findByText(/in your jobs, /)).toBeTruthy();
  });

  it('keeps the old-measurement label of a stale job speed, whatever its wording', async () => {
    // The label's text changes with the language and with copy edits; the cell must follow the
    // estimate's own stale flag, not match the English words.
    const measuredAt = Math.floor(Date.now() / 1000) - 400 * 86400;
    const estimate: Estimate = {
      seconds: 5,
      low: 5,
      high: 5,
      source: 'job',
      measured_at: measuredAt,
      parts: [
        {
          model_id: 'one',
          stage: 'upscale',
          seconds: 5,
          source: 'job',
          measured_at: measuredAt,
          samples: 1,
          stale: 'age',
        },
      ],
    };
    const jobRow = {
      model_id: 'one',
      name: 'One',
      group: 'upscale' as const,
      role: '',
      device_id: 'mps',
      device_name: 'GPU',
      estimate,
      state: 'measured' as const,
    };
    for (const locale of ['en', 'pseudo'] as const) {
      if (locale === 'pseudo') localStorage.setItem('localsr.i18n.pseudo', '1');
      setLocalePreference(locale);
      const tr = get(t);
      const view = render(BenchmarkPanel, {
        snapshot: makeSnapshot(),
        onRows: async () => [jobRow],
      });
      const label = timeText(estimate, { form: 'cell' }, tr).label;
      expect(label).not.toBe('');
      const table = await screen.findByRole('table', { name: tr('benchmark.speeds.heading') });
      const cells = within(table)
        .getAllByRole('cell')
        .map((cell) => cell.textContent?.trim());
      expect(cells).toContain(label);
      expect(cells.join(' ')).not.toContain(tr('benchmark.speeds.inYourJobs'));
      view.unmount();
    }
    setLocalePreference('en');
  });

  it('uses equal logarithmic steps and keeps progress out of the live phase line', async () => {
    const snap = makeSnapshot();
    snap.runtime.progress = 42;
    snap.runtime.benchmark = {
      phase: 'best',
      phases: [
        { id: 'quick', state: 'done' },
        { id: 'best', state: 'running' },
        { id: 'cleanup', state: 'waiting' },
        { id: 'model_speeds', state: 'waiting' },
      ],
    };
    const rows = [1, 10, 100].map((seconds) => ({
      model_id: `model_${seconds}`,
      name: `Model ${seconds}`,
      group: 'upscale' as const,
      role: '',
      device_id: 'mps',
      device_name: 'GPU',
      estimate: {
        seconds,
        low: seconds,
        high: seconds,
        source: 'benchmark' as const,
        measured_at: null,
        parts: [],
      },
      state: 'measured' as const,
    }));
    const view = render(BenchmarkPanel, {
      snapshot: snap,
      running: true,
      onRows: async () => rows,
    });
    await screen.findByRole('rowheader', { name: 'Model 100' });
    const widths = [...view.container.querySelectorAll<HTMLElement>('.speed-bar')].map((bar) =>
      parseFloat(bar.style.width),
    );
    expect(widths[0]).toBe(0);
    expect(widths[1] - widths[0]).toBeCloseTo(widths[2] - widths[1], 4);
    expect(widths[2]).toBeCloseTo(200 / 3, 4);
    const status = screen.getAllByRole('status');
    expect(status).toHaveLength(1);
    expect(status[0].textContent).toContain('Best running');
    expect(status[0].textContent).not.toContain('42');
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('42');
  });

  it('refreshes the plan after installed models change', async () => {
    const snap = makeSnapshot();
    const onPlan = vi.fn().mockResolvedValue(null);
    const view = render(BenchmarkPanel, { snapshot: snap, onPlan });
    await waitFor(() => expect(onPlan).toHaveBeenCalledTimes(1));
    await view.rerender({ snapshot: { ...snap, catalog: { ...snap.catalog } } });
    await waitFor(() => expect(onPlan).toHaveBeenCalledTimes(2));
  });

  it('the time before Run follows the two ticks', async () => {
    const estimate = (seconds: number) => ({
      seconds,
      low: seconds,
      high: seconds,
      source: 'catalog' as const,
      measured_at: null,
      parts: [],
    });
    render(BenchmarkPanel, {
      snapshot: makeSnapshot(),
      onPlan: async () => ({
        score: estimate(180),
        model_speeds: { models: 4, estimate: estimate(120) },
        kandinsky: { installed: true, estimate: estimate(60) },
      }),
    });
    await screen.findByText(/Takes about 5 min/);
    await fireEvent.click(screen.getByLabelText('Include Kandinsky'));
    expect(screen.getByText(/Takes about 6 min/)).toBeTruthy();
    await fireEvent.click(screen.getByLabelText('Time each installed model'));
    expect(screen.getByText(/Takes about 3 min/)).toBeTruthy();
    expect(screen.queryByLabelText('Include Kandinsky')).toBeNull();
  });
});

describe('BenchmarkPanel', () => {
  it('the task table tells the CPU row from the GPU row', () => {
    render(BenchmarkPanel, { snapshot: makeSnapshot(true), running: false });
    const table = screen.getByRole('region', { name: 'Task breakdown' });
    const cells = within(table)
      .getAllByRole('cell')
      .map((cell) => cell.textContent?.replace(/\s+/g, ' ').trim());
    expect(cells).toContain('Apple M1 Pro · CPU');
    expect(cells).toContain('Apple M1 Pro · Metal');
    expect(cells).toContain('Apple Neural Engine · Core ML');
    expect(cells).not.toContain('Apple M1 Pro');
  });

  it('shows the hardware, Run benchmark and an empty board that has asked for nothing', () => {
    const onFetchLeaderboard = vi.fn(async () => board());
    render(BenchmarkPanel, { snapshot: makeSnapshot(false), onFetchLeaderboard });
    expect(screen.getAllByText(/Apple M1 Pro/).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Run benchmark' })).toBeTruthy();
    expect(screen.getByText('Public leaderboard')).toBeTruthy();
    expect(
      screen.getByText('See how other computers score. Loading it contacts localsr.com.'),
    ).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Load the board' })).toBeTruthy();
    expect(onFetchLeaderboard).not.toHaveBeenCalled();
  });

  it('explains the fixed score scale in both help tips', async () => {
    render(BenchmarkPanel, { snapshot: makeSnapshot(true) });
    for (const label of ['Overall score', 'Public leaderboard']) {
      const trigger = screen.getByRole('button', { name: `About ${label}` });
      await fireEvent.click(trigger);
      const tip = screen.getByRole('tooltip');
      expect(tip.textContent).toContain('1,000 is a fixed reference score.');
      expect(tip.textContent).toContain('A score of 2,000 means twice the speed on this test.');
      expect(tip.textContent).not.toContain('M1 Pro');
      await fireEvent.click(trigger);
    }
  });

  it('names no baseline, source filter or reference machine anywhere', async () => {
    const { container } = render(BenchmarkPanel, {
      snapshot: makeSnapshot(true),
      onFetchLeaderboard: async () => board(),
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    await screen.findByText(/results from 22 computers/);
    const text = container.textContent ?? '';
    expect(text).not.toMatch(/baseline|Community \(|M1 Pro ref/i);
    expect(screen.queryByRole('button', { name: 'Baselines' })).toBeNull();
  });

  it('loads the board only on the press and shows the stats line', async () => {
    const onFetchLeaderboard = vi.fn(async () => board());
    render(BenchmarkPanel, { snapshot: makeSnapshot(false), onFetchLeaderboard });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    expect(onFetchLeaderboard).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/results from 22 computers/)).toBeTruthy();
    expect(screen.getByPlaceholderText('Search hardware')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeTruthy();
    expect(screen.getByText(/Showing 12 of 22 computers/)).toBeTruthy();
  });

  it('loads by itself only when the board was asked for before', async () => {
    localStorage.setItem('localsr.benchmark.live_board.v1', '1');
    const onFetchLeaderboard = vi.fn(async () => board());
    render(BenchmarkPanel, { snapshot: makeSnapshot(false), onFetchLeaderboard });
    await waitFor(() => expect(onFetchLeaderboard).toHaveBeenCalledTimes(1));
  });

  it('says plainly that the server cannot be reached, never the raw error', async () => {
    const onFetchLeaderboard = vi.fn(async (): Promise<ReturnType<typeof board>> => {
      throw { code: 'unreachable' };
    });
    const { container } = render(BenchmarkPanel, {
      snapshot: makeSnapshot(false),
      onFetchLeaderboard,
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    expect(
      await screen.findByText('Could not reach the leaderboard. Check your connection.'),
    ).toBeTruthy();
    expect(container.textContent).not.toMatch(/\[object|Error:|unreachable/);
    onFetchLeaderboard.mockImplementation(async () => board());
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText(/results from 22 computers/)).toBeTruthy();
  });

  it('shows a raw string failure as unreachable too (never String(err))', async () => {
    const onFetchLeaderboard = vi.fn(async () => {
      throw new Error('error sending request for url (https://x.invalid)');
    });
    const { container } = render(BenchmarkPanel, {
      snapshot: makeSnapshot(false),
      onFetchLeaderboard,
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    await screen.findByText('Could not reach the leaderboard. Check your connection.');
    expect(container.textContent).not.toContain('x.invalid');
  });

  it('keeps an earlier board on screen when a refresh fails', async () => {
    const onFetchLeaderboard = vi.fn(async () => board());
    render(BenchmarkPanel, { snapshot: makeSnapshot(false), onFetchLeaderboard });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    await screen.findByText(/results from 22 computers/);
    onFetchLeaderboard.mockImplementation(async () => {
      throw { code: 'refused' };
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText(/The leaderboard is not available right now\./)).toBeTruthy();
    expect(screen.getByText(/Showing the board from /)).toBeTruthy();
    expect(screen.getByText(/Showing 12 of 22 computers/)).toBeTruthy();
  });

  it('a build without an endpoint has no load button, no share button and fetches nothing', async () => {
    const onFetchLeaderboard = vi.fn(async () => board());
    render(BenchmarkPanel, {
      snapshot: makeSnapshot(true),
      onFetchLeaderboard,
      onCheckConfigured: async () => false,
    });
    expect(await screen.findByText('This build has no leaderboard.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Load the board' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Share this result/ })).toBeNull();
    expect(onFetchLeaderboard).not.toHaveBeenCalled();
  });

  it('a host that answers not_configured to a load ends in the same state', async () => {
    const onFetchLeaderboard = vi.fn(async (): Promise<ReturnType<typeof board>> => {
      throw { code: 'not_configured' };
    });
    render(BenchmarkPanel, { snapshot: makeSnapshot(true), onFetchLeaderboard });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    expect(await screen.findByText('This build has no leaderboard.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Load the board' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Share this result/ })).toBeNull();
  });

  it('an empty board has no row and no rank, also not for the own result', async () => {
    const { container } = render(BenchmarkPanel, {
      snapshot: makeSnapshot(true),
      onFetchLeaderboard: async () => ({ ...board(), entries: [] }),
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    expect(await screen.findByText('No results yet')).toBeTruthy();
    expect(
      screen.getByText('Run the benchmark and share your result to be the first.'),
    ).toBeTruthy();
    expect(container.querySelector('.benchmark-board-row')).toBeNull();
    expect(container.querySelector('.benchmark-rank-box')).toBeNull();
  });

  it('lists the own unshared row with a dash and where it would stand, without a rank box before the board', async () => {
    const { container } = render(BenchmarkPanel, {
      snapshot: makeSnapshot(true),
      onFetchLeaderboard: async () => board(),
    });
    expect(container.querySelector('.benchmark-rank-box')).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    await screen.findByText(/results from 22 computers/);
    const row = container.querySelector('.benchmark-board-row.current')!;
    expect(row.querySelector('.benchmark-board-rank')?.textContent).toBe('–');
    expect(within(row as HTMLElement).getByText('This computer · not shared')).toBeTruthy();
    expect(row.textContent).toMatch(/would be \d+ of 22/);
    const box = container.querySelector('.benchmark-rank-box')!;
    expect(box.textContent).toMatch(/would be \d+ of 22\s*Overall/);
  });

  it('search does not renumber and the category switch ranks inside the category', async () => {
    const { container } = render(BenchmarkPanel, {
      snapshot: makeSnapshot(true),
      onFetchLeaderboard: async () => board(),
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
    await screen.findByText(/results from 22 computers/);
    const ranks = [...container.querySelectorAll('.benchmark-board-row')].map((row) => [
      row.querySelector('.benchmark-board-headline')?.textContent,
      row.querySelector('.benchmark-board-rank')?.textContent,
    ]);
    const target = ranks.find(([, rank]) => rank && rank !== '1' && rank !== '–')!;
    await fireEvent.input(screen.getByLabelText('Search hardware'), {
      target: { value: String(target[0]).split(' ')[0] },
    });
    const found = [...container.querySelectorAll('.benchmark-board-row')].find(
      (row) => row.querySelector('.benchmark-board-headline')?.textContent === target[0],
    );
    expect(found?.querySelector('.benchmark-board-rank')?.textContent).toBe(target[1]);
    await fireEvent.click(screen.getByRole('tab', { name: 'NPU' }));
    expect(screen.getByRole('tab', { name: 'NPU' }).getAttribute('aria-selected')).toBe('true');
  });
});

describe('sharing a result', () => {
  it("asks once when a run finishes, with Don't share focused and last, and no ×", async () => {
    const onSubmitLeaderboard = vi.fn(async () => uploaded());
    await finishedRun({ onSubmitLeaderboard });
    const dialog = screen.getByRole('dialog', {
      name: 'Share this result on the public leaderboard?',
    });
    expect(dialog.textContent).toContain('Nothing has been sent. If you share');
    expect(dialog.textContent).toContain('leaderboard.localsr.com');
    const buttons = within(dialog)
      .getAllByRole('button')
      .map((b) => b.textContent?.trim());
    expect(buttons.at(-1)).toBe("Don't share");
    expect(buttons.at(-2)).toBe('Share');
    expect(buttons.some((name) => /×|Close/.test(name ?? ''))).toBe(false);
    expect(document.activeElement).toBe(
      within(dialog).getByRole('button', { name: "Don't share" }),
    );
    expect(onSubmitLeaderboard).not.toHaveBeenCalled();
  });

  it('Enter on the focused button shares nothing; the dialog is not asked again', async () => {
    const onSubmitLeaderboard = vi.fn(async () => uploaded());
    const view = await finishedRun({ onSubmitLeaderboard });
    await userEvent.keyboard('{Enter}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(onSubmitLeaderboard).not.toHaveBeenCalled();
    await view.rerender({ snapshot: makeSnapshot(true), running: false, error: 'x' });
    expect(screen.queryByRole('dialog')).toBeNull();
    // the card keeps a way to share
    expect(screen.getByRole('button', { name: 'Share this result…' })).toBeTruthy();
  });

  it('Escape shares nothing', async () => {
    const onSubmitLeaderboard = vi.fn(async () => uploaded());
    await finishedRun({ onSubmitLeaderboard });
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(onSubmitLeaderboard).not.toHaveBeenCalled();
  });

  it("Share this result… opens the same dialog again after Don't share", async () => {
    await finishedRun();
    await fireEvent.click(screen.getByRole('button', { name: "Don't share" }));
    await fireEvent.click(screen.getByRole('button', { name: 'Share this result…' }));
    expect(
      screen.getByRole('dialog', { name: 'Share this result on the public leaderboard?' }),
    ).toBeTruthy();
  });

  it('a panel opened later asks for a run that finished while it was closed, but not for an old result', async () => {
    const { trackBenchmarkRun } = await import('./lib/leaderboardShare');
    // an old result already in the snapshot at start: no question
    const old = render(BenchmarkPanel, { snapshot: makeSnapshot(true) });
    expect(screen.queryByRole('dialog')).toBeNull();
    old.unmount();
    // the window saw a run end while no panel was open
    trackBenchmarkRun(false, 0);
    trackBenchmarkRun(true, 0);
    trackBenchmarkRun(false, makeSnapshot(true).latest_benchmark?.completed_at_unix ?? 0);
    render(BenchmarkPanel, { snapshot: makeSnapshot(true) });
    expect(
      await screen.findByRole('dialog', { name: 'Share this result on the public leaderboard?' }),
    ).toBeTruthy();
  });

  it('a build without a leaderboard address does not ask when a run finishes', async () => {
    const onSubmitLeaderboard = vi.fn(async () => {
      throw { code: 'not_configured' };
    });
    const view = render(BenchmarkPanel, {
      snapshot: makeSnapshot(false),
      running: true,
      onCheckConfigured: async () => false,
      onSubmitLeaderboard,
    });
    expect(await screen.findByText('This build has no leaderboard.')).toBeTruthy();
    await view.rerender({ snapshot: makeSnapshot(true), running: false });
    expect(screen.queryByRole('button', { name: /Share this result/ })).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(onSubmitLeaderboard).not.toHaveBeenCalled();
  });

  it('a build without a leaderboard address does not ask when the panel opens after a run', async () => {
    const { trackBenchmarkRun } = await import('./lib/leaderboardShare');
    trackBenchmarkRun(false, 0);
    trackBenchmarkRun(true, 0);
    trackBenchmarkRun(false, makeSnapshot(true).latest_benchmark?.completed_at_unix ?? 0);
    render(BenchmarkPanel, {
      snapshot: makeSnapshot(true),
      onCheckConfigured: async () => false,
    });
    expect(await screen.findByText('This build has no leaderboard.')).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('does not share if the result changes while model speeds are loading', async () => {
    let resolveRows!: (value: []) => void;
    const onShareSpeeds = () =>
      new Promise<[]>((resolve) => {
        resolveRows = resolve;
      });
    const onSubmitLeaderboard = vi.fn(async () => uploaded());
    const original = makeSnapshot(true);
    const view = render(BenchmarkPanel, { snapshot: original, onShareSpeeds, onSubmitLeaderboard });
    await fireEvent.click(screen.getByRole('button', { name: 'Share this result…' }));
    const updated = makeSnapshot(true);
    updated.latest_benchmark!.completed_at_unix! += 1;
    await view.rerender({ snapshot: updated });
    resolveRows([]);
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Could not prepare the data to share.',
    );
    expect((screen.getByRole('button', { name: 'Share' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect(onSubmitLeaderboard).not.toHaveBeenCalled();
  });

  it('the readable list is built from the submission and the exact data is what is sent', async () => {
    const onSubmitLeaderboard = vi.fn(async (_body: string) => uploaded());
    await finishedRun({ onSubmitLeaderboard });
    const dialog = screen.getByRole('dialog');
    for (const label of [
      'Processor',
      'Graphics',
      'NPU',
      'Memory',
      'System',
      'LocalSR',
      'Scores',
      'Timings',
      'Run',
    ]) {
      expect(within(dialog).getByText(label)).toBeTruthy();
    }
    const toggle = within(dialog).getByRole('button', { name: /Show the exact data/ });
    expect(toggle.textContent?.trim()).toBe('Show the exact data');
    expect(toggle.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    await fireEvent.click(toggle);
    expect(toggle.textContent?.trim()).toBe('Show the exact data');
    const shown = dialog.querySelector('pre')!.textContent!;
    expect(JSON.parse(shown).schema_version).toBe(3);
    expect(JSON.parse(shown).arch_speeds).toEqual([]);
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Share' }));
    expect(onSubmitLeaderboard).toHaveBeenCalledTimes(1);
    expect(onSubmitLeaderboard.mock.calls[0][0]).toBe(shown);
  });

  it('after Share the dialog closes, the card says Shared with the rank and the board link', async () => {
    const onSubmitLeaderboard = vi.fn(async () =>
      uploaded({ entries: [...v4(serverAnswer.post.entries), ownEntry()] }),
    );
    const { container } = await finishedRun({ onSubmitLeaderboard });
    await fireEvent.click(screen.getByRole('button', { name: 'Share' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const shared = screen.getByRole('button', { name: 'Shared' }) as HTMLButtonElement;
    expect(shared.disabled).toBe(true);
    expect(screen.getAllByRole('button', { name: 'Open the full board' }).length).toBeGreaterThan(
      0,
    );
    expect(container.querySelector('.benchmark-rank-box')?.textContent).toMatch(
      /\d+ of 23\s*Overall/,
    );
    expect(container.querySelector('.benchmark-board-row.current')).toBeTruthy();
    // the record stays for the next start
    expect(JSON.parse(localStorage.getItem('localsr.benchmark.uploaded.v1')!).rank).toBe(9);
  });

  it('after sharing run A, a new run B in the same panel is not shown as shared and has no rank from A', async () => {
    const onSubmitLeaderboard = vi.fn(async (_body: string) =>
      uploaded({ entries: [...v4(serverAnswer.post.entries), ownEntry()] }),
    );
    const view = await finishedRun({ onSubmitLeaderboard });
    await waitFor(() =>
      expect((screen.getByRole('button', { name: 'Share' }) as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    await fireEvent.click(screen.getByRole('button', { name: 'Share' }));
    await waitFor(() => expect(onSubmitLeaderboard).toHaveBeenCalledTimes(1));
    await screen.findByRole('button', { name: 'Shared' });

    await view.rerender({ snapshot: makeSnapshot(true), running: true, onSubmitLeaderboard });
    const runB = makeSnapshot(true);
    runB.latest_benchmark!.completed_at_unix = 1796440000;
    await view.rerender({ snapshot: runB, running: false, onSubmitLeaderboard });

    expect(screen.queryByRole('button', { name: 'Shared' })).toBeNull();
    expect(
      screen.getByRole('dialog', { name: 'Share this result on the public leaderboard?' }),
    ).toBeTruthy();
    await fireEvent.click(screen.getByRole('button', { name: "Don't share" }));
    expect(screen.getByRole('button', { name: 'Share this result…' })).toBeTruthy();
    expect(view.container.querySelector('.benchmark-rank-box')?.textContent).toMatch(/would be/);
  });

  it('a failed send stays in the dialog with the spec sentences', async () => {
    const onSubmitLeaderboard = vi.fn(
      async (_body: string): Promise<ReturnType<typeof uploaded>> => {
        throw { code: 'unreachable' };
      },
    );
    const { container } = await finishedRun({ onSubmitLeaderboard });
    await fireEvent.click(screen.getByRole('button', { name: 'Share' }));
    expect(
      await screen.findByText('Could not confirm whether the result was shared.'),
    ).toBeTruthy();
    expect(container.textContent).not.toMatch(/\[object|Error:/);
    expect(container.textContent).not.toContain('Nothing has been sent.');
    onSubmitLeaderboard.mockImplementation(async () => {
      throw { code: 'busy' };
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('The leaderboard is busy. Try again later.')).toBeTruthy();
    onSubmitLeaderboard.mockImplementation(async () => {
      throw { code: 'refused', detail: 'Rejected: nope' };
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Share' }));
    expect(await screen.findByText(/The leaderboard did not accept this result\./)).toBeTruthy();
    await fireEvent.click(screen.getByRole('button', { name: 'Details' }));
    expect(screen.getByText('Rejected: nope')).toBeTruthy();
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('a result that may not be shared gets no dialog, a disabled button and the reason', async () => {
    const snap = makeSnapshot(true);
    snap.latest_benchmark!.stable = false;
    snap.latest_benchmark!.cv_percent = 12;
    snap.latest_benchmark?.device_results?.forEach((row) => (row.cv_percent = 12));
    const view = render(BenchmarkPanel, { snapshot: makeSnapshot(false), running: true });
    await view.rerender({ snapshot: snap, running: false });
    expect(screen.queryByRole('dialog')).toBeNull();
    const button = screen.getByRole('button', { name: 'Share this result…' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toMatch(/variance/);
    expect(view.container.querySelector('.benchmark-share-reason')?.textContent).toMatch(
      /variance/,
    );
  });
});

it('does not retry a failed board request when the panel is reopened', async () => {
  const onFetchLeaderboard = vi.fn(async () => {
    throw { code: 'unreachable' };
  });
  const first = render(BenchmarkPanel, { snapshot: makeSnapshot(false), onFetchLeaderboard });
  await fireEvent.click(screen.getByRole('button', { name: 'Load the board' }));
  await screen.findByText('Could not reach the leaderboard. Check your connection.');
  first.unmount();
  render(BenchmarkPanel, { snapshot: makeSnapshot(false), onFetchLeaderboard });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Load the board' })).toBeTruthy());
  expect(onFetchLeaderboard).toHaveBeenCalledTimes(1);
});

describe('GPU-only local benchmark option', () => {
  it('shows the All devices / GPU only choice only when a non-CPU accelerator exists', async () => {
    const cpuOnly = makeSnapshot(false);
    cpuOnly.capabilities.devices = cpuOnly.capabilities.devices.filter((d) => d.type === 'cpu');
    const first = render(BenchmarkPanel, { snapshot: cpuOnly });
    expect(screen.queryByRole('group', { name: 'Benchmark devices' })).toBeNull();
    first.unmount();

    render(BenchmarkPanel, { snapshot: makeSnapshot(false) });
    const group = screen.getByRole('group', { name: 'Benchmark devices' });
    const allBtn = within(group).getByRole('button', { name: 'All devices' });
    const gpuBtn = within(group).getByRole('button', { name: 'GPU only' });
    expect(allBtn.getAttribute('aria-pressed')).toBe('true');
    expect(gpuBtn.getAttribute('aria-pressed')).toBe('false');

    await fireEvent.click(gpuBtn);
    expect(gpuBtn.getAttribute('aria-pressed')).toBe('true');
    expect(localStorage.getItem('localsr.benchmark.gpu-only')).toBe('true');
    expect(screen.getByText(/Skips the timed CPU passes/)).toBeTruthy();
  });

  it('shows GPU/NPU scores, hides the share dialog, and disables leaderboard sharing on a GPU-only result', async () => {
    const snap = makeSnapshot(true);
    snap.latest_benchmark = {
      ...snap.latest_benchmark!,
      gpu_only: true,
      workload_check: 'gpu_only',
      device_results: snap
        .latest_benchmark!.device_results!.filter(
          (row) => row.device_type !== 'cpu' && row.preset !== 'cleanup',
        )
        .map((row) => ({ ...row, matched_cpu: null, psnr_db: null })),
    };

    const view = render(BenchmarkPanel, { snapshot: makeSnapshot(false), running: true });
    await view.rerender({ snapshot: snap, running: false });

    expect(screen.queryByRole('dialog')).toBeNull();
    expect(view.container.querySelector('.benchmark-hero-score')?.textContent?.trim()).toBe('—');
    const accelGrid = view.container.querySelector('.benchmark-accel-grid') as HTMLElement;
    expect(within(accelGrid).getByText('1,045')).toBeTruthy();
    expect(within(accelGrid).getByText('1,091')).toBeTruthy();
    expect(
      accelGrid
        .querySelector('.benchmark-accel-card.absent .benchmark-accel-score')
        ?.textContent?.trim(),
    ).toBe('—');

    const shareBtn = screen.getByRole('button', {
      name: 'Share this result…',
    }) as HTMLButtonElement;
    expect(shareBtn.disabled).toBe(true);
    expect(view.container.querySelector('.benchmark-share-reason')?.textContent).toContain(
      'Leaderboard scores require a full CPU and GPU run',
    );
  });

  it('caps displayed running percentage at 99% while passes are still in flight', () => {
    const snap = makeSnapshot(false);
    snap.runtime.progress = 99.7;
    snap.runtime.benchmark = { phase: 'best', phases: [{ id: 'best', state: 'running' }] };
    render(BenchmarkPanel, { snapshot: snap, running: true });
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('99');
    expect(screen.getByText(/99%/)).toBeTruthy();
  });

  it('hides the GPU-only scope toggle when connected to an older 0.8.0 v4 engine without benchmark_gpu_only', () => {
    const snap = makeSnapshot(false);
    snap.engine = {
      protocol_version: 1,
      minimum_protocol_version: 1,
      engine_id: 'fixture',
      engine_version: '0.8.0-beta',
      features: ['benchmark_v1', 'benchmark_v4'],
      model_formats: [],
      video_engines: [],
    } as unknown as AppSnapshot['engine'];
    render(BenchmarkPanel, { snapshot: snap });
    expect(screen.queryByRole('group', { name: 'Benchmark devices' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'GPU only' })).toBeNull();
  });
});
