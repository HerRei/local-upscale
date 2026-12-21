import { expect, test, type Page } from '@playwright/test';
import { openApp } from './app';
import { benchmarkRun, emit, failDownload, finishDownload, hostCalls } from './fake-host';
import { ready } from './fixtures';

const quick = 'localsr_quick_x4_v1';
async function openBenchmark(page: Page): Promise<void> {
  await emit(page, 'native-menu-action', 'app.settings');
  await page
    .getByRole('dialog', { name: 'Settings' })
    .getByRole('tab', { name: 'Benchmark' })
    .click();
}
const panel = (page: Page) => page.getByRole('dialog', { name: 'Settings' });
const downloadButton = (page: Page) =>
  panel(page).getByRole('button', { name: /^Download .+, then run$/ });
async function requestId(page: Page, index: number): Promise<string> {
  await expect
    .poll(async () => (await hostCalls(page, 'download_model')).length)
    .toBeGreaterThan(index);
  return String((await hostCalls(page, 'download_model'))[index].args.modelId);
}

test('offers one-press preset download from Settings', async ({ page }) => {
  await openApp(page, { ...ready, concurrentDownloads: true });
  await openBenchmark(page);
  await expect(downloadButton(page)).toBeEnabled();
});

test('one press downloads missing models then runs once; only added models can be removed', async ({
  page,
}) => {
  await openApp(page, {
    ...ready,
    concurrentDownloads: true,
    benchmark: 'idle',
    leaderboard: { entries: [] },
  });
  await openBenchmark(page);
  await downloadButton(page).click();
  const id = await requestId(page, 0);
  await expect(downloadButton(page)).toBeDisabled();
  expect(id).not.toBe(quick);
  await expect(panel(page).getByText(/Downloading .+…/)).toBeVisible();
  await finishDownload(page, id);
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
  expect(await hostCalls(page, 'download_model')).toHaveLength(1);
  expect(await hostCalls(page, 'remove_model')).toHaveLength(0);
  await benchmarkRun(page, 'finish');
  const share = page.getByRole('dialog', { name: 'Share this result on the public leaderboard?' });
  await expect(share).toBeVisible();
  await expect(panel(page).getByText('Downloaded for this test:', { exact: false })).toHaveCount(0);
  await share.getByRole('button', { name: /don.t share/i }).click();
  await expect(panel(page).getByText('Downloaded for this test:', { exact: false })).toBeVisible();
  await panel(page).getByRole('button', { name: 'Remove them' }).click();
  await expect.poll(async () => (await hostCalls(page, 'remove_model')).length).toBe(1);
  expect((await hostCalls(page, 'remove_model'))[0].args.modelId).toBe(id);
});

test('cancel during download starts nothing and retry succeeds', async ({ page }) => {
  await openApp(page, { ...ready, concurrentDownloads: true });
  await openBenchmark(page);
  await downloadButton(page).click();
  await requestId(page, 0);
  await panel(page).getByRole('button', { name: 'Cancel download' }).click();
  await expect(downloadButton(page)).toBeEnabled();
  expect(await hostCalls(page, 'start_benchmark')).toHaveLength(0);
  await downloadButton(page).click();
  const id = await requestId(page, 1);
  await failDownload(page, id, 'offline', { reason: 'offline' });
  await expect(
    panel(page).getByText(
      'Could not reach the model server. Check your connection, or a firewall or antivirus that blocks it.',
    ),
  ).toBeVisible();
  await panel(page).getByRole('button', { name: 'Try again' }).click();
  await requestId(page, 2);
  await finishDownload(page, id);
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
});

test('installed-only test does not download', async ({ page }) => {
  await openApp(page, { ...ready, concurrentDownloads: true });
  await openBenchmark(page);
  await panel(page).getByRole('button', { name: 'Run with what is installed' }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
});

test('fresh install downloads both models and handles partial remove failure', async ({ page }) => {
  await openApp(page, {
    ...ready,
    installed: [],
    concurrentDownloads: true,
    benchmark: 'idle',
    leaderboard: { entries: [] },
  });
  await openBenchmark(page);
  await downloadButton(page).click();
  const first = await requestId(page, 0);
  await finishDownload(page, first);
  const second = await requestId(page, 1);
  expect(second).not.toBe(first);
  expect(await hostCalls(page, 'start_benchmark')).toHaveLength(0);
  await finishDownload(page, second);
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
  await benchmarkRun(page, 'finish');
  const share = page.getByRole('dialog', { name: 'Share this result on the public leaderboard?' });
  await expect(share).toBeVisible();
  await share.getByRole('button', { name: "Don't share" }).click();
  await expect(panel(page).getByRole('button', { name: 'Remove them' })).toBeVisible();
  await page.evaluate((id) => {
    const host = (window as any).__fakeHost;
    host.failRemoveId = id;
  }, second);
  await panel(page).getByRole('button', { name: 'Remove them' }).click();
  await expect(panel(page).getByText(/Could not remove/)).toBeVisible();
  expect((await hostCalls(page, 'remove_model')).map((call) => call.args.modelId)).toEqual([
    first,
    second,
  ]);
  await page.evaluate(() => {
    (window as any).__fakeHost.failRemoveId = '';
  });
  await panel(page).getByRole('button', { name: 'Remove them' }).click();
  await expect.poll(async () => (await hostCalls(page, 'remove_model')).length).toBe(3);
  expect((await hostCalls(page, 'remove_model'))[2].args.modelId).toBe(second);
});

test('terms open the model library without downloading', async ({ page }) => {
  await openApp(page, {
    ...ready,
    installed: [],
    concurrentDownloads: true,
    termsRequired: [quick],
  });
  await openBenchmark(page);
  await downloadButton(page).click();
  await expect(page.getByRole('dialog', { name: 'Model library' })).toBeVisible();
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
  expect(await hostCalls(page, 'start_benchmark')).toHaveLength(0);
});

test('restart retains only the saved model ids and Keep removes no files', async ({ page }) => {
  await page.addInitScript(
    (id) => localStorage.setItem('localsr.benchmark.added-models.v1', JSON.stringify([id])),
    quick,
  );
  await openApp(page, { ...ready, benchmark: 'finished' });
  await openBenchmark(page);
  await expect(panel(page).getByText('Downloaded for this test:', { exact: false })).toContainText(
    'LocalSR Photo S',
  );
  await panel(page).getByRole('button', { name: 'Keep', exact: true }).click();
  await expect(panel(page).getByText('Downloaded for this test:', { exact: false })).toHaveCount(0);
  expect(await hostCalls(page, 'remove_model')).toHaveLength(0);
});

test('a second window restores the actual saved offer', async ({ page, context }) => {
  await openApp(page, { ...ready, concurrentDownloads: true, benchmark: 'idle' });
  await openBenchmark(page);
  await downloadButton(page).click();
  const id = await requestId(page, 0);
  await finishDownload(page, id);
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
  const secondPage = await context.newPage();
  await openApp(secondPage, { ...ready, installed: [quick, id], benchmark: 'finished' });
  await openBenchmark(secondPage);
  await expect(
    panel(secondPage).getByText('Downloaded for this test:', { exact: false }),
  ).toBeVisible();
  expect(await hostCalls(secondPage, 'remove_model')).toHaveLength(0);
});

test('a normal job using the model clears the offer', async ({ page }) => {
  await page.addInitScript(
    (id) => localStorage.setItem('localsr.benchmark.added-models.v1', JSON.stringify([id])),
    quick,
  );
  await openApp(page, {
    ...ready,
    benchmark: 'finished',
    settings: { ...ready.settings, output_directory: '/tmp' },
  });
  await page.getByRole('button', { name: 'Upscale', exact: true }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  await expect
    .poll(async () =>
      page.evaluate(() => localStorage.getItem('localsr.benchmark.added-models.v1')),
    )
    .toBe('[]');
});

test('an external download blocks the flow and is never cancelled', async ({ page }) => {
  await openApp(page, { ...ready, concurrentDownloads: true });
  await page.evaluate(() => {
    const bridge = (
      window as unknown as {
        __TAURI_INTERNALS__: { invoke: (name: string, args: object) => Promise<void> };
      }
    ).__TAURI_INTERNALS__;
    void bridge
      .invoke('download_model', { modelId: 'nafnet_reds_deblur', acceptedTerms: false })
      .catch(() => {});
  });
  await expect.poll(async () => (await hostCalls(page, 'download_model')).length).toBe(1);
  await openBenchmark(page);
  await expect(downloadButton(page)).toBeDisabled();
  await expect(
    panel(page).getByText('Wait for the current model download to finish before benchmarking.'),
  ).toBeVisible();
  expect(await hostCalls(page, 'cancel_download')).toHaveLength(0);
  expect(await hostCalls(page, 'start_benchmark')).toHaveLength(0);
});

test('current work blocks setup and removal', async ({ page }) => {
  await page.addInitScript(
    (id) => localStorage.setItem('localsr.benchmark.added-models.v1', JSON.stringify([id])),
    quick,
  );
  await openApp(page, { ...ready, benchmark: 'finished', running: true, modelsInQueue: [] });
  await openBenchmark(page);
  await expect(downloadButton(page)).toBeDisabled();
  await expect(panel(page).getByRole('button', { name: 'Remove them' })).toBeDisabled();
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
  expect(await hostCalls(page, 'remove_model')).toHaveLength(0);
});

test('legacy performance dialog offers the same download', async ({ page }) => {
  await openApp(page, { ...ready, concurrentDownloads: true });
  await emit(page, 'native-menu-action', 'view.performance');
  const dialog = page.getByRole('dialog', { name: 'Performance & Diagnostics' });
  await expect(dialog.getByRole('button', { name: /^Download .+, then run$/ })).toBeEnabled();
  await dialog.getByRole('button', { name: /^Download .+, then run$/ }).click();
  const id = await requestId(page, 0);
  await finishDownload(page, id);
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
});

for (const theme of ['light', 'dark'] as const) {
  test(`benchmark download and removal in ${theme} @visual`, async ({ page }) => {
    await page.addInitScript(
      (id) => localStorage.setItem('localsr.benchmark.added-models.v1', JSON.stringify([id])),
      quick,
    );
    await openApp(page, {
      ...ready,
      benchmark: 'finished',
      settings: { ...ready.settings, appearance: theme },
    });
    await openBenchmark(page);
    await expect(panel(page).locator('.benchmark-hw-card')).toHaveScreenshot(
      `benchmark-download-${theme}.png`,
    );
    await expect(panel(page).locator('.benchmark-hero-card')).toHaveScreenshot(
      `benchmark-removal-${theme}.png`,
    );
  });
}
