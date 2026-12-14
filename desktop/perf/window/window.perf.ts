import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp } from '../../e2e/app';
import { moreDetail } from '../../e2e/apx-fixture';
import { answer, emit, type Scenario } from '../../e2e/fake-host';
import { faced, ready, withOutputs } from '../../e2e/fixtures';
import { measure, type Workload } from './trace';

async function open(page: Page, scenario: Scenario) {
  await openApp(page, scenario);
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();
}

function mediaRow(page: Page, name: string) {
  return page.locator('.media-row').filter({ hasText: name }).locator('.media-select');
}

async function bounds(target: Locator) {
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  if (!box) throw new Error(`No bounds for ${target}`);
  return box;
}

async function click(page: Page, target: Locator, check: () => Promise<void>): Promise<Workload> {
  const { x, y, width, height } = await bounds(target);
  await page.mouse.move(x + width / 2, y + height / 2);
  return {
    events: ['pointerdown'],
    action: () => page.mouse.click(x + width / 2, y + height / 2),
    check,
  };
}

async function drag(
  page: Page,
  target: Locator,
  distance: number,
  from = 0.5,
  checkWhileDragging?: () => Promise<void>,
): Promise<Workload> {
  const { x, y, width, height } = await bounds(target);
  const start = x + width * from;
  const middle = y + height / 2;
  await page.mouse.move(start, middle);
  return {
    events: ['pointerdown', 'pointermove'],
    async action() {
      await page.mouse.down();
      try {
        for (let step = 1; step <= 12; step++) {
          await page.mouse.move(start + (distance * step) / 12, middle);
        }
        await checkWhileDragging?.();
      } finally {
        await page.mouse.up();
      }
    },
  };
}

for (const [name, photos, index] of [
  ['Select a photo', 2, 2],
  ['Switch photos in a 200-photo batch', 200, 6],
] as const) {
  test(name, async ({ page }, info) => {
    await open(page, { ...ready, photos });
    const row = mediaRow(page, `Alpine lake ${index}.jpg`);
    await measure(
      page,
      info,
      await click(page, row, () => expect(row).toHaveAttribute('aria-current', 'true')),
    );
  });
}

test('Toggle Look', async ({ page }, info) => {
  await open(page, {
    ...ready,
    installed: [...(ready.installed ?? []), 'nafnet_sidd_width64', 'fbcnn_color'],
    features: [
      ...(ready.features ?? []),
      'diagnosis',
      'fix_strength',
      'stage_params_and_masks',
      'image_kandinsky_sr',
    ],
    settings: {
      ...ready.settings,
      selected_model_id: 'realplksr_nomoswebphoto_x4',
      quality: 'best',
      suggestions: true,
    },
    suggestions: { lookAvailable: true, moreDetail },
  });
  await page.getByRole('button', { name: 'Suggest', exact: true }).click();
  const detail = page
    .getByRole('radiogroup', { name: 'Look' })
    .getByRole('radio', { name: 'More detail' });
  await measure(
    page,
    info,
    await click(page, detail, async () => {
      await expect(detail).toHaveAttribute('aria-checked', 'true');
      await expect(
        page.getByRole('button', { name: 'Use the plan with more detail' }),
      ).toBeVisible();
    }),
  );
});

test('Toggle the preset', async ({ page }, info) => {
  await open(page, ready);
  const best = page
    .getByRole('group', { name: 'Preset', exact: true })
    .getByRole('button', { name: 'Best' });
  await measure(
    page,
    info,
    await click(page, best, () => expect(best).toHaveAttribute('aria-pressed', 'true')),
  );
});

test('Drag a strength slider', async ({ page }, info) => {
  await open(page, faced);
  await page.getByRole('checkbox', { name: 'Faces', exact: true }).check();
  const options = page.getByRole('button', { name: /^Faces options/ });
  if ((await options.getAttribute('aria-expanded')) !== 'true') await options.click();
  const strength = page.getByRole('slider', { name: 'Strength', exact: true });
  const initial = await strength.inputValue();
  const { width } = await bounds(strength);
  await measure(
    page,
    info,
    await drag(page, strength, width * 0.55, 0.3, () => expect(strength).not.toHaveValue(initial)),
  );
});

test('Drag the compare slider', async ({ page }, info) => {
  await open(page, { ...withOutputs, worker: 'ready' });
  await page.getByRole('tab', { name: /Outputs/ }).click();
  for (const label of ['Original', 'HAT-S ×4']) {
    await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
  }
  await page.getByRole('button', { name: 'Compare these 2' }).click();
  const divider = page.getByRole('slider', { name: 'Divider between slot 1 and slot 2' });
  await expect(divider).toHaveAttribute('aria-valuenow', '50');
  await measure(page, info, {
    ...(await drag(page, divider, 155)),
    check: async () =>
      expect(Number(await divider.getAttribute('aria-valuenow'))).toBeGreaterThan(55),
  });
});

const modelDialog = (page: Page) => page.getByRole('dialog', { name: 'Model library' });
const openModels = (page: Page) => emit(page, 'native-menu-action', 'view.models');

test('Open the Model library', async ({ page }, info) => {
  await open(page, ready);
  await measure(page, info, {
    events: ['perf-native-menu'],
    action: () =>
      page.evaluate(() => {
        const host = (
          window as unknown as { __fakeHost: { emit: (name: string, data: unknown) => void } }
        ).__fakeHost;
        window.dispatchEvent(new Event('perf-native-menu'));
        host.emit('native-menu-action', 'view.models');
      }),
    check: () => expect(modelDialog(page)).toBeVisible(),
  });
});

test('Scroll the Model library', async ({ page }, info) => {
  await open(page, ready);
  await openModels(page);
  const dialog = modelDialog(page);
  await dialog.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).click();
  const list = dialog.getByRole('region', { name: 'Models', exact: true });
  const { x, y, width, height } = await bounds(list);
  await page.mouse.move(x + width / 2, y + height / 2);
  await measure(page, info, {
    events: ['wheel'],
    async action() {
      for (let step = 0; step < 8; step++) await page.mouse.wheel(0, 84);
    },
    check: () =>
      expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeGreaterThan(150),
  });
});

test('Open Settings', async ({ page }, info) => {
  await open(page, ready);
  const settings = page.getByRole('button', { name: 'Settings', exact: true });
  await measure(
    page,
    info,
    await click(page, settings, () =>
      expect(page.getByRole('dialog', { name: 'Settings' })).toBeVisible(),
    ),
  );
});

test('Scrub the video timeline', async ({ page }, info) => {
  await open(page, { photos: 1, video: true, videoCompare: true, task: 'video' });
  await page.getByRole('tab', { name: /Outputs/ }).click();
  for (const fps of [15, 60]) {
    await page.getByRole('checkbox', { name: `${fps} fps result, Alpine lake.mp4` }).check();
  }
  await page.getByRole('button', { name: 'Compare these 2' }).click();
  const compare = page.locator('.compare-pane');
  const timeline = compare.getByRole('slider', { name: 'Video position' });
  const video = compare.locator('video');
  await expect
    .poll(() => video.evaluate((element) => (element as HTMLVideoElement).readyState))
    .toBeGreaterThanOrEqual(2);
  await measure(page, info, {
    ...(await drag(page, timeline, 210, 0.1)),
    check: () =>
      expect
        .poll(() =>
          video.evaluate((element) => {
            const player = element as HTMLVideoElement;
            return !player.seeking && player.currentTime > 0.75;
          }),
        )
        .toBe(true),
  });
});

test('Add 200 photos at once', async ({ page }, info) => {
  await open(page, { ...ready, photos: 0 });
  await answer(
    page,
    'choose_media_files',
    Array.from({ length: 200 }, (_, i) => `/fixture/batch-${i + 1}.jpg`),
  );
  const first = mediaRow(page, 'batch-1.jpg');
  const button = page.getByRole('button', { name: 'Add files…', exact: true });
  await measure(
    page,
    info,
    await click(page, button, () =>
      expect(first.locator('..')).toHaveAttribute('aria-setsize', '200'),
    ),
  );
});

test('Idle with a job running', async ({ page }, info) => {
  await open(page, { ...ready, photos: 200, running: true });
  await measure(page, info, {
    idle: true,
    // Match WorkerEventGate's regular photo progress interval (worker.rs).
    action: () =>
      page.evaluate(async () => {
        const host = (
          window as unknown as { __fakeHost: { emit: (event: string, payload: unknown) => void } }
        ).__fakeHost;
        await new Promise<void>((resolve) => {
          let tick = 0;
          const timer = setInterval(() => {
            tick++;
            host.emit('worker-message', {
              type: 'progress',
              data: {
                job_id: 'job-photo-1',
                percentage: 40 + tick / 2,
                completed_tiles: 80 + tick,
                total_tiles: 200,
                elapsed_seconds: 18 + tick / 10,
                estimated_remaining_seconds: 12,
              },
            });
            if (tick === 50) {
              clearInterval(timer);
              resolve();
            }
          }, 100);
        });
      }),
    check: () => expect(page.locator('.status-detail')).toContainText('130 of 200 tiles'),
  });
});
