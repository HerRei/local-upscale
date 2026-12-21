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

async function suggestCard(page: Page, extra: Partial<Scenario> = {}) {
  const base = scenario();
  await open(page, {
    ...base,
    ...extra,
    features: [...(extra.features ?? base.features ?? []), 'diagnosis'],
    settings: { ...ready.settings, ...(extra.settings ?? {}), suggestions: true },
    suggestions: extra.suggestions ?? { estimate: extra.startEstimate ?? rough },
  });
  await page.getByRole('button', { name: 'Suggest', exact: true }).click();
  const card = page.getByRole('group', { name: 'Custom recipe' });
  await expect(card).toBeVisible();
  return card;
}

test('the panel foot keeps its compact height without a reserved Improve estimate row', async ({
  page,
}) => {
  await open(page, { ...scenario(), installed: [model, 'realplksr_nomoswebphoto_x4'] });
  const foot = page.locator('.panel-foot');
  const line = foot.locator('.foot-cost');
  const estimateLink = line.getByRole('button', { name: 'estimate' });
  await expect(estimateLink).toBeVisible();
  await expect(line.getByRole('button', { name: 'Improve estimate' })).toHaveCount(0);
  await expect(line.locator('.foot-cost-value')).toHaveText('2 to 8 min');
  await expect(line).not.toContainText('·');
  const height = (await foot.boundingBox())!.height;
  // Compact single-row Time line: no permanent two-line reservation.
  expect((await line.boundingBox())!.height).toBeLessThan(36);

  await answer(page, 'estimate_start', measured);
  await page.getByRole('radio', { name: 'Best', exact: true }).click();
  await expect(line).toContainText(/4 min\s*measured/);
  await expect(line.getByRole('button')).toHaveCount(0);
  expect((await foot.boundingBox())!.height).toBe(height);

  await answer(page, 'estimate_start', rough);
  await page.getByRole('radio', { name: 'Quick', exact: true }).click();
  await expect(estimateLink).toBeVisible();
  expect((await foot.boundingBox())!.height).toBe(height);
});

test('fresh estimate links to Benchmark settings and measured shows plain measured without date', async ({
  page,
}) => {
  await open(page, { ...scenario(), installed: [model, 'realplksr_nomoswebphoto_x4'] });
  const line = page.locator('.foot-cost');
  await expect(line.locator('.foot-cost-value')).toHaveText('2 to 8 min');
  const button = line.getByRole('button', { name: 'estimate' });
  await expect(button).toHaveAttribute(
    'title',
    'A rough estimate for Apple M1 Pro class. Opens the benchmark, which measures this computer.',
  );
  await button.focus();
  await page.keyboard.press('Enter');
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await expect(settings).toBeVisible();
  await expect(settings.getByRole('tab', { name: 'Benchmark' })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await page.keyboard.press('Escape');
  await expect(settings).toHaveCount(0);

  await answer(page, 'estimate_start', measured);
  await page.getByRole('radio', { name: 'Best', exact: true }).click();
  // The Time row's value carries no date (GUI check 18 Dec, item 3).
  await expect(line).toContainText(/Time\s*4 min\s*measured/);
  // The date stays in the title and its description, not in the value shown.
  await expect(line.locator('.foot-cost-time > [aria-hidden="true"]')).not.toContainText('today');
  await expect(line.locator('.foot-cost-time')).toHaveAttribute('title', /today/);
  await expect(line.getByRole('button')).toHaveCount(0);
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
});

test('Stop keeps a completed part', async ({ page }) => {
  const card = await suggestCard(page, {
    speedProbe: { models: [model, 'nafnet_sidd_width64'], measured: partial },
  });
  await card.getByRole('button', { name: 'Improve estimate' }).focus();
  await page.keyboard.press('Enter');
  await expect(card.getByRole('button', { name: 'Stop' })).toBeFocused();
  await advance(page);
  await expect(card).toContainText('2 of 2');
  await page.keyboard.press('Enter');
  await expect(card).toContainText('about 4 min · estimate');
  await expect(card.getByRole('button', { name: 'Improve estimate' })).toBeFocused();
  await expect(card.locator('.suggestion-cost [title]').first()).toHaveAttribute(
    'title',
    /LocalSR Photo S measured today; NAFNet SIDD Width64 estimate/,
  );
  expect(await hostCalls(page, 'cancel_improve_estimate')).toHaveLength(1);
});

test('Start during a measurement queues the job and stops the measurement', async ({ page }) => {
  const card = await suggestCard(page, {
    speedProbe: { models: [model, 'nafnet_sidd_width64'], measured: partial },
  });
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(card.getByRole('button', { name: 'Stop' })).toBeVisible();
  await advance(page);
  await expect(card).toContainText('2 of 2');
  const start = page.locator('.status-actions button.primary.start');
  await expect(start).toBeEnabled();
  await start.click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  await expect(page.locator('.app-shell > [role="status"]')).toHaveText('');
  await showPane(page, 'enhance');
  await expect(card).toContainText('about 4 min · estimate');
  await expect(card.locator('.suggestion-cost [title]').first()).toHaveAttribute(
    'title',
    /LocalSR Photo S measured today; NAFNet SIDD Width64 estimate/,
  );
});

test('opening Preview stops a measurement before asking the host for the square', async ({
  page,
}) => {
  const card = await suggestCard(page, {
    features: [...(ready.features ?? []), 'speed_probe_v1', 'patch_preview'],
  });
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(card).toContainText('Measuring LocalSR Photo S');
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
  const card = await suggestCard(page, {
    speedProbe: { models: [model], measured, fail: 'memory' },
  });
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(card.getByRole('button', { name: 'Stop' })).toBeVisible();
  await advance(page);
  await expect(card).toContainText('about 2 to 8 min');
  await expect(card.getByText('Could not measure.')).toHaveAttribute(
    'title',
    'There was not enough free memory.',
  );
  await expect(card.getByRole('button', { name: 'Try again' })).toBeVisible();
});

test('a running queue leaves the estimate visible and explains the disabled control', async ({
  page,
}) => {
  await open(page, { ...scenario(), running: true, photos: 2 });
  await openUpscalerLibrary(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  await expect(library).toContainText('estimate');
  const link = library.getByRole('button', { name: 'Improve estimate' });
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
    const blockedRough = { ...rough, improve: { ...rough.improve!, blocked } };
    const card = await suggestCard(page, {
      startEstimate: blockedRough,
      suggestions: { estimate: blockedRough },
    });
    const link = card.getByRole('button', { name: 'Improve estimate' });
    await expect(link).toHaveAttribute('aria-disabled', 'true');
    await expect(link).toHaveAttribute('title', explanation);
    await link.focus();
    await page.keyboard.press('Enter');
    expect(await hostCalls(page, 'improve_estimate')).toHaveLength(0);
    if (blocked === 'benchmark_running') {
      const foot = page.locator('.foot-cost');
      await expect(foot.locator('.foot-cost-word')).toHaveText('measuring…');
      await expect(foot.getByRole('button')).toHaveCount(0);
    }
  });
}

test('library uses the same host estimate and offers to measure the model', async ({ page }) => {
  await open(page);
  await expect(page.locator('.foot-cost .foot-cost-value')).toHaveText('2 to 8 min');
  await expect(page.locator('.foot-cost').getByRole('button', { name: 'estimate' })).toBeVisible();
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
  for (const row of await rows.all()) await expect(row.locator('.time')).toContainText('estimate');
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
    'about 4 to 16 min · estimate in total',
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
  await expect(card).toContainText('adds about 2 to 8 min · estimate');
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(card.getByRole('button', { name: 'Stop' })).toBeVisible();
  await expect(
    page.locator('.foot-cost').getByRole('button', { name: 'Improve estimate' }),
  ).toHaveCount(0);
  expect((await hostCalls(page, 'improve_estimate'))[0].args).toMatchObject({
    scope: { kind: 'plan' },
  });
});

test('an older host scalar remains a whole-job estimate without a measurement control', async ({
  page,
}) => {
  await open(page, { ...ready, estimateSeconds: 240 });
  const line = page.locator('.foot-cost');
  await expect(line).toContainText(/4 min\s*measured/);
  await expect(line.getByRole('button')).toHaveCount(0);
});

test('an empty estimate offers Measure it linking to the benchmark without inventing a duration', async ({
  page,
}) => {
  await open(page, { ...scenario(), startEstimate: null, estimateSeconds: undefined });
  const line = page.locator('.foot-cost');
  const btn = line.getByRole('button', { name: 'Measure it' });
  await expect(btn).toBeVisible();
  await expect(line).toContainText('No time yet');
  await expect(btn).toHaveAttribute(
    'title',
    'LocalSR has not timed this on Apple GPU yet. Opens the benchmark, which measures this computer.',
  );
  await btn.click();
  await expect(page.getByRole('dialog', { name: 'Settings' })).toBeVisible();
});

test('a missing model remains an estimate and is named without a download', async ({ page }) => {
  const partial: Estimate = { ...rough, source: 'anchor', low: 240, high: 240, improve: undefined };
  const card = await suggestCard(page, {
    speedProbe: { models: [model], missing: ['nafnet_sidd_width64'], measured: partial },
  });
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(card.getByRole('button', { name: 'Stop' })).toBeVisible();
  await advance(page);
  await expect(card).toContainText('about 4 min · estimate');
  await expect(card.locator('.suggestion-cost [title]').first()).toHaveAttribute(
    'title',
    /1 of 2 models measured today\..*not downloaded/,
  );
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
});

test('an immediate missing-only probe leaves no measurement button', async ({ page }) => {
  const card = await suggestCard(page, {
    suggestions: { estimate: null },
    speedProbe: { models: [], missing: [model], measured },
  });
  await card.getByRole('button', { name: 'Measure it' }).click();
  await expect(card.getByRole('button', { name: 'Measure it' })).toHaveCount(0);
  await expect(card.locator('.suggestion-cost [title]').first()).toHaveAttribute(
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
      if (state === 'measuring')
        scene.startEstimate = {
          ...rough,
          improve: { ...rough.improve!, blocked: 'benchmark_running' },
        };
      if (state === 'old') scene.startEstimate = old;
      if (state === 'busy') {
        scene.running = true;
        scene.photos = 2;
      }
      await open(page, scene);
      const line = page.locator('.foot-cost');
      await expect(line).toBeVisible();
      if (state === 'rough' || state === 'busy') {
        await expect(line.locator('.foot-cost-value')).toHaveText('2 to 8 min');
        await expect(line.getByRole('button', { name: 'estimate' })).toBeVisible();
      }
      if (state === 'measuring') {
        await expect(line.locator('.foot-cost-value')).toHaveText('2 to 8 min');
        await expect(line.locator('.foot-cost-word')).toHaveText('measuring…');
        await expect(line.getByRole('button')).toHaveCount(0);
      }
      if (state === 'measured') {
        await expect(line.locator('.foot-cost-value')).toHaveText('4 min');
        await expect(line.locator('.foot-cost-word')).toHaveText('measured');
        await expect(line.getByRole('button')).toHaveCount(0);
      }
      if (state === 'old') {
        await expect(line.locator('.foot-cost-value')).toHaveText('4 min');
        await expect(line.getByRole('button', { name: 'estimate' })).toBeVisible();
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
    await expect(library.getByText('measured', { exact: true }).first()).toBeVisible();
    await expect(library.getByText('estimate', { exact: true }).first()).toBeVisible();
    await expect(library).toHaveScreenshot(`library-times-labels-${appearance}.png`);
  });
  test(`estimate wraps at narrow width ${appearance} @visual`, async ({ page }) => {
    const scene = scenario();
    scene.settings = { ...ready.settings, appearance };
    scene.startEstimate = { ...rough, seconds: 6000, low: 3000, high: 13800 };
    await open(page, scene);
    const line = page.locator('.foot-cost');
    await expect(line.locator('.foot-cost-value')).toHaveText('50 min to 3 h 50 min');
    const box = await line.boundingBox();
    const val = await line.locator('.foot-cost-value').boundingBox();
    const link = await line.getByRole('button', { name: 'estimate' }).boundingBox();
    expect(box && val && link).toBeTruthy();
    expect(link!.x >= box!.x && link!.x + link!.width <= box!.x + box!.width + 1).toBeTruthy();
    expect(link!.x >= val!.x + val!.width - 1 || link!.y >= val!.y + val!.height - 1).toBeTruthy();
    await expect(line).toHaveScreenshot(`estimate-foot-wrap-${appearance}.png`);
  });
}
