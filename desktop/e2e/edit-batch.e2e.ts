import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls } from './fake-host';
import { editBatch, editBatchRunning } from './fixtures';

// One instruction on every photo of the list (#199): the two start buttons of a photo batch,
// one edit job per photo, and the rows and the bar a photo batch has while it runs.

const INSTRUCTION = 'Add natural colour to this black-and-white photo.';

const box = async (locator: Locator) => (await locator.boundingBox())!;
const bar = (page: Page) => page.locator('.status-bar');
/** In page order: the one for all under the list, the open photo's under the viewer. */
const starts = (page: Page) => page.locator('.button.start');
const rows = (page: Page) => page.locator('.media-list .media-row');

async function ready(page: Page, scenario = editBatch): Promise<void> {
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByLabel('What to change', { exact: true }).fill(INSTRUCTION);
}

const startEdits = (page: Page): Promise<string[][]> =>
  hostCalls(page, 'start_edit').then((calls) =>
    calls.map((call) => (call.args as { input: { media_ids: string[] } }).input.media_ids),
  );

for (const [name, size, scale] of [
  ['1024 × 700', { width: 1024, height: 700 }, 100],
  ['880 × 640', { width: 880, height: 640 }, 100],
  ['1024 × 700 at 125 %', { width: 1024, height: 700 }, 125],
] as const) {
  test(`the two start buttons fit their place at ${name}`, async ({ page }) => {
    await page.setViewportSize(size);
    await ready(page, {
      ...editBatch,
      settings: { ...editBatch.settings, interface_scale: scale },
    });
    // From 920 px of layout width: the one for all in the list pane, the photo's in the viewer.
    const inBar = (await bar(page).locator('.start').count()) > 0;
    expect(inBar).toBe(size.width < 920);
    const one = page.locator('.start.scope-one');
    const all = page.locator('.start.scope-all');
    await expect(one).toHaveText('Process this image');
    await expect(all).toHaveText('Process all images 12');
    for (const [button, place] of [
      [one, inBar ? bar(page) : page.getByRole('region', { name: 'Viewer', exact: true })],
      [all, inBar ? bar(page) : page.locator('.media-pane')],
    ]) {
      const rect = await box(button);
      const room = await box(place);
      expect(rect.x).toBeGreaterThanOrEqual(room.x);
      expect(rect.x + rect.width).toBeLessThanOrEqual(room.x + room.width);
      expect(rect.y).toBeGreaterThanOrEqual(room.y);
      expect(rect.y + rect.height).toBeLessThanOrEqual(room.y + room.height + 0.5);
      await expect(button).toHaveClass(/primary/);
    }
    if (inBar) {
      const text = await box(bar(page).locator('.status-copy'));
      const first = await box(one);
      expect(text.x + text.width).toBeLessThanOrEqual(first.x + 0.5);
      expect((await box(all)).x).toBeGreaterThanOrEqual(first.x + first.width);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
      size.width,
    );
  });
}

test('the panel of a batch is the panel of one photo, but for the count on the cost line', async ({
  page,
  context,
}) => {
  const tops = (on: Page) =>
    on
      .locator('.enhance-pane .panel-row, .enhance-pane .panel-head, .enhance-pane .foot-line')
      .evaluateAll((elements) => elements.map((element) => element.getBoundingClientRect().top));
  const lone = await context.newPage();
  for (const on of [page, lone]) await on.setViewportSize({ width: 1440, height: 900 });
  await ready(lone, { ...editBatch, photos: 1 });
  await expect(lone.locator('.foot-cost-time [aria-hidden]')).toHaveText('2 min measured');
  await ready(page);
  await expect(page.locator('.foot-cost-time [aria-hidden]')).toHaveText(
    '28 min for 12 edits measured',
  );
  const one = await tops(lone);
  const twelve = await tops(page);
  expect(twelve.length).toBe(one.length);
  for (const [index, top] of one.entries()) expect(Math.abs(twelve[index] - top)).toBeLessThan(0.5);
});

test('Edit all 12 queues the list, and Cancel queue keeps the finished edit', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await ready(page, editBatchRunning);
  await page.getByRole('button', { name: 'Process all images 12' }).click();
  await expect
    .poll(() => startEdits(page))
    .toEqual([Array.from({ length: 12 }, (_, index) => `photo-${index + 1}`)]);
  await expect(bar(page).locator('strong')).toContainText('Editing · 38% · 10 waiting');
  await expect(rows(page).nth(0).locator('.queue-state')).toHaveText('Done · 2 min 5 s');
  await expect(rows(page).nth(1).locator('.queue-state')).toHaveText(
    'Edit · 38% · "Add natural colour to this black-and-whi…"',
  );
  await expect(
    rows(page).nth(1).getByRole('progressbar', { name: 'Progress of Alpine lake 2.jpg' }),
  ).toBeVisible();
  for (let index = 2; index < 12; index += 1) {
    await expect(rows(page).nth(index).locator('.queue-state')).toHaveText(
      new RegExp(
        `^Waiting · ${index - 1} of 10 · Edit "Add natural colour to this black-and-whi…"$`,
      ),
    );
  }
  // Both start buttons stay in place; only the finished photo 1 can be queued again.
  await expect(starts(page)).toHaveText(['Process all images 1', 'Process this image']);

  await bar(page).getByRole('button', { name: 'Cancel all' }).click();
  // Selected photo 1 finished before the cancel; cancelled rows 2–12 show Cancelled.
  await expect(bar(page).locator('strong')).toHaveText('Complete');
  await expect(rows(page).nth(0).locator('.queue-state')).toHaveCount(0);
  for (let index = 1; index < 12; index += 1) {
    await expect(rows(page).nth(index).locator('.queue-state')).toHaveText('Cancelled');
  }
  await rows(page).nth(1).locator('.media-select').click();
  await expect(bar(page).locator('strong')).toHaveText('Cancelled');
  await page
    .getByRole('tablist', { name: 'Media' })
    .getByRole('tab', { name: 'Outputs 1' })
    .click();
  await expect(page.getByRole('group', { name: 'Outputs' }).getByText('1 output')).toBeVisible();
});

test('after a stop after 2 of 5, Edit the other 3 runs exactly the remaining three', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await ready(page, {
    ...editBatchRunning,
    photos: 5,
    rows: {
      1: { status: 'completed', progress: 100, elapsed_seconds: 125 },
      2: { status: 'completed', progress: 100, elapsed_seconds: 131 },
      3: { status: 'running', progress: 12 },
    },
  });
  await page.getByRole('button', { name: 'Process all images 5' }).click();
  await bar(page).getByRole('button', { name: 'Cancel all' }).click();
  await expect(starts(page)).toHaveText(['Process all images 5', 'Process this image']);
  const rest = page.getByRole('button', { name: 'Edit the other 3' });
  await expect(page.locator('.media-pane').locator(rest)).toBeVisible();
  // The three fit the bar of the smallest window, side by side.
  await page.setViewportSize({ width: 880, height: 640 });
  await expect(bar(page).locator(rest)).toBeVisible();
  const barBox = await box(bar(page));
  const rects = [];
  for (const button of await bar(page).locator('.start-buttons .button').all())
    rects.push(await box(button));
  expect(rects).toHaveLength(3);
  for (const [index, rect] of rects.entries()) {
    expect(rect.x + rect.width).toBeLessThanOrEqual(barBox.x + barBox.width);
    expect(rect.y + rect.height).toBeLessThanOrEqual(barBox.y + barBox.height + 0.5);
    if (index > 0)
      expect(rect.x).toBeGreaterThanOrEqual(rects[index - 1].x + rects[index - 1].width);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(880);
  await page.setViewportSize({ width: 1440, height: 900 });
  await rest.click();
  await expect
    .poll(() => startEdits(page))
    .toEqual([
      ['photo-1', 'photo-2', 'photo-3', 'photo-4', 'photo-5'],
      ['photo-3', 'photo-4', 'photo-5'],
    ]);
  const inputs = await hostCalls(page, 'start_edit');
  const sent = inputs.map((call) => (call.args as { input: Record<string, unknown> }).input);
  for (const key of ['prompt', 'model_id', 'speed', 'steps', 'max_dimension', 'seed']) {
    expect(sent[1][key], key).toEqual(sent[0][key]);
  }
  await expect(rows(page).nth(0).locator('.queue-state')).toHaveText(/^Done/);
  await expect(rows(page).nth(2).locator('.queue-state')).toHaveText(/^Edit · \d+% · /);
  await expect(rows(page).nth(4).locator('.queue-state')).toHaveText(
    /^Waiting · \d+ of \d+ · Edit /,
  );
});

// WebKit on macOS moves focus to buttons with Option-Tab (`keyboard.e2e.ts`).
const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

/** The focused element shows an outline or a ring; a bare focus would be invisible. */
const ringed = (locator: Locator) =>
  locator.evaluate((element) => {
    const style = getComputedStyle(element);
    const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
    return element.matches(':focus-visible') && (outline || style.boxShadow !== 'none');
  });

test('Tab reaches each start button with a focus ring', async ({ page, browserName }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await ready(page);
  const one = page.getByRole('button', { name: 'Process this image' });
  const all = page.getByRole('button', { name: 'Process all images 12' });
  for (const button of [all, one]) {
    // From the last control before the button.
    await button.focus();
    await page.keyboard.press(`Shift+${tabKey(browserName)}`);
    await expect(button).not.toBeFocused();
    await page.keyboard.press(tabKey(browserName));
    await expect(button).toBeFocused();
    expect(await ringed(button)).toBe(true);
  }
});

test('edit all three, one painted, then upscale each', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const painted = {
    ...editBatchRunning,
    photos: 3,
    features: ['image_edit', 'edit_lightning', 'edit_mask', 'step_areas'],
    rows: {
      1: { status: 'running' as const, progress: 38 },
    },
  };
  await ready(page, painted);

  // Paint an edit mask on photo 1 only via the host contract (set_step_strokes).
  await page.evaluate(async () => {
    const invoke = (
      window as unknown as {
        __TAURI_INTERNALS__: {
          invoke: (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;
        };
      }
    ).__TAURI_INTERNALS__.invoke;
    await invoke('set_step_strokes', {
      mediaId: 'photo-1',
      step: 'edit',
      strokes: [{ mode: 'paint', size: 60, points: [100, 100, 200, 100] }],
    });
  });

  const paintedTool = page.getByRole('button', { name: 'Painted area' });
  await expect(paintedTool).toHaveAttribute(
    'title',
    'Painted on 1 of 3 photos. Each of those changes only inside its paint; the others are edited whole.',
  );

  const editAll = page.getByRole('button', { name: 'Process all images 3' });
  await expect(editAll).toHaveAttribute(
    'title',
    'Edits 3 photos one after another, each with this instruction and seed 42. 1 of them has a painted area and changes only there.',
  );

  await page.getByRole('checkbox', { name: 'Upscale the result' }).check();
  await editAll.click();

  await expect
    .poll(() =>
      hostCalls(page, 'start_edit').then((calls) =>
        calls.map((call) => call.args as { input: Record<string, unknown> }),
      ),
    )
    .toEqual([
      {
        input: expect.objectContaining({
          media_ids: ['photo-1', 'photo-2', 'photo-3'],
          then_upscale: true,
          then_scale: 2,
        }),
      },
    ]);

  // Six jobs queued in order: each photo's edit followed by its chained 2× upscale.
  await expect(rows(page).nth(0).locator('.queue-state')).toHaveText([
    'Edit · 38% · "Add natural colour to this black-and-whi…"',
    'Waiting · 1 of 5 · Upscale 2× · after the edit',
  ]);
  await expect(rows(page).nth(1).locator('.queue-state')).toHaveText([
    'Waiting · 2 of 5 · Edit "Add natural colour to this black-and-whi…"',
    'Waiting · 3 of 5 · Upscale 2× · after the edit',
  ]);
  await expect(rows(page).nth(2).locator('.queue-state')).toHaveText([
    'Waiting · 4 of 5 · Edit "Add natural colour to this black-and-whi…"',
    'Waiting · 5 of 5 · Upscale 2× · after the edit',
  ]);
});
