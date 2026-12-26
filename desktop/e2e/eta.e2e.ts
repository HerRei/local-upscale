import { expect, test } from '@playwright/test';
import { openApp } from './app';
import { emit } from './fake-host';
import { glass, ready } from './fixtures';

const report = (remaining: number, elapsed: number) => ({
  type: 'progress',
  data: {
    job_id: 'job-photo-1',
    percentage: 40,
    completed_tiles: 5,
    total_tiles: 12,
    elapsed_seconds: elapsed,
    estimated_remaining_seconds: remaining,
  },
});

test.describe('the remaining time while a queue runs', () => {
  test('counts down by itself and ignores a report that is close to the countdown', async ({
    page,
  }) => {
    await page.clock.install();
    await openApp(page, { ...ready, photos: 2, running: true });
    const detail = page.locator('.status-detail');
    await emit(page, 'worker-message', report(100, 20));
    await expect(detail).toContainText('5 of 12 tiles · ETA ≈ 1:40');
    await page.clock.runFor(30_000);
    await expect(detail).toContainText('5 of 12 tiles · ETA ≈ 1:10');
    // The engine's number moves a little, as the numbers of a steady run do.
    await emit(page, 'worker-message', report(74, 50));
    await page.clock.runFor(1_000);
    await expect(detail).toContainText('5 of 12 tiles · ETA ≈ 1:10');
    await page.clock.runFor(30_000);
    await expect(detail).toContainText('5 of 12 tiles · ETA ≈ 40 s');
  });

  test('shows the queue remaining time on the two-line status bar and counts it down too', async ({
    page,
  }) => {
    await page.clock.install();
    await openApp(page, { ...ready, photos: 2, running: true });
    await emit(page, 'worker-message', report(100, 20));
    const detail = page.locator('.status-detail');
    await expect(detail).toHaveAttribute('title', /Current item: ≈ 1:40/);
    await page.clock.runFor(60_000);
    await expect(detail).toHaveAttribute('title', /Current item: ≈ 40 s/);
  });
});

test.describe('a job with Reflections', () => {
  test('shows its step and its tiles with the time left', async ({ page }) => {
    await openApp(page, {
      ...glass,
      running: true,
      installed: ['windowseat_q3'],
      settings: {
        ...glass.settings,
        output_scale: 4,
        step_stages: [{ step: 'dereflect', model_id: 'windowseat_q3' }],
      },
      jobSteps: [
        { kind: 'dereflect', model_id: 'windowseat_q3', state: 'waiting' },
        { kind: 'upscale', model_id: 'localsr_quick_x4_v1', state: 'waiting' },
      ],
    });
    await emit(page, 'worker-message', {
      type: 'stage_started',
      data: {
        job_id: 'job-photo-1',
        stage_index: 0,
        stage_count: 2,
        step: 'dereflect',
        model_id: 'windowseat_q3',
      },
    });
    await expect(page.locator('.status-copy strong')).toContainText('Step 1 of 2 · Reflections');
    await expect(page.locator('.status-detail')).toContainText('Preparing WindowSeat · Q3.');
    await emit(page, 'worker-message', {
      type: 'progress',
      data: {
        job_id: 'job-photo-1',
        percentage: 25,
        completed_tiles: 1,
        total_tiles: 2,
        elapsed_seconds: 14,
        estimated_remaining_seconds: 12,
      },
    });
    await expect(page.locator('.status-detail')).toContainText(/1 of 2 tiles · ETA ≈ \d+ s/);
    await expect(page.locator('.step-label')).toHaveText('Step 1 of 2 · Reflections');
  });
});

test('D-2: footer height stays fixed at 54 px (0 px delta) when queue timing is active', async ({
  page,
}) => {
  await page.clock.install();
  await openApp(page, { ...ready, photos: 2, running: false });
  const idleHeight = (await page.locator('.status-bar').boundingBox())!.height;
  expect(Math.round(idleHeight)).toBe(54);

  await openApp(page, { ...ready, photos: 4, running: true });
  await emit(page, 'worker-message', report(100, 20));
  const runningHeight = (await page.locator('.status-bar').boundingBox())!.height;
  expect(Math.round(runningHeight)).toBe(54);
  expect(runningHeight - idleHeight).toBe(0);
  await expect(page.locator('.status-copy .queue-next')).toHaveCount(0);
});
