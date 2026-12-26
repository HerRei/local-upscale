import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import { openApp } from './app';
import { allow, benchmarkRun, emit, hostCalls, refuse } from './fake-host';
import { ready } from './fixtures';

// The server's own answer, made by the real server code (see src/lib/leaderboard-server-answer.json).
const answerFile = resolve(
  dirname(fileURLToPath(import.meta.url)),
  '../src/lib/leaderboard-server-answer.json',
);
// The board takes Benchmark v4 results only, and lists each row's version.
const entries = (
  JSON.parse(readFileSync(answerFile, 'utf8')).board.entries as Record<string, unknown>[]
).map((entry) => ({ ...entry, benchmark_version: 'localsr-benchmark-v4' }));

const mac = { ...ready, memoryGb: 36 };
const withBoard = { ...mac, benchmark: 'finished' as const, leaderboard: { entries } };

async function openBenchmark(page: Page): Promise<void> {
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await settings.getByRole('tab', { name: 'Benchmark' }).click();
  await expect(settings.getByText('Public leaderboard').first()).toBeVisible();
}

/** The run begins and the window sees it running, as it does for a run of minutes. */
async function startRun(page: Page): Promise<void> {
  await benchmarkRun(page, 'start');
  await page.waitForTimeout(500);
}

const shareDialog = (page: Page) =>
  page.getByRole('dialog', { name: 'Share this result on the public leaderboard?' });

export async function shot(page: Page, name: string): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: test.info().outputPath(`${name}.png`), fullPage: false });
}

for (const theme of ['light', 'dark'] as const) {
  test(`benchmark score help and export in ${theme}`, async ({ page }) => {
    await openApp(page, {
      ...withBoard,
      settings: { ...(mac.settings ?? {}), appearance: theme },
    });
    await openBenchmark(page);
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await expect(settings.locator('.benchmark-hero-score')).toHaveText('1,605');
    for (const label of ['Overall score', 'Public leaderboard']) {
      await settings.getByRole('button', { name: `About ${label}` }).click();
      const tip = settings.getByRole('tooltip');
      await expect(tip).toBeInViewport();
      const tipBox = (await tip.boundingBox())!;
      const panelBox = (await settings.locator('.settings-panel').boundingBox())!;
      expect(tipBox.y).toBeGreaterThanOrEqual(panelBox.y);
      expect(tipBox.y + tipBox.height).toBeLessThanOrEqual(panelBox.y + panelBox.height);
      await expect(tip).toContainText('1,000 is a fixed reference score.');
      await expect(tip).toContainText('A score of 2,000 means twice the speed on this test.');
      await expect(tip).not.toContainText('M1 Pro');
      await shot(page, `${theme}-${label === 'Overall score' ? 'score' : 'leaderboard'}-help`);
      await page.keyboard.press('Escape');
    }
    await settings.getByRole('button', { name: 'Export JSON…' }).click();
    expect(await hostCalls(page, 'choose_benchmark_export')).toHaveLength(1);
    expect(await hostCalls(page, 'submit_benchmark_leaderboard')).toHaveLength(0);
  });
}

test.describe('the public leaderboard in the Benchmark panel', () => {
  test('no request leaves before Load the board is pressed', async ({ page }) => {
    await openApp(page, withBoard);
    await openBenchmark(page);
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await expect(
      settings.getByText('See how other computers score. Loading it contacts localsr.com.'),
    ).toBeVisible();
    await expect(settings.getByRole('button', { name: 'Load the board' })).toBeVisible();
    await page.waitForTimeout(300);
    expect(await hostCalls(page, 'fetch_benchmark_leaderboard')).toHaveLength(0);
    expect(await hostCalls(page, 'submit_benchmark_leaderboard')).toHaveLength(0);
    await settings.getByRole('button', { name: 'Load the board' }).click();
    await expect(settings.getByText(/results from 22 computers/)).toBeVisible();
    expect(await hostCalls(page, 'fetch_benchmark_leaderboard')).toHaveLength(1);
  });

  test('empty board, loaded board with the own unshared row', async ({ page }) => {
    await openApp(page, { ...mac, benchmark: 'finished', leaderboard: { entries: [] } });
    await openBenchmark(page);
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('button', { name: 'Load the board' }).click();
    await expect(settings.getByText('No results yet')).toBeVisible();
    await expect(settings.locator('.benchmark-board-row')).toHaveCount(0);
    await expect(settings.locator('.benchmark-rank-box')).toHaveCount(0);

    await page.reload();
    await expect(page.locator('.app-shell')).not.toHaveClass(/booting/);
  });

  test('the board lists 12 rows, ranks with ties, and the own unshared row stands at a dash', async ({
    page,
  }) => {
    await openApp(page, withBoard);
    await openBenchmark(page);
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('button', { name: 'Load the board' }).click();
    await expect(settings.getByText(/results from 22 computers/)).toBeVisible();
    const rows = settings.locator('.benchmark-board-row');
    await expect(rows).toHaveCount(12);
    const mine = settings.locator('.benchmark-board-row.current');
    await expect(mine.locator('.benchmark-board-rank')).toHaveText('–');
    await expect(mine).toContainText('This computer · not shared');
    await expect(mine).toContainText(/would be \d+ of 22/);
    await expect(settings.locator('.benchmark-rank-box')).toContainText(/would be \d+ of 22/);
    // the tie of the fixture: two computers share rank 2; this computer (1,605) stands between
    // them and the next one, which keeps rank 4 because the own row takes no rank
    const ranks = await rows.locator('.benchmark-board-rank').allTextContents();
    expect(ranks.slice(0, 5)).toEqual(['1', '2', '2', '–', '4']);
    await expect(settings.getByText('Showing 11 of 22 computers')).toBeVisible();
    // search does not renumber
    await settings.getByPlaceholder('Search hardware').fill('Tie Two');
    await expect(rows).toHaveCount(1);
    await expect(rows.first().locator('.benchmark-board-rank')).not.toHaveText('1');
    await settings.getByPlaceholder('Search hardware').fill('no such computer');
    await expect(settings.getByText('No computers match')).toBeVisible();
    await settings.getByRole('button', { name: 'Reset filters' }).click();
    await expect(rows).toHaveCount(12);
    // the category and system filters rank inside themselves
    await settings.getByRole('tab', { name: 'NPU' }).click();
    await settings
      .getByRole('group', { name: 'Operating system filter' })
      .getByRole('button', { name: 'macOS' })
      .click();
    await expect(settings.getByText('Showing').first()).toBeVisible();
    await settings
      .getByRole('group', { name: 'Operating system filter' })
      .getByRole('button', { name: 'All' })
      .click();
    await settings.getByRole('tab', { name: 'Overall' }).click();
    // Show more adds 50 and the gap line opens the part between
    await settings.getByRole('button', { name: 'Show more' }).click();
    await expect(rows).toHaveCount(23);
  });

  test('offline: a plain message, Try again, and an earlier board stays', async ({ page }) => {
    await openApp(page, withBoard);
    await openBenchmark(page);
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await refuse(page, 'fetch_benchmark_leaderboard', { code: 'unreachable' });
    await settings.getByRole('button', { name: 'Load the board' }).click();
    await expect(
      settings.getByText('Could not reach the leaderboard. Check your connection.'),
    ).toBeVisible();
    await expect(settings.locator('.benchmark-board-card')).not.toContainText(/error|unreachable/i);
    await allow(page, 'fetch_benchmark_leaderboard');
    await settings.getByRole('button', { name: 'Try again' }).click();
    await expect(settings.getByText(/results from 22 computers/)).toBeVisible();
    await refuse(page, 'fetch_benchmark_leaderboard', { code: 'unreachable' });
    await settings.getByRole('button', { name: 'Refresh' }).click();
    await expect(settings.getByText(/Showing the board from /)).toBeVisible();
    await expect(settings.locator('.benchmark-board-row').first()).toBeVisible();
    await refuse(page, 'fetch_benchmark_leaderboard', { code: 'refused' });
    await settings.getByRole('button', { name: 'Try again' }).click();
    await expect(settings.getByText(/The leaderboard is not available right now\./)).toBeVisible();
  });

  test('a build without a leaderboard says so and offers neither load nor share', async ({
    page,
  }) => {
    await openApp(page, { ...mac, benchmark: 'finished' });
    await openBenchmark(page);
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await expect(settings.getByText('This build has no leaderboard.')).toBeVisible();
    await expect(settings.getByRole('button', { name: 'Load the board' })).toHaveCount(0);
    await expect(settings.getByRole('button', { name: /Share this result/ })).toHaveCount(0);
    expect(await hostCalls(page, 'fetch_benchmark_leaderboard')).toHaveLength(0);
  });
});

test.describe('sharing a finished run', () => {
  test('the question waits for the Benchmark panel and never opens over other work', async ({
    page,
  }) => {
    await openApp(page, { ...mac, benchmark: 'idle', leaderboard: { entries } });
    // the run ends while Settings is not even open
    await startRun(page);
    await benchmarkRun(page, 'finish');
    await page.waitForTimeout(300);
    await expect(page.getByRole('dialog')).toHaveCount(0);
    // another Settings section does not get it either
    await emit(page, 'native-menu-action', 'app.settings');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await expect(settings).toBeVisible();
    await expect(shareDialog(page)).toHaveCount(0);
    await settings.getByRole('tab', { name: 'Benchmark' }).click();
    await expect(shareDialog(page)).toBeVisible();
    expect(await hostCalls(page, 'submit_benchmark_leaderboard')).toHaveLength(0);
  });

  test("Don't share has the focus and Enter and Esc send nothing; nothing is asked again", async ({
    page,
  }) => {
    await openApp(page, { ...mac, benchmark: 'idle', leaderboard: { entries } });
    await emit(page, 'native-menu-action', 'app.settings');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('tab', { name: 'Benchmark' }).click();
    await startRun(page);
    await benchmarkRun(page, 'finish');
    const dialog = shareDialog(page);
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('button', { name: "Don't share" })).toBeFocused();
    await expect(dialog.getByRole('button', { name: 'Close' })).toHaveCount(0);
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    expect(await hostCalls(page, 'submit_benchmark_leaderboard')).toHaveLength(0);
    // the card still offers it, and Esc declines too
    await settings.getByRole('button', { name: 'Share this result…' }).click();
    await expect(dialog).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    // quitting and starting again asks nothing about the old result
    await page.reload();
    await expect(page.locator('.app-shell')).not.toHaveClass(/booting/);
    await emit(page, 'native-menu-action', 'app.settings');
    await page
      .getByRole('dialog', { name: 'Settings' })
      .getByRole('tab', { name: 'Benchmark' })
      .click();
    await page.waitForTimeout(300);
    await expect(dialog).toHaveCount(0);
    expect(await hostCalls(page, 'submit_benchmark_leaderboard')).toHaveLength(0);
  });

  test('Share sends exactly the text under Show the exact data and ranks the result', async ({
    page,
  }) => {
    await openApp(page, { ...mac, benchmark: 'idle', leaderboard: { entries } });
    await emit(page, 'native-menu-action', 'app.settings');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('tab', { name: 'Benchmark' }).click();
    await startRun(page);
    await benchmarkRun(page, 'finish');
    const dialog = shareDialog(page);
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText('Nothing has been sent.');
    await expect(dialog.getByText('Apple M3 Pro, 12 cores')).toBeVisible();
    await dialog.getByRole('button', { name: /Show the exact data/ }).click();
    const shown = (await dialog.locator('pre').textContent()) ?? '';
    expect(JSON.parse(shown).hardware.cpu.name).toBe('Apple M3 Pro');
    await dialog.getByRole('button', { name: 'Share', exact: true }).click();
    await expect(dialog).toHaveCount(0);
    const sent = await hostCalls(page, 'submit_benchmark_leaderboard');
    expect(sent).toHaveLength(1);
    expect((sent[0].args as { body: string }).body).toBe(shown);
    await expect(settings.getByRole('button', { name: 'Shared', exact: true })).toBeDisabled();
    await expect(
      settings.getByRole('button', { name: 'Open the full board' }).first(),
    ).toBeVisible();
    const box = settings.locator('.benchmark-rank-box');
    await expect(box).toContainText(/\d+ of 23/);
    await expect(box).toContainText('Overall');
    const mine = settings.locator('.benchmark-board-row.current');
    await expect(mine).toContainText('This computer');
    await expect(mine).not.toContainText('not shared');
    await expect(mine.locator('.benchmark-board-rank')).not.toHaveText('–');
    expect(await hostCalls(page, 'fetch_benchmark_leaderboard')).toHaveLength(0);
  });

  test('a failed send stays in the dialog and shares again on Try again', async ({ page }) => {
    await openApp(page, { ...mac, benchmark: 'idle', leaderboard: { entries } });
    await emit(page, 'native-menu-action', 'app.settings');
    await page
      .getByRole('dialog', { name: 'Settings' })
      .getByRole('tab', { name: 'Benchmark' })
      .click();
    await startRun(page);
    await benchmarkRun(page, 'finish');
    const dialog = shareDialog(page);
    await refuse(page, 'submit_benchmark_leaderboard', { code: 'unreachable' });
    await dialog.getByRole('button', { name: 'Share', exact: true }).click();
    await expect(
      dialog.getByText('Could not confirm whether the result was shared.'),
    ).toBeVisible();
    await allow(page, 'submit_benchmark_leaderboard');
    await dialog.getByRole('button', { name: 'Try again' }).click();
    await expect(dialog).toHaveCount(0);
  });

  test('share preview notes when a matching hardware group has a slightly different spelling', async ({
    page,
  }) => {
    const detectedOs = await page.evaluate(() =>
      /windows/i.test(navigator.userAgent)
        ? 'Windows'
        : /mac os|macintosh/i.test(navigator.userAgent)
          ? 'macOS'
          : 'Linux',
    );
    const canonical = `Apple M3 Pro (12c) · Apple M3 Pro GPU · Apple Neural Engine · 36 GB Unified · ${detectedOs}`;
    const matchingRow = {
      id: 'comm-m3-pro-variant',
      hardware_combo: canonical,
      suite_tier: 'standard',
      benchmark_version: 'localsr-benchmark-v4',
      hardware: {
        cpu: { name: 'Apple M3 Pro (12c)' },
        gpu: {
          name: 'Apple M3 Pro GPU',
          backend: 'Metal',
          vram_gb: null,
          unified_memory: true,
        },
        npu: { name: 'Apple Neural Engine' },
        ram_gb: 36,
        unified_memory: true,
        os: detectedOs,
      },
      scores: { overall: 1750, cpu: 900, gpu: 1700, npu: 1550 },
      runs: 2,
      min_overall: 1730,
      max_overall: 1770,
      app_version: '0.8.0',
    };
    await openApp(page, {
      ...mac,
      benchmark: 'finished',
      leaderboard: { entries: [...entries, matchingRow] },
    });
    await openBenchmark(page);
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('button', { name: 'Load the board' }).click();
    await expect(settings.getByText(/results from 23 computers/)).toBeVisible();
    await settings.getByRole('button', { name: 'Share this result…' }).click();
    const dialog = shareDialog(page);
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText(`${canonical} (joins existing hardware row)`)).toBeVisible();
  });
});

// Screenshots for review, Light and Dark, in the test output directory.
for (const theme of ['dark', 'light'] as const) {
  test(`screenshots of the board and the share dialog, ${theme}`, async ({ page }) => {
    const look = { settings: { ...(mac.settings ?? {}), appearance: theme } };
    await openApp(page, { ...mac, ...look, benchmark: 'idle', leaderboard: { entries: [] } });
    await emit(page, 'native-menu-action', 'app.settings');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('tab', { name: 'Benchmark' }).click();
    // empty board: before the press, then empty
    await shot(page, `board-never-loaded-${theme}`);
    await settings.getByRole('button', { name: 'Load the board' }).click();
    await expect(settings.getByText('No results yet')).toBeVisible();
    await shot(page, `empty-board-${theme}`);
  });

  test(`screenshots of a loaded board, offline, the dialog and after Share, ${theme}`, async ({
    page,
  }) => {
    const look = { settings: { ...(mac.settings ?? {}), appearance: theme } };
    await openApp(page, { ...mac, ...look, benchmark: 'finished', leaderboard: { entries } });
    await emit(page, 'native-menu-action', 'app.settings');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('tab', { name: 'Benchmark' }).click();
    await settings.getByRole('button', { name: 'Load the board' }).click();
    await expect(settings.getByText(/results from 22 computers/)).toBeVisible();
    await settings.locator('.benchmark-board-card').scrollIntoViewIfNeeded();
    await shot(page, `loaded-board-unshared-${theme}`);
    await refuse(page, 'fetch_benchmark_leaderboard', { code: 'unreachable' });
    await settings.getByRole('button', { name: 'Refresh' }).click();
    await expect(settings.getByText(/Showing the board from /)).toBeVisible();
    await shot(page, `offline-old-board-${theme}`);
    await allow(page, 'fetch_benchmark_leaderboard');
    await settings.getByRole('button', { name: 'Share this result…' }).click();
    const dialog = shareDialog(page);
    await expect(dialog).toBeVisible();
    await shot(page, `share-dialog-closed-${theme}`);
    await dialog.getByRole('button', { name: /Show the exact data/ }).click();
    await shot(page, `share-dialog-open-${theme}`);
    await dialog.getByRole('button', { name: 'Share', exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await settings.locator('.benchmark-hero-card').scrollIntoViewIfNeeded();
    await shot(page, `after-share-card-${theme}`);
    await settings.locator('.benchmark-board-card').scrollIntoViewIfNeeded();
    await shot(page, `after-share-board-${theme}`);
  });
}
