import { expect, test, type Page } from '@playwright/test';
import { isCompactLayout, openApp, showPane, openUpscalerLibrary } from './app';
import { answer, hostCalls, type Scenario } from './fake-host';
import { ready } from './fixtures';
import type { Estimate } from '../src/lib/types';

const model = 'localsr_quick_x4_v1';
const rough: Estimate = {
  seconds: 240,
  low: 120,
  high: 480,
  source: 'catalog',
  measured_at: null,
  parts: [],
  device_name: 'Apple GPU',
  class_name: 'Apple M1 Pro class',
  improve: { models: 1, of: 1, seconds: 15 },
};
const measured: Estimate = {
  seconds: 240,
  low: 240,
  high: 240,
  source: 'probe',
  measured_at: Date.UTC(2026, 11, 13, 10) / 1000,
  parts: [],
  device_name: 'Apple GPU',
};
const partial: Estimate = {
  ...rough,
  source: 'anchor',
  measured_at: measured.measured_at,
  parts: [
    {
      model_id: model,
      stage: 'upscale',
      seconds: 100,
      source: 'probe',
      measured_at: measured.measured_at,
    },
    {
      model_id: 'nafnet_sidd_width64',
      stage: 'noise',
      seconds: 140,
      source: 'anchor',
      measured_at: measured.measured_at,
      anchor_model_id: model,
    },
  ],
};
const scenario = (): Scenario => ({
  ...ready,
  features: [...(ready.features ?? []), 'speed_probe_v1'],
  startEstimate: rough,
  modelTimes: [{ model_id: model, estimate: rough }],
  speedProbe: { models: [model], measured },
});
async function open(page: Page, scene = scenario()) {
  await page.clock.setFixedTime(new Date('2026-12-13T12:00:00Z'));
  await openApp(page, scene);
  if (await isCompactLayout(page)) {
    await expect(page.getByRole('navigation', { name: 'Workspace' })).toBeVisible();
  }
  await showPane(page, 'enhance');
  await expect(page.getByRole('region', { name: 'Enhancement settings' })).toBeVisible();
}
async function advance(page: Page) {
  await page.evaluate(() =>
    (
      window as unknown as { __fakeHost: { advanceSpeedProbe(): void } }
    ).__fakeHost.advanceSpeedProbe(),
  );
}

test('the panel foot keeps its height when a model change adds or removes Improve estimate', async ({
  page,
}) => {
  await open(page, { ...scenario(), installed: [model, 'realplksr_nomoswebphoto_x4'] });
  const foot = page.locator('.panel-foot');
  const improve = foot.getByRole('button', { name: 'Improve estimate' });
  await expect(improve).toBeVisible();
  const height = (await foot.boundingBox())!.height;

  await answer(page, 'estimate_start', measured);
  await page.getByRole('radio', { name: 'Best', exact: true }).click();
  await expect(foot).toContainText('about 4 min · measured');
  await expect(improve).toHaveCount(0);
  expect((await foot.boundingBox())!.height).toBe(height);

  await answer(page, 'estimate_start', rough);
  await page.getByRole('radio', { name: 'Quick', exact: true }).click();
  await expect(improve).toBeVisible();
  expect((await foot.boundingBox())!.height).toBe(height);
});

test('fresh estimate shows its range and measures without downloading', async ({ page }) => {
  await open(page);
  const line = page.locator('.foot-cost');
  await expect(line).toContainText('about 2 to 8 min · rough estimate');
  const initialHeight = (await line.boundingBox())?.height;
  const button = line.getByRole('button', { name: 'Improve estimate' });
  await button.focus();
  await page.keyboard.press('Enter');
  await expect(line.getByRole('button', { name: 'Stop' })).toBeFocused();
  await expect(line).toContainText('Measuring');
  expect((await line.boundingBox())?.height).toBe(initialHeight);
  await advance(page);
  // The Time row's value carries no date (GUI check 18 Dec, item 3).
  await expect(line).toContainText(/Time\s*about 4 min · measured/);
  // The date stays in the title and its description, not in the value shown.
  await expect(line.locator('.foot-cost-time > [aria-hidden="true"]')).not.toContainText('today');
  await expect(line.locator('.foot-cost-time')).toHaveAttribute('title', /today/);
  await expect(line.getByRole('button', { name: 'Improve estimate' })).toHaveCount(0);
  expect((await line.boundingBox())?.height).toBe(initialHeight);
  await expect(line).toBeFocused();
  await expect(page.getByRole('status', { name: 'Estimate measurement' })).toHaveText(
    'Measured. about 4 minutes, measured.',
  );
  expect(await hostCalls(page, 'improve_estimate')).toHaveLength(1);
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
});

test('Stop keeps a completed part', async ({ page }) => {
  await open(page, {
    ...scenario(),
    speedProbe: { models: [model, 'nafnet_sidd_width64'], measured: partial },
  });
  const line = page.locator('.foot-cost');
  await line.getByRole('button', { name: 'Improve estimate' }).focus();
  await page.keyboard.press('Enter');
  await expect(line.getByRole('button', { name: 'Stop' })).toBeFocused();
  await advance(page);
  await expect(line).toContainText('2 of 2');
  await page.keyboard.press('Enter');
  await expect(line).toContainText('about 4 min · estimate');
  await expect(line.getByRole('button', { name: 'Improve estimate' })).toBeFocused();
  await expect(line.locator('.foot-cost-time')).toHaveAttribute(
    'title',
    /LocalSR Photo S measured today; NAFNet SIDD Width64 estimate/,
  );
  expect(await hostCalls(page, 'cancel_improve_estimate')).toHaveLength(1);
});

test('Start during a measurement queues the job and stops the measurement', async ({ page }) => {
  await open(page, {
    ...scenario(),
    speedProbe: { models: [model, 'nafnet_sidd_width64'], measured: partial },
  });
  const line = page.locator('.foot-cost');
  await line.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(line.getByRole('button', { name: 'Stop' })).toBeVisible();
  await advance(page);
  await expect(line).toContainText('2 of 2');
  const start = page.locator('.status-actions button.primary.start');
  await expect(start).toBeEnabled();
  await start.click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  await expect(page.locator('.app-shell > [role="status"]')).toHaveText('');
  await showPane(page, 'enhance');
  await expect(line).toContainText('about 4 min · estimate');
  await expect(line.locator('.foot-cost-time')).toHaveAttribute(
    'title',
    /LocalSR Photo S measured today; NAFNet SIDD Width64 estimate/,
  );
});

test('opening Preview stops a measurement before asking the host for the square', async ({
  page,
}) => {
  await open(page, {
    ...scenario(),
    features: [...(ready.features ?? []), 'speed_probe_v1', 'patch_preview'],
  });
  const line = page.locator('.foot-cost');
  await line.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(line).toContainText('Measuring LocalSR Photo S');
  const compact = await isCompactLayout(page);
  if (compact) await showPane(page, 'preview');
  const preview = compact
    ? page.getByRole('button', { name: 'Preview on photo', exact: true })
    : page.locator('.foot-preview-btn');
  await preview.click();
  await expect.poll(async () => (await hostCalls(page, 'cancel_improve_estimate')).length).toBe(1);
  await expect
    .poll(async () => (await hostCalls(page, 'request_patch_preview')).length)
    .toBeGreaterThan(0);
  await expect(page.locator('.app-shell > [role="status"]')).toHaveText('');
});

test('a failed measurement retains the estimate and explains the failure', async ({ page }) => {
  await open(page, { ...scenario(), speedProbe: { models: [model], measured, fail: 'memory' } });
  const line = page.locator('.foot-cost');
  await line.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(line.getByRole('button', { name: 'Stop' })).toBeVisible();
  await advance(page);
  await expect(line).toContainText('about 2 to 8 min');
  await expect(line.getByText('Could not measure.')).toHaveAttribute(
    'title',
    'There was not enough free memory.',
  );
  await expect(line.getByRole('button', { name: 'Try again' })).toBeVisible();
});

test('a running queue leaves the estimate visible and explains the disabled control', async ({
  page,
}) => {
  await open(page, { ...scenario(), running: true, photos: 2 });
  const line = page.locator('.foot-cost');
  await expect(line).toContainText('rough estimate');
  const link = line.getByRole('button', { name: 'Improve estimate' });
  await expect(link).toHaveAttribute('aria-disabled', 'true');
  await expect(link).toHaveAttribute(
    'title',
    'Available when the queue is done. Finished jobs also improve the estimate.',
  );
  await link.focus();
  await page.keyboard.press('Enter');
  expect(await hostCalls(page, 'improve_estimate')).toHaveLength(0);
});

for (const [blocked, explanation] of [
  ['engine_not_ready', 'Available when the engine has started.'],
  ['downloading', 'Available when the download is done.'],
  ['updating', 'Available after the update.'],
  ['benchmark_running', 'The benchmark is measuring this now.'],
] as const) {
  test(`a ${blocked} host gate explains why measurement cannot start`, async ({ page }) => {
    await open(page, {
      ...scenario(),
      startEstimate: { ...rough, improve: { ...rough.improve!, blocked } },
    });
    const link = page.locator('.foot-cost').getByRole('button', { name: 'Improve estimate' });
    await expect(link).toHaveAttribute('aria-disabled', 'true');
    await expect(link).toHaveAttribute('title', explanation);
    await link.focus();
    await page.keyboard.press('Enter');
    expect(await hostCalls(page, 'improve_estimate')).toHaveLength(0);
  });
}

test('library uses the same host estimate and offers to measure the model', async ({ page }) => {
  await open(page);
  await expect(page.locator('.foot-cost')).toContainText('about 2 to 8 min · rough estimate');
  await openUpscalerLibrary(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  const rowTime = library.getByText('≈ 2 to 8 min').first();
  await expect(rowTime).toBeVisible();
  await rowTime.locator('xpath=ancestor::button[1]').click();
  const button = library.getByRole('button', { name: 'Improve estimate' });
  await button.focus();
  await page.keyboard.press('Enter');
  await expect(library.getByRole('button', { name: 'Stop' })).toBeFocused();
  await advance(page);
  await expect(library.getByText('≈ 4 min').first()).toBeVisible();
  const calls = await hostCalls(page, 'improve_estimate');
  expect(calls[0].args).toMatchObject({ scope: { kind: 'model', model_id: model } });
  expect(await hostCalls(page, 'model_speeds')).toHaveLength(0);
});

test('library offers Measure it when the host has no time', async ({ page }) => {
  await open(page, { ...scenario(), modelTimes: [{ model_id: model, estimate: null }] });
  await openUpscalerLibrary(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  await expect(library.getByRole('button', { name: 'Measure it' })).toBeVisible();
  await expect(library.locator('.time-basis')).toContainText('LocalSR has not timed this on');
});

test('a fresh host supplies an estimate for each available library row', async ({ page }) => {
  await open(page, { ...scenario(), modelTimesDefault: rough });
  await openUpscalerLibrary(page);
  const rows = page.getByRole('dialog', { name: 'Model library' }).locator('.list button.row');
  await expect.poll(async () => rows.count()).toBeGreaterThan(1);
  for (const row of await rows.all())
    await expect(row.locator('.time')).toContainText('rough estimate');
});

test('a fixed-size model keeps the size-independent explanation', async ({ page }) => {
  await open(page, { ...scenario(), modelTimesDefault: rough });
  await openUpscalerLibrary(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  await library.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).click();
  await library.getByRole('button', { name: /^DDColor/ }).click();
  await expect(library.locator('.time-basis')).toContainText(
    "The time does not depend on the photo's size.",
  );
});

test('model trials use the host estimates and start the trials scope', async ({ page }) => {
  const second = 'localsr_best_x4_v1';
  await open(page, {
    ...scenario(),
    installed: [model, second],
    trialEstimate: rough,
    speedProbe: { models: [model, second], measured },
  });
  await page.locator('.foot-plan').click();
  await page.getByRole('button', { name: 'Try others on this photo (upscalers)' }).click();
  const library = page.getByRole('dialog', { name: 'Model library' });
  await library.getByRole('checkbox', { name: /LocalSR Photo S/ }).check();
  await library.getByRole('checkbox', { name: /LocalSR Photo M/ }).check();
  await expect(library.locator('.trial-summary')).toContainText(
    'about 4 to 16 min · rough estimate in total',
  );
  await library.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(library.getByRole('button', { name: 'Stop' })).toBeVisible();
  expect((await hostCalls(page, 'improve_estimate'))[0].args).toMatchObject({
    scope: { kind: 'trials', model_ids: [model, second] },
  });
  await library.getByRole('button', { name: 'Run 2 models' }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_model_trials')).length).toBe(1);
});

test('a Suggested plan uses its host estimate and starts a plan probe', async ({ page }) => {
  await open(page, {
    ...scenario(),
    features: [...(ready.features ?? []), 'speed_probe_v1', 'diagnosis'],
    settings: { ...ready.settings, suggestions: true },
    suggestions: { estimate: rough },
  });
  await page.getByRole('button', { name: 'Suggest', exact: true }).click();
  const card = page.getByRole('group', { name: 'Custom recipe' });
  await expect(card).toContainText('adds about 2 to 8 min · rough estimate');
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(card.getByRole('button', { name: 'Stop' })).toBeVisible();
  await expect(
    page.locator('.foot-cost').getByRole('button', { name: 'Measuring…' }),
  ).toHaveAttribute('aria-disabled', 'true');
  expect((await hostCalls(page, 'improve_estimate'))[0].args).toMatchObject({
    scope: { kind: 'plan' },
  });
});

test('an older host scalar remains a whole-job estimate without a measurement control', async ({
  page,
}) => {
  await open(page, { ...ready, estimateSeconds: 240 });
  const line = page.locator('.foot-cost');
  await expect(line).toContainText('about 4 min');
  await expect(line.getByRole('button', { name: 'Improve estimate' })).toHaveCount(0);
});

test('an empty estimate offers measurement without inventing a duration', async ({ page }) => {
  await open(page, { ...scenario(), startEstimate: null, estimateSeconds: undefined });
  const line = page.locator('.foot-cost');
  await expect(line.getByRole('button', { name: 'Measure it' })).toBeVisible();
  await expect(line).toContainText('No time yet');
  await expect(line.getByRole('button', { name: 'Measure it' })).toHaveAttribute(
    'title',
    'Times the available models on this computer. Nothing is downloaded.',
  );
});

test('a missing model remains an estimate and is named without a download', async ({ page }) => {
  const partial: Estimate = { ...rough, source: 'anchor', low: 240, high: 240, improve: undefined };
  await open(page, {
    ...scenario(),
    speedProbe: { models: [model], missing: ['nafnet_sidd_width64'], measured: partial },
  });
  const line = page.locator('.foot-cost');
  await line.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(line.getByRole('button', { name: 'Stop' })).toBeVisible();
  await advance(page);
  await expect(line).toContainText('about 4 min · estimate');
  await expect(line.locator('.foot-cost-time')).toHaveAttribute(
    'title',
    /1 of 2 models measured today\..*not downloaded/,
  );
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
});

test('an immediate missing-only probe leaves no measurement button', async ({ page }) => {
  await open(page, {
    ...scenario(),
    startEstimate: null,
    speedProbe: { models: [], missing: [model], measured },
  });
  const line = page.locator('.foot-cost');
  await line.getByRole('button', { name: 'Measure it' }).click();
  await expect(line.getByRole('button', { name: 'Measure it' })).toHaveCount(0);
  await expect(line.locator('.foot-cost-time')).toHaveAttribute(
    'title',
    /0 of 1 models measured today\..*not downloaded/,
  );
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
});

for (const appearance of ['light', 'dark'] as const) {
  test(`Suggest is hidden when off ${appearance} @visual`, async ({ page }) => {
    await open(page, {
      ...scenario(),
      features: [...(ready.features ?? []), 'diagnosis'],
      settings: { ...ready.settings, suggestions: false, appearance },
    });
    await expect(page.getByRole('button', { name: 'Suggest', exact: true })).toHaveCount(0);
    await expect(page.locator('.recipe-bar')).toHaveScreenshot(`suggest-off-${appearance}.png`);
  });
  for (const state of ['rough', 'measuring', 'measured', 'old', 'busy'] as const) {
    test(`estimate foot ${state} ${appearance} @visual`, async ({ page }) => {
      const oldAt = Date.UTC(2026, 7, 3, 10) / 1000;
      const old: Estimate = {
        ...measured,
        measured_at: oldAt,
        parts: [
          {
            model_id: model,
            stage: 'upscale',
            seconds: 240,
            source: 'probe',
            measured_at: oldAt,
            stale: 'age',
          },
        ],
        improve: rough.improve,
      };
      const scene = scenario();
      scene.settings = { ...ready.settings, appearance };
      if (state === 'measured') scene.startEstimate = measured;
      if (state === 'old') scene.startEstimate = old;
      if (state === 'busy') {
        scene.running = true;
        scene.photos = 2;
      }
      await open(page, scene);
      const line = page.locator('.foot-cost');
      await expect(line).toBeVisible();
      if (state === 'rough' || state === 'measuring' || state === 'busy')
        await expect(line).toContainText('about 2 to 8 min · rough estimate');
      if (state === 'measured') await expect(line).toContainText('about 4 min · measured');
      if (state === 'measuring') {
        await line.getByRole('button', { name: 'Improve estimate' }).click();
        await expect(line.getByRole('button', { name: 'Stop' })).toBeVisible();
      }
      if (state === 'busy')
        await expect(line.getByRole('button', { name: 'Improve estimate' })).toHaveAttribute(
          'aria-disabled',
          'true',
        );
      if (state === 'old') {
        await expect(line).toContainText('about 4 min · old measurement');
        // The date stays in the title and its description, not in the value shown.
        await expect(line.locator('.foot-cost-time > [aria-hidden="true"]')).not.toContainText(
          '3 Aug',
        );
        await expect(line.locator('.foot-cost-time')).toHaveAttribute('title', /3 Aug/);
      }
      const box = await line.boundingBox();
      const button = line.getByRole('button');
      if (box && (await button.count())) {
        const link = await button.boundingBox();
        expect(
          link && link.x >= box.x && link.x + link.width <= box.x + box.width + 1,
        ).toBeTruthy();
      }
      await expect(line).toHaveScreenshot(`estimate-foot-${state}-${appearance}.png`);
    });
  }
  test(`library time labels ${appearance} @visual`, async ({ page }) => {
    const scene = scenario();
    scene.settings = { ...ready.settings, appearance };
    scene.modelTimes = [
      { model_id: model, estimate: rough },
      { model_id: 'localsr_best_x4_v1', estimate: measured },
      { model_id: 'bhi_dat2_real_x4', estimate: { ...rough, source: 'anchor' } },
    ];
    await open(page, scene);
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });
    await expect(library.getByText('rough estimate').first()).toBeVisible();
    await expect(library.getByText('measured', { exact: true }).first()).toBeVisible();
    await expect(library.getByText('estimate', { exact: true }).first()).toBeVisible();
    await expect(library).toHaveScreenshot(`library-times-labels-${appearance}.png`);
  });
  test(`estimate wraps at narrow width ${appearance} @visual`, async ({ page }, testInfo) => {
    const scene = scenario();
    scene.settings = { ...ready.settings, appearance };
    scene.startEstimate = { ...rough, seconds: 6000, low: 3000, high: 13800 };
    await open(page, scene);
    const line = page.locator('.foot-cost');
    await expect(line).toContainText('about 50 min to 3 h 50 min · rough estimate');
    const time = await line.locator('.foot-cost-time').boundingBox();
    const link = await line.getByRole('button', { name: 'Improve estimate' }).boundingBox();
    expect(time && link).toBeTruthy();
    if (testInfo.project.name.endsWith('1024'))
      expect(link!.y).toBeGreaterThanOrEqual(time!.y + time!.height - 1);
    await expect(line).toHaveScreenshot(`estimate-foot-wrap-${appearance}.png`);
  });
}
