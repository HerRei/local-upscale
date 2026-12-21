import { readFileSync } from 'node:fs';
import { expect, test, type Page } from '@playwright/test';
import type { CatalogManifest } from '../src/lib/types';
import { openApp, showPane } from './app';
import { noisyClip, sectionClip } from './fixtures';
import { hostCalls } from './fake-host';
import type { Scenario } from './fake-host';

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
  await page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ }).click();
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
async function openSection(page: Page, scenario: Scenario = noisyClip) {
  await openApp(page, scenario);
  if (scenario.photos) {
    await showPane(page, 'media');
    await page.getByRole('button', { name: /^Alpine lake\.mp4/ }).click();
  }
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
  await showPane(page, 'preview');
  const button = page.locator('.status-bar .foot-preview-btn');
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
  // The asymmetric handle targets overlap the band endpoints by 2 px each.
  const band = (await page.locator('.section-band').boundingBox())!;
  const left = (await start.boundingBox())!;
  const right = (await end.boundingBox())!;
  expect(Math.abs(band.x - (left.x + 10))).toBeLessThan(3);
  expect(Math.abs(band.x + band.width - (right.x + 2))).toBeLessThan(3);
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

test('the playhead can be dragged beneath a section handle', async ({ page }) => {
  const bar = await openSection(page);
  const start = page.getByRole('slider', { name: 'Section start' });
  await start.focus();
  await page.keyboard.press('Shift+ArrowRight');
  const scrubber = page.getByRole('slider', { name: 'Video position' });
  await expect(start).toHaveAttribute('aria-valuenow', '1');
  await expect.poll(async () => Number(await scrubber.inputValue())).toBeCloseTo(1, 1);
  const track = (await scrubber.boundingBox())!;
  const x = track.x + 5 + (track.width - 10) / 4;
  const y = track.y + 14;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + (track.width - 10) / 4, y, { steps: 8 });
  await page.mouse.up();
  await expect(start).toHaveAttribute('aria-valuenow', '1');
  await expect(bar).toContainText('Section 0:01.0 – 0:04.0 · 3.0 s');
  await expect.poll(async () => Number(await scrubber.inputValue())).toBeCloseTo(2, 1);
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

const previewButton = (page: Page) => page.locator('.status-bar .foot-preview-btn');

for (const language of ['en', 'de']) {
  test(`the long section download action fits the minimum window in ${language}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    const catalog = JSON.parse(
      readFileSync(new URL('../src-tauri/resources/model-catalog.json', import.meta.url), 'utf8'),
    ) as CatalogManifest;
    const model = catalog.models.find((entry) => entry.model_id === 'localsr_quick_x4_v1')!;
    await openApp(page, {
      ...sectionClip,
      installed: [],
      extraModels: [{ ...model, installed: false, size_bytes: 1_300_000_000 }],
      settings: {
        ...sectionClip.settings,
        language,
        interface_scale: 125,
        video_task: 'upscale',
        output_scale: 2,
        quality: 'quick',
        selected_model_id: model.model_id,
      },
    });
    const viewer = page.getByRole('button', {
      name: language === 'de' ? 'Ansicht' : 'Viewer',
      exact: true,
    });
    if (await viewer.isVisible()) await viewer.click();
    await expect(page.locator('.video-loading')).toHaveCount(0);
    await expect(previewButton(page)).toBeEnabled();
    await previewButton(page).click();
    await expect(previewButton(page)).toHaveText(
      language === 'de' ? '1,3 GB herunterladen, dann Vorschau' : 'Download 1.3 GB, then preview',
    );
    const action = await previewButton(page).boundingBox();
    const primary = await page.locator('.status-bar .primary.start').boundingBox();
    expect(action).not.toBeNull();
    expect(primary).not.toBeNull();
    expect(action!.x).toBeGreaterThanOrEqual(0);
    expect(action!.x + action!.width).toBeLessThanOrEqual(primary!.x);
    expect(primary!.x + primary!.width).toBeLessThanOrEqual(880);
    expect(await previewButton(page).evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(
      true,
    );
    expect(
      await page.locator('.status-bar').evaluate((node) => node.scrollWidth <= node.clientWidth),
    ).toBe(true);
  });
}

test('a section runs with the frame range of the bar and the result plays in Split', async ({
  page,
}) => {
  const bar = await openSection(page, sectionClip);
  await expect(previewButton(page)).toHaveAccessibleName(/^Preview · about \d+ s$/);
  await previewButton(page).click();
  const calls = await hostCalls(page, 'start_jobs');
  expect(calls).toHaveLength(1);
  const input = (calls[0].args as { input: Record<string, unknown> }).input;
  // The clip is four seconds at 24 fps; the end is exclusive.
  expect(input.video_range).toEqual({ start_frame: 0, end_frame: 96 });
  expect(input.media_ids).toEqual(['video-1']);
  await expect(bar).toContainText(/Frame \d+ of 96/);
  await expect(previewButton(page)).toHaveText('Stop');
  // Done: the clip against the original, on Split, with the floating three-view pill.
  await expect(bar.getByRole('group', { name: 'Showing' })).toHaveCount(0);
  const showing = page.getByRole('radiogroup', { name: 'Comparison view' });
  await expect(showing).toBeVisible();
  await expect(showing.getByRole('radio', { name: 'Split' })).toBeEnabled();
  await expect(showing.getByRole('radio', { name: 'Split' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(page.locator('.video-comparison video')).toHaveCount(2);
  await expect(page.locator('.enhanced-clip')).toHaveAttribute(
    'style',
    /inset\(0(px)? 0(px)? 0(px)? 50%\)/,
  );
  await showing.getByRole('radio', { name: 'Result' }).click();
  await expect(page.locator('.enhanced-clip')).toHaveAttribute(
    'style',
    /inset\(0(px)? 0(px)? 0(px)? 0(%|px)\)/,
  );
  // The clip is no result of the video: the Outputs list has none.
  await page.getByRole('tab', { name: /^Outputs/ }).click();
  await expect(page.getByText('Results appear here as they finish.')).toBeVisible();
});

test('a plan change after the run reads Out of date and keeps the result until Preview again', async ({
  page,
}) => {
  const bar = await openSection(page, sectionClip);
  await previewButton(page).click();
  const showing = page.getByRole('radiogroup', { name: 'Comparison view' });
  await expect(showing.getByRole('radio', { name: 'Split' })).toBeEnabled();
  await expect(bar.getByText('Out of date', { exact: true })).toHaveCount(0);
  await expect(previewButton(page)).toHaveText('Close preview');
  await showPane(page, 'enhance');
  await page.getByRole('checkbox', { name: 'De-flicker', exact: true }).check();
  await showPane(page, 'preview');
  await expect(bar.getByText('Out of date', { exact: true })).toBeVisible();
  await expect(previewButton(page)).toHaveText(/^Preview again/);
  // The old result stays on show.
  await expect(page.locator('.video-comparison video')).toHaveCount(2);
  await previewButton(page).click();
  expect(await hostCalls(page, 'start_jobs')).toHaveLength(2);
  await expect(showing.getByRole('radio', { name: 'Split' })).toBeEnabled();
  await expect(bar.getByText('Out of date', { exact: true })).toHaveCount(0);
});

test('Stop cancels the job of this video and the bar is ready again', async ({ page }) => {
  const bar = await openSection(page, { ...sectionClip, sectionRun: { hold: true } });
  await page.getByRole('slider', { name: 'Section start' }).focus();
  await page.keyboard.press('Shift+ArrowRight');
  await page.getByRole('slider', { name: 'Section end' }).focus();
  await page.keyboard.press('Shift+ArrowLeft');
  await expect(bar).toContainText('Section 0:01.0 – 0:03.0 · 2.0 s');
  await previewButton(page).click();
  await expect(previewButton(page)).toHaveText('Stop');
  await previewButton(page).click();
  const cancels = await hostCalls(page, 'cancel_jobs_for_media');
  expect((cancels[0].args as { mediaId: string }).mediaId).toBe('video-1');
  await expect(previewButton(page)).toHaveText(/^Preview · about/);
  await expect(bar).not.toContainText('Preview failed.');
  await expect(bar).toContainText('Section 0:01.0 – 0:03.0 · 2.0 s');
  const calls = await hostCalls(page, 'start_jobs');
  expect(calls).toHaveLength(1);
  expect((calls[0].args as { input: Record<string, unknown> }).input.video_range).toEqual({
    start_frame: 24,
    end_frame: 72,
  });
  await page.getByRole('button', { name: 'Upscale', exact: true }).click();
  await expect(bar).toHaveCount(0);
  const both = await hostCalls(page, 'start_jobs');
  expect(both).toHaveLength(2);
  expect((both[1].args as { input: Record<string, unknown> }).input.video_range).toBeUndefined();
});

test('browsing a photo leaves a section running on its video', async ({ page }) => {
  const bar = await openSection(page, { ...sectionClip, photos: 1, sectionRun: { hold: true } });
  await previewButton(page).click();
  await expect(previewButton(page)).toHaveText('Stop');
  await showPane(page, 'media');
  await page.getByRole('button', { name: /^Alpine lake 1\.jpg/ }).click();
  await showPane(page, 'preview');
  await expect(bar).toHaveCount(0);
  expect(await hostCalls(page, 'cancel_jobs_for_media')).toHaveLength(0);
  await showPane(page, 'media');
  await expect(
    page.getByRole('progressbar', { name: 'Progress of Alpine lake.mp4' }),
  ).toBeVisible();
  await expect(
    page.getByRole('progressbar', { name: 'Progress of Alpine lake 1.jpg' }),
  ).toHaveCount(0);
  await page.getByRole('button', { name: /^Alpine lake\.mp4/ }).click();
  await showPane(page, 'preview');
  await expect(bar).toBeVisible();
  await expect(previewButton(page)).toHaveText('Stop');
  expect(await hostCalls(page, 'start_jobs')).toHaveLength(1);
  await previewButton(page).click();
  expect(await hostCalls(page, 'cancel_jobs_for_media')).toHaveLength(1);
});

test('a failed run says so, shows the sentence as its title and Try again runs it once more', async ({
  page,
}) => {
  const bar = await openSection(page, {
    ...sectionClip,
    sectionRun: { fail: 'The model needs more frames than the section holds.' },
  });
  await previewButton(page).click();
  const failed = bar.getByText('Preview failed.');
  await expect(failed).toBeVisible();
  await expect(failed).toHaveAttribute(
    'title',
    'The model needs more frames than the section holds.',
  );
  await expect(previewButton(page)).toHaveText('Try again');
  await previewButton(page).click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(2);
});

test('closing returns the player to the time and rate it had, and the range stays', async ({
  page,
}) => {
  const bar = await openSection(page, sectionClip);
  await bar.getByRole('button', { name: 'Close preview' }).click();
  await expect(bar).toHaveCount(0);
  const video = page.locator('.enhanced-clip video');
  await video.evaluate((node) => {
    (node as HTMLVideoElement).currentTime = 1.5;
  });
  await page.getByRole('button', { name: 'Playback speed' }).click();
  await page.locator('.status-bar .foot-preview-btn').click();
  await expect(bar).toBeVisible();
  await previewButton(page).click();
  await expect(
    page.getByRole('radiogroup', { name: 'Comparison view' }).getByRole('radio', { name: 'Split' }),
  ).toBeEnabled();
  await page.keyboard.press('Escape');
  await expect(bar).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Playback speed' })).toHaveText('1.5×');
  await expect
    .poll(() =>
      page
        .locator('.enhanced-clip video')
        .evaluate((node) => (node as HTMLVideoElement).currentTime),
    )
    .toBeCloseTo(1.5, 0);
});

test('Start closes the preview and sends no range', async ({ page }) => {
  const bar = await openSection(page, sectionClip);
  await page.getByRole('button', { name: 'Upscale', exact: true }).click();
  await expect(bar).toHaveCount(0);
  const calls = await hostCalls(page, 'start_jobs');
  expect(calls).toHaveLength(1);
  expect((calls[0].args as { input: Record<string, unknown> }).input.video_range).toBeUndefined();
});
