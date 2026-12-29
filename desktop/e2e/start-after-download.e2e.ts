import { expect, test } from '@playwright/test';
import { openApp, showPane, startNote, startOne } from './app';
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

test('pressing Start while the model downloads starts the run once the model is in', async ({
  page,
}) => {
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
  const button = startOne(page);
  await expect(button).toHaveAttribute('aria-pressed', 'false');
  await expect(button).toBeEnabled();
  await button.click();
  await expect(button).toHaveAttribute('aria-pressed', 'true');
  await expect(startNote(page)).toHaveText('Starts when downloaded');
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
  await startOne(page).click();
  await expect(startOne(page)).toHaveAttribute('aria-pressed', 'true');
  await startOne(page).click();
  await expect(startOne(page)).toHaveAttribute('aria-pressed', 'false');
  await finishDownload(page, MODEL);
  await page.waitForTimeout(800);
  expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);
});
