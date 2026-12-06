import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { finishDownload, hostCalls, progressDownload } from './fake-host';
import { ready } from './fixtures';

// A model started from the library is still downloading when Start is pressed: Start waits for
// it instead of refusing, and the status line keeps the download's percentage during a run.

const MODEL = 'realplksr_nomoswebphoto_x4';
const scenario = {
  ...ready,
  concurrentDownloads: true,
  settings: { ...ready.settings, quality: 'custom', selected_model_id: MODEL },
};

test('Upscale when downloaded starts the run once the model is in', async ({ page }) => {
  await openApp(page, scenario);
  // Start the download the way the library does, without waiting for it.
  await page.evaluate((id) => {
    void (window as any).__TAURI_INTERNALS__.invoke('download_model', {
      modelId: id,
      acceptedTerms: false,
    });
  }, MODEL);
  await progressDownload(page, MODEL, 20);
  await showPane(page, 'preview');
  const button = page.getByRole('button', { name: 'Upscale when downloaded' });
  await expect(button).toBeEnabled();
  await button.click();
  await expect(page.getByRole('button', { name: 'Starts when downloaded' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);
  await finishDownload(page, MODEL);
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
});

test('pressing it again takes the start back', async ({ page }) => {
  await openApp(page, scenario);
  await page.evaluate((id) => {
    void (window as any).__TAURI_INTERNALS__.invoke('download_model', {
      modelId: id,
      acceptedTerms: false,
    });
  }, MODEL);
  await progressDownload(page, MODEL, 20);
  await showPane(page, 'preview');
  await page.getByRole('button', { name: 'Upscale when downloaded' }).click();
  await page.getByRole('button', { name: 'Starts when downloaded' }).click();
  await expect(page.getByRole('button', { name: 'Upscale when downloaded' })).toBeVisible();
  await finishDownload(page, MODEL);
  await page.waitForTimeout(800);
  expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);
});
