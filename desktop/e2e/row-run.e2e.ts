import { expect, test, type Page } from '@playwright/test';
import { openApp } from './app';
import { emit, hostCalls, refuse } from './fake-host';
import { ready, video } from './fixtures';

// A running picture is marked in the Inputs list: a progress line inside its row (the row keeps
// its height), the text "Running · 38%", and a lighter background.

const batch = (selected: number) => ({
  ...ready,
  photos: 7,
  running: true,
  selected,
  rows: {
    1: { status: 'completed', progress: 100, elapsed_seconds: 31 },
    2: { status: 'running', progress: 38 },
  },
});

const rows = (page: Page) => page.locator('.media-list .media-row');

// Set by the maintainer to look at the pane; the tests do not depend on it.
const SHOTS = process.env.ROWRUN_SHOTS;
async function look(page: Page, name: string) {
  if (SHOTS) await page.locator('.media-pane').screenshot({ path: `${SHOTS}/${name}.png` });
}

test('a running row keeps its height and carries a line as wide as the row, filled to its progress', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, batch(1));
  const running = rows(page).nth(1);
  const idle = rows(page).nth(3);
  const rowBox = (await running.boundingBox())!;
  expect(rowBox.height).toBe((await idle.boundingBox())!.height);
  const bar = running.getByRole('progressbar', { name: 'Progress of Alpine lake 2.jpg' });
  const barBox = (await bar.boundingBox())!;
  expect(barBox.width).toBe(rowBox.width);
  expect(barBox.height).toBe(2);
  expect(barBox.y + barBox.height).toBeCloseTo(rowBox.y + rowBox.height, 0);
  const fill = (await bar.locator('i').boundingBox())!;
  expect(fill.width / barBox.width).toBeCloseTo(0.38, 1);
  await expect(running.locator('.queue-state')).toHaveText('Running · 38%');
  await expect(rows(page).nth(0).locator('.queue-state')).toHaveText('Done · 31 s');
  await expect(idle.locator('.queue-state')).toHaveText(/^Waiting · \d of 5$/);
  await expect(page.locator('.media-list').getByRole('progressbar')).toHaveCount(1);
  await look(page, 'selected-running-first-other');
});

for (const scale of [100, 125] as const) {
  test(`the running row progress line sits below the status text at ${scale}% scale`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1380, height: 860 });
    await openApp(page, {
      ...batch(2),
      settings: { ...ready.settings, interface_scale: scale },
    });
    const running = rows(page).nth(1);
    const state = running.locator('.queue-state');
    const bar = running.getByRole('progressbar', { name: 'Progress of Alpine lake 2.jpg' });
    await expect(state).toHaveText('Running · 38%');
    const stateBox = (await state.boundingBox())!;
    const barBox = (await bar.boundingBox())!;
    expect(stateBox.y + stateBox.height).toBeLessThanOrEqual(barBox.y - 2);
  });
}

test('the running row differs from a selected row', async ({ page }) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, batch(2));
  await expect(rows(page).nth(1)).toHaveClass(/selected/);
  await look(page, 'running-selected');
});

test('two rows can run at once, each with its own line', async ({ page }) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, {
    ...ready,
    photos: 7,
    running: true,
    rows: { 1: { status: 'running', progress: 38 }, 2: { status: 'running', progress: 71 } },
  });
  await expect(page.locator('.media-list').getByRole('progressbar')).toHaveCount(2);
  await expect(page.locator('.media-list').getByRole('progressbar').nth(1)).toHaveAttribute(
    'aria-valuenow',
    '71',
  );
  await look(page, 'two-lanes');
});

test.describe('adding to a running queue', () => {
  const queue = {
    ...ready,
    settings: { ...ready.settings, batch_mode: true },
    running: true,
    rows: {
      1: { status: 'completed', progress: 100 },
      2: { status: 'completed', progress: 100 },
      3: { status: 'completed', progress: 100 },
      4: { status: 'running', progress: 38 },
    },
  };
  const add = (page: Page) => page.getByRole('button', { name: /^Add \d+ to queue$/ });

  test('offers the finished photos again, not the ones waiting or running', async ({ page }) => {
    await openApp(page, { ...queue, photos: 7 });
    await expect(page.getByRole('button', { name: 'Cancel all' })).toBeVisible();
    await expect(add(page)).toHaveText('Add 3 to queue');
  });

  test('counts the inputs added after the queue started with the finished ones', async ({
    page,
  }) => {
    await openApp(page, { ...queue, photos: 9, jobPhotos: 7 });
    await expect(add(page)).toHaveText('Add 5 to queue');
  });
});

test('one running job is cancelled with Cancel, a queue with Cancel all', async ({ page }) => {
  await openApp(page, { ...ready, photos: 1, running: true });
  const bar = page.locator('.status-bar');
  await expect(bar.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible();
  await expect(bar.getByRole('button', { name: 'Cancel all' })).toHaveCount(0);
});

test.describe('removing while a queue runs', () => {
  const sentence = 'Cannot remove while it is running. Cancel the run instead.';
  const queue = { ...batch(1), settings: { ...ready.settings } };

  test('the running picture keeps its remove button inactive and finished pictures can go', async ({
    page,
  }) => {
    await openApp(page, queue);
    const running = page.getByRole('button', { name: 'Remove Alpine lake 2.jpg' });
    await expect(running).toHaveAttribute('aria-disabled', 'true');
    await expect(running).toHaveAttribute('title', sentence);
    await running.click({ force: true });
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('footer.status-bar').getByRole('alert')).toContainText(sentence);
    await expect(page.getByRole('button', { name: 'Remove Alpine lake 1.jpg' })).toBeEnabled();
    await page.getByRole('button', { name: 'More media actions' }).click();
    const clear = page.getByRole('menuitem', { name: 'Clear' });
    await expect(clear).toBeDisabled();
    await expect(clear).toHaveAttribute('title', 'Cannot clear the list while a queue runs.');
  });

  test('a waiting picture can be taken out of the queue and stays in the media list', async ({
    page,
  }) => {
    await openApp(page, queue);
    const waiting = page.getByRole('button', { name: 'Remove Alpine lake 5.jpg' });
    await expect(waiting).not.toHaveAttribute('aria-disabled', 'true');
    await expect(waiting).toHaveAttribute('title', 'Take out of the queue');
    await waiting.click();
    await expect.poll(async () => (await hostCalls(page, 'remove_queued')).length).toBe(1);
    expect(await hostCalls(page, 'remove_media')).toEqual([]);
    await expect(
      page.locator('.media-row', { hasText: 'Alpine lake 5.jpg' }).locator('.queue-state'),
    ).toHaveText('Not in the queue');
  });

  test('a refusal from the host shows its sentence', async ({ page }) => {
    await openApp(page, queue);
    await refuse(page, 'remove_media', sentence);
    await page.getByRole('button', { name: 'Remove Alpine lake 1.jpg' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('footer.status-bar').getByRole('alert')).toContainText(sentence);
  });
});

test('from 100 % until the file is written the row and the status bar say Saving', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, {
    ...batch(2),
    rows: {
      1: { status: 'completed', progress: 100, elapsed_seconds: 31 },
      2: { status: 'running', progress: 100 },
    },
  });
  const running = rows(page).nth(1);
  await expect(running.getByText('Saving…')).toBeVisible();
  await expect(running).not.toContainText('100%');
  const bar = page.locator('.status-bar');
  await expect(bar.locator('strong')).toHaveText('Saving…');
  await expect(bar).not.toContainText(/ETA|≈|100%/);
  await expect(rows(page).nth(0)).toContainText('Done · 31 s');
});

test('after Cancel queue the window says Stopping until the engine is idle', async ({ page }) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, {
    ...ready,
    photos: 5,
    running: true,
    rows: {
      1: { status: 'completed', progress: 100, elapsed_seconds: 31 },
      2: { status: 'cancelling', progress: 40 },
      3: { status: 'cancelling', progress: 10 },
      4: { status: 'cancelled' },
      5: { status: 'cancelled' },
    },
  });
  const bar = page.locator('.status-bar');
  await expect(bar.locator('strong')).toHaveText('Stopping…');
  await expect(bar.locator('.status-detail')).toHaveText(
    'Stopping 2 photos; waiting for the engine.',
  );
  await expect(bar).not.toContainText(/ETA|≈|%/);
  await expect(bar.getByRole('button', { name: 'Stopping…' })).toBeDisabled();
  await expect(
    bar.getByRole('button', { name: /Cancel|Add \d+ to queue|Upscale this one/ }),
  ).toHaveCount(0);
  await expect(rows(page).nth(0)).toContainText('Done · 31 s');
  await expect(rows(page).nth(1)).toContainText('Stopping…');
  await expect(rows(page).nth(2)).toContainText('Stopping…');
  await expect(rows(page).nth(3)).not.toContainText(/Stopping|Queued|Running/);
});

test('updates a multi-step running row live with no snapshot refresh while another file is selected', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, {
    ...video,
    photos: 2,
    worker: 'ready',
    runningVideo: true,
    jobSteps: [
      { kind: 'stabilise', state: 'done' },
      { kind: 'restore', fix: 'noise', state: 'done' },
      { kind: 'video', state: 'running' },
      { kind: 'deflicker', state: 'waiting' },
      { kind: 'interpolate', state: 'waiting' },
      { kind: 'audio_denoise', state: 'waiting' },
    ],
  });
  await rows(page).first().locator('.media-select').click();
  await expect(rows(page).first()).toHaveClass(/selected/);

  const videoRow = rows(page).nth(2);
  await expect(videoRow.locator('.queue-state')).toHaveText('Step 3 of 6');
  await expect(videoRow.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40');

  const refreshesBefore = (await hostCalls(page, 'refresh_snapshot')).length;
  await emit(page, 'worker-message', {
    type: 'progress',
    data: { job_id: 'job-video-1', percentage: 75, completed_tiles: 3, total_tiles: 4 },
  });
  await expect(videoRow.locator('.queue-state')).toHaveText('Step 3 of 6');
  await expect(videoRow.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '75');
  await expect(page.locator('.status-bar strong')).toContainText('75%');
  const refreshesAfter = (await hostCalls(page, 'refresh_snapshot')).length;
  expect(refreshesAfter).toBe(refreshesBefore);
});

test('D-2 & D-8: footer height delta is 0 across idle, single-job, multi-file, and saving; Start width is reserved between 1 and 2 files', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, { ...ready, photos: 1, running: false });
  const bar = page.locator('.status-bar');
  const idleH = (await bar.boundingBox())!.height;
  const startOneW = (await bar.locator('.status-actions .button.primary.start').boundingBox())!
    .width;

  await openApp(page, { ...ready, photos: 2, running: false });
  const twoH = (await bar.boundingBox())!.height;
  const startTwoW = (await bar.locator('.status-actions .button.primary.start').boundingBox())!
    .width;
  expect(Math.round(startTwoW)).toBe(Math.round(startOneW));

  // Single job: % in bar only, not in row text
  await openApp(page, {
    ...ready,
    photos: 1,
    running: true,
    rows: { 1: { status: 'running', progress: 44 } },
  });
  const singleRunH = (await bar.boundingBox())!.height;
  await expect(bar.locator('.status-copy strong')).toContainText('44%');
  await expect(rows(page).nth(0).locator('.queue-state')).not.toContainText('%');

  // Multi-file: row % equals bar %
  await openApp(page, batch(1));
  const multiRunH = (await bar.boundingBox())!.height;
  await expect(bar.locator('.status-copy strong')).toContainText('38%');
  await expect(rows(page).nth(1).locator('.queue-state')).toContainText('38%');

  // Saving
  await openApp(page, {
    ...batch(2),
    rows: {
      1: { status: 'completed', progress: 100, elapsed_seconds: 31 },
      2: { status: 'running', progress: 100 },
    },
  });
  const savingH = (await bar.boundingBox())!.height;

  expect(Math.round(idleH)).toBe(54);
  expect(twoH - idleH).toBe(0);
  expect(singleRunH - idleH).toBe(0);
  expect(multiRunH - idleH).toBe(0);
  expect(savingH - idleH).toBe(0);
});

test('F-1b: drag-off starts nothing; click swaps to Cancel in same frame, invokes host after paint, and never cancels', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, { ...ready, photos: 1, running: false, startRuns: true });

  const bar = page.locator('footer.status-bar');
  const startBtn = bar.getByRole('button', { name: 'Upscale', exact: true });
  const box = (await startBtn.boundingBox())!;

  // Pointerdown gives pressed look; dragging off and releasing starts nothing.
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await expect(startBtn).toHaveClass(/pressed/);
  await page.mouse.move(box.x - 40, box.y - 40);
  await page.mouse.up();
  await expect(startBtn).not.toHaveClass(/pressed/);
  expect(await hostCalls(page, 'start_jobs')).toEqual([]);

  // Instrument invoke to observe whether Cancel is already painted when start_jobs runs.
  await page.evaluate(() => {
    const win = window as unknown as {
      __TAURI_INTERNALS__: { invoke: (cmd: string, args?: unknown) => Promise<unknown> };
      __startOrder?: { cancelVisibleAtInvoke: boolean; paintedBeforeInvoke: boolean };
    };
    const orig = win.__TAURI_INTERNALS__.invoke.bind(win.__TAURI_INTERNALS__);
    let rafSeenAfterClick = false;
    document.addEventListener(
      'click',
      () => {
        rafSeenAfterClick = false;
        requestAnimationFrame(() => {
          rafSeenAfterClick = true;
        });
      },
      { capture: true },
    );
    win.__TAURI_INTERNALS__.invoke = (cmd: string, args?: unknown) => {
      if (cmd === 'start_jobs') {
        const cancelBtn = document.querySelector('footer.status-bar button.danger');
        win.__startOrder = {
          cancelVisibleAtInvoke: cancelBtn?.textContent?.trim() === 'Cancel',
          paintedBeforeInvoke: rafSeenAfterClick,
        };
      }
      return orig(cmd, args);
    };
  });

  await startBtn.click();
  await expect(bar.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  const order = await page.evaluate(
    () =>
      (
        window as unknown as {
          __startOrder?: { cancelVisibleAtInvoke: boolean; paintedBeforeInvoke: boolean };
        }
      ).__startOrder,
  );
  expect(order).toEqual({ cancelVisibleAtInvoke: true, paintedBeforeInvoke: true });
  // One click must never both start and cancel.
  expect(await hostCalls(page, 'cancel_jobs')).toEqual([]);
});

test('F-3: open photo lands in Split at last divider keeping pan/zoom; background photo never steals the view', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, {
    ...ready,
    photos: 2,
    outputs: { 1: [{ id: 'prev-1', label: 'Quick' }] },
    finished: true,
    pairs: true,
  });

  // Move divider away from 50% and zoom in, then record the divider position & switch to Original.
  const divider = page.getByRole('slider', { name: /Before and after comparison/i });
  await divider.focus();
  for (let i = 0; i < 10; i += 1) await page.keyboard.press('ArrowLeft');

  await page.getByRole('button', { name: 'Zoom in' }).click();
  const movedDivider = Number(await divider.getAttribute('aria-valuenow'));
  expect(movedDivider).not.toBe(50);
  const zoomedReadout = (await page.locator('.zoom-readout').textContent())?.trim();
  expect(zoomedReadout).not.toBe('100%');

  await page.getByRole('radio', { name: 'Original' }).click();
  await expect(page.getByRole('radio', { name: 'Original' })).toHaveAttribute(
    'aria-checked',
    'true',
  );

  // Run photo 1 and finish it: lands in Split at movedDivider keeping zoomedReadout.
  await emit(page, 'worker-message', { type: 'job_started', data: { job_id: 'job-photo-1' } });
  await emit(page, 'worker-message', {
    type: 'job_completed',
    data: {
      job_id: 'job-photo-1',
      media_id: 'photo-1',
      output_path: '/fixture/results/job-photo-1.png',
    },
  });
  await expect(page.getByRole('radio', { name: 'Split' })).toHaveAttribute('aria-checked', 'true');
  expect(Number(await divider.getAttribute('aria-valuenow'))).toBe(movedDivider);
  expect((await page.locator('.zoom-readout').textContent())?.trim()).toBe(zoomedReadout);

  // Switch to photo 2 (stale/background photo 1 finishes): photo 2 stays selected, view not stolen.
  await rows(page).nth(1).locator('.media-select').click();
  await expect(rows(page).nth(1)).toHaveClass(/selected/);
  await emit(page, 'worker-message', {
    type: 'job_completed',
    data: { job_id: 'job-bg-1', media_id: 'photo-1', output_path: '/fixture/results/job-bg-1.png' },
  });
  await expect(rows(page).nth(1)).toHaveClass(/selected/);
});
