import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { noisyClip } from './fixtures';

test('browse a finished photo while a video continues running', async ({ page }) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, {
    photos: 1,
    video: true,
    runningVideo: true,
    worker: 'ready',
    pairs: true,
    finished: true,
    task: 'video',
    outputs: { 1: [{ id: 'old', label: 'SPAN ×4' }] },
  });
  await page.getByRole('tab', { name: /^Outputs/ }).click();
  await page.getByRole('button', { name: 'Show SPAN ×4, Alpine lake 1.jpg' }).click();
  await expect(page.locator('.preview-header')).toContainText('Alpine lake 1.jpg');
  await expect(page.locator('.result-image')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Open', exact: true })).toBeVisible();
  await expect(page.locator('.status-copy')).toContainText('Enhancing video');
  await page.getByRole('tab', { name: /^Inputs/ }).click();
  await expect(
    page.getByRole('progressbar', { name: 'Progress of Alpine lake.mp4' }),
  ).toHaveAttribute('aria-valuenow', '40');
  await page
    .locator('.media-row')
    .filter({ hasText: 'Alpine lake.mp4' })
    .getByRole('button')
    .first()
    .click();
  await expect(page.locator('.preview-header')).toContainText('Alpine lake.mp4');
  await expect(page.getByRole('button', { name: 'Open', exact: true })).toHaveCount(0);
});

/** A clip with Temporal denoise ticked, and the section preview opened on its player. */
async function openSection(page: Page) {
  await openApp(page, noisyClip);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('button', { name: /^More fixes/ }).click();
  await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
  await showPane(page, 'preview');
  const button = page.getByRole('button', { name: 'Preview section' });
  await expect(button).toBeEnabled();
  await expect(page.locator('.video-loading')).toHaveCount(0);
  await button.click();
  const bar = page.getByRole('group', { name: 'Preview section' });
  await expect(bar).toBeVisible();
  return bar;
}

test('the section is drawn on the timeline and the player loops inside it', async ({ page }) => {
  const bar = await openSection(page);
  // The clip is four seconds: the section starts as all of it.
  await expect(bar).toContainText('Section 0:00.0 – 0:04.0 · 4.0 s');
  const start = page.getByRole('slider', { name: 'Section start' });
  const end = page.getByRole('slider', { name: 'Section end' });
  await start.focus();
  await page.keyboard.press('Shift+ArrowRight');
  await end.focus();
  await page.keyboard.press('Shift+ArrowLeft');
  await expect(bar).toContainText('Section 0:01.0 – 0:03.0 · 2.0 s');
  await expect(start).toHaveAttribute('aria-valuetext', '0:01.0');
  await expect(end).toHaveAttribute('aria-valuetext', '0:03.0');
  // The marked part of the timeline lies between the handles.
  const band = (await page.locator('.section-band').boundingBox())!;
  const left = (await start.boundingBox())!;
  const right = (await end.boundingBox())!;
  expect(Math.abs(band.x - (left.x + left.width / 2))).toBeLessThan(3);
  expect(Math.abs(band.x + band.width - (right.x + right.width / 2))).toBeLessThan(3);
  // Played, the video never leaves the section and comes back to its start.
  await page.getByRole('button', { name: 'Play video' }).click();
  const seen = await page.evaluate(
    () =>
      new Promise<number[]>((resolve) => {
        const video = document.querySelector('.enhanced-clip video') as HTMLVideoElement;
        const times: number[] = [];
        const timer = setInterval(() => times.push(video.currentTime), 50);
        setTimeout(() => {
          clearInterval(timer);
          resolve(times);
        }, 3600);
      }),
  );
  expect(Math.min(...seen)).toBeGreaterThanOrEqual(0.9);
  expect(Math.max(...seen)).toBeLessThanOrEqual(3.2);
  expect(seen.some((time, index) => index > 0 && time < seen[index - 1] - 1)).toBe(true);
});

test('the bar does not cover the transport at 1024', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 700 });
  const bar = await openSection(page);
  const transport = page.getByRole('group', { name: 'Video playback controls' });
  const barBox = (await bar.boundingBox())!;
  const transportBox = (await transport.boundingBox())!;
  expect(barBox.y + barBox.height).toBeLessThan(transportBox.y);
  const view = page.viewportSize()!;
  expect(barBox.x).toBeGreaterThanOrEqual(0);
  expect(barBox.x + barBox.width).toBeLessThanOrEqual(view.width);
  expect(transportBox.x + transportBox.width).toBeLessThanOrEqual(view.width);
  for (const name of ['Set section start', 'Set section end', 'Playback speed']) {
    const box = (await page.getByRole('button', { name }).boundingBox())!;
    expect(box.x + box.width).toBeLessThanOrEqual(transportBox.x + transportBox.width + 1);
  }
});
