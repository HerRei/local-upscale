// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import BenchmarkPanel from './BenchmarkPanel.svelte';
import { demoSnapshot } from './lib/demo';
import serverAnswer from './lib/leaderboard-server-answer.json';
import { forgetBenchmarkAsks } from './lib/leaderboardShare';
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

const board = () => ({
  status: 'ok' as const,
  message: '',
  entries: serverAnswer.board.entries,
  total_runs: serverAnswer.board.total_runs,
  updated_at: '2026-12-12T14:00:00Z',
  leaderboard_url: 'https://leaderboard.localsr.com/',
});
/** The board's row of this computer, as the server lists the hardware after the result is shared. */
const ownEntry = () => ({
  id: 'comm-own',
  hardware_combo:
    'Apple M1 Pro · Apple M1 Pro (Metal) · Apple Neural Engine · 16 GB Unified · Linux',
  suite_tier: 'quick',
  hardware: {
    cpu: { name: 'Apple M1 Pro' },
    gpu: { name: 'Apple M1 Pro', backend: 'Metal', vram_gb: null, unified_memory: true },
    npu: { name: 'Apple Neural Engine' },
    ram_gb: 16,
    unified_memory: true,
    os: 'Linux',
  },
  scores: { overall: 1091, cpu: 500, gpu: 1000, npu: 1091 },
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

describe('BenchmarkPanel', () => {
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
      await fireEvent.focus(screen.getByRole('button', { name: `About ${label}` }));
      const tip = screen.getByRole('tooltip');
      expect(tip.textContent).toContain('1,000 is a fixed reference score.');
      expect(tip.textContent).toContain('A score of 2,000 means twice the speed on this test.');
      expect(tip.textContent).not.toContain('M1 Pro');
      await fireEvent.blur(screen.getByRole('button', { name: `About ${label}` }));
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
    expect(dialog.textContent).toContain('Nothing has been sent.');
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
    await fireEvent.click(within(dialog).getByRole('button', { name: /Show the exact data/ }));
    const shown = dialog.querySelector('pre')!.textContent!;
    expect(JSON.parse(shown).schema_version).toBe(1);
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Share' }));
    expect(onSubmitLeaderboard).toHaveBeenCalledTimes(1);
    expect(onSubmitLeaderboard.mock.calls[0][0]).toBe(shown);
  });

  it('after Share the dialog closes, the card says Shared with the rank and the board link', async () => {
    const onSubmitLeaderboard = vi.fn(async () =>
      uploaded({ entries: [...serverAnswer.post.entries, ownEntry()] }),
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
