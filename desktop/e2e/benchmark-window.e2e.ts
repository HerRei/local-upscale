import { expect, test, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { openApp, openUpscalerLibrary, showPane } from './app';
import { advanceBenchmark, benchmarkRun, emit, hostCalls, type Scenario } from './fake-host';
import { ready } from './fixtures';

const estimate = (seconds: number, source: 'catalog' | 'benchmark' = 'catalog') => ({
  seconds,
  low: seconds,
  high: seconds,
  source,
  measured_at: null,
  parts: [],
});
// An engine with Benchmark v4: nothing to download, and every run ends with a model-type phase
// that estimates every model, downloaded or not.
const scenario: Scenario = {
  ...ready,
  features: ['image', 'remove_find', 'benchmark_v4'],
  benchmark: 'idle' as const,
  leaderboard: { entries: [] },
  benchmarkWindow: {
    plan: {
      score: estimate(180),
      model_speeds: { models: 2, estimate: estimate(120) },
      kandinsky: { installed: true, estimate: estimate(60) },
    },
    rows: [
      {
        model_id: 'localsr_quick_x4_v1',
        name: 'Quick Model',
        group: 'upscale',
        role: 'Quick',
        device_id: 'mps',
        device_name: 'Apple GPU',
        estimate: estimate(10),
        state: 'idle',
      },
      {
        model_id: 'nafnet_sidd_width64',
        name: 'NAFNet',
        group: 'fix',
        role: 'Noise',
        device_id: 'mps',
        device_name: 'Apple GPU',
        estimate: estimate(40),
        state: 'idle',
        installed: false,
      },
    ],
    shared: [
      {
        profile_id: 'pulse_cacbe07b',
        device_type: 'mps',
        precision: 'fp16',
        unit: 'out_mp',
        seconds: 1.5,
        cv_percent: 2,
      },
    ],
  },
};
async function panel(page: Page) {
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await settings.getByRole('tab', { name: 'Benchmark' }).click();
  return settings;
}

test('one Run button: the time before Run, no tick, and the run times model types', async ({
  page,
}) => {
  await openApp(page, scenario);
  const settings = await panel(page);
  await expect(settings.getByText(/Takes about 5 min/)).toBeVisible();
  // v4 times model types, not installed models: no tick, no Kandinsky, nothing to download.
  await expect(settings.locator('.benchmark-panel').getByRole('checkbox')).toHaveCount(0);
  await expect(settings.getByLabel('Include Kandinsky')).toHaveCount(0);
  await settings.getByRole('button', { name: 'Run benchmark', exact: true }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
  const call = (await hostCalls(page, 'start_benchmark'))[0];
  expect(call.args).toMatchObject({ input: { model_speeds: true } });
});

test('a model that is not downloaded is listed with an estimate and marked', async ({ page }) => {
  await openApp(page, scenario);
  const settings = await panel(page);
  const table = settings.getByRole('table', { name: 'How long models take on this computer' });
  await expect(table.getByRole('columnheader', { name: 'Source' })).toBeVisible();
  await expect(table.getByRole('rowheader', { name: /NAFNet/ })).toContainText('Not downloaded');
  // Rows carry the library's name for the catalog model, not the host's row name (D2-06).
  await expect(table.getByRole('rowheader', { name: /LocalSR Photo S/ })).not.toContainText(
    'Not downloaded',
  );
});

test('German time ranges and logarithmic axis labels fit at the default window size', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1376, height: 900 });
  const [quick, slow] = scenario.benchmarkWindow!.rows;
  await openApp(page, {
    ...scenario,
    settings: { ...ready.settings, language: 'de' },
    benchmarkWindow: {
      ...scenario.benchmarkWindow!,
      rows: [
        {
          ...quick,
          name: 'SPAN 4x NomosUni — Quick',
          device_name: 'CPU',
          installed: false,
          estimate: { ...estimate(3), low: 1, high: 6 },
        },
        {
          ...slow,
          name: 'Real-ESRGAN ×2 — Compact',
          device_name: 'CPU',
          estimate: { ...estimate(100), low: 40, high: 180 },
        },
        {
          ...slow,
          model_id: 'slow',
          name: 'Slow Model',
          device_name: 'CPU',
          estimate: estimate(600),
        },
      ],
    },
  });
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: 'Einstellungen' });
  await settings.getByRole('tab', { name: 'Benchmark' }).click();
  const table = settings.getByRole('table', { name: 'Laufzeit der Modelle auf diesem Computer' });
  for (const name of [/≈ 1 bis 6 s/, /≈ 40 s bis 3 min/]) {
    const cell = table.getByRole('cell', { name });
    await expect(cell).toBeVisible();
    const lineCount = await cell.evaluate((element) => {
      const range = document.createRange();
      range.selectNodeContents(element);
      return new Set(Array.from(range.getClientRects(), (rect) => rect.top)).size;
    });
    expect.soft(lineCount, name.toString()).toBe(1);
    await expect.soft(cell).toHaveCSS('white-space', 'nowrap');
  }
  const axis = (await table.locator('.speed-axis').boundingBox())!;
  expect(axis.width).toBeLessThan(140);
  const labels = table.locator('.speed-axis span');
  await expect(labels).toHaveCount(4);
  const boxes = await labels.evaluateAll((elements) =>
    elements.map((element) => element.getBoundingClientRect().toJSON()),
  );
  for (const [index, box] of boxes.entries()) {
    expect.soft(box.left).toBeGreaterThanOrEqual(axis.x - 1);
    expect.soft(box.right).toBeLessThanOrEqual(axis.x + axis.width + 1);
    for (const other of boxes.slice(index + 1)) {
      expect
        .soft(box.right <= other.left || box.bottom <= other.top || other.bottom <= box.top)
        .toBe(true);
    }
  }
});

test('the benchmark table and model library show the same reference time', async ({ page }) => {
  const reference = scenario.benchmarkWindow!.rows[0].estimate;
  await openApp(page, {
    ...scenario,
    modelTimes: [{ model_id: 'localsr_quick_x4_v1', estimate: reference }],
  });
  const settings = await panel(page);
  const table = settings.getByRole('table', { name: 'How long models take on this computer' });
  const time = await table.getByText('≈ 10 s').textContent();
  await settings.getByRole('button', { name: 'Close settings' }).click();
  await showPane(page, 'enhance');
  await openUpscalerLibrary(page);
  await expect(
    page.getByRole('dialog', { name: 'Model library' }).getByText(time!, { exact: true }).first(),
  ).toBeVisible();
});

test('share lists the model speeds and sends the exact displayed bytes', async ({ page }) => {
  await openApp(page, scenario);
  await panel(page);
  await benchmarkRun(page, 'start');
  await page.waitForTimeout(300);
  await benchmarkRun(page, 'finish');
  const dialog = page.getByRole('dialog', { name: 'Share this result on the public leaderboard?' });
  await expect(dialog.getByText('Model type speeds', { exact: true })).toBeVisible();
  await expect(dialog).toContainText('1 model type:');
  await dialog.getByRole('button', { name: /Show the exact data/ }).click();
  const shown = (await dialog.locator('pre').textContent()) ?? '';
  const body = JSON.parse(shown);
  expect(body.schema_version).toBe(3);
  expect(body.arch_speeds).toEqual(scenario.benchmarkWindow!.shared);
  expect(body.sweep_revision).toBe(1);
  expect(body).not.toHaveProperty('model_speeds');
  expect(shown).not.toContain('private_custom_model');
  await dialog.getByRole('button', { name: 'Share', exact: true }).click();
  const calls = await hostCalls(page, 'submit_benchmark_leaderboard');
  expect(calls).toHaveLength(1);
  expect((calls[0].args as { body: string }).body).toBe(shown);
});

test('live rows fill and cancel keeps completed measurements without saving a score', async ({
  page,
}) => {
  await openApp(page, scenario);
  const settings = await panel(page);
  await benchmarkRun(page, 'start');
  const table = settings.getByRole('table', { name: 'How long models take on this computer' });
  await expect(table.getByText('waiting')).toHaveCount(2);
  await table.scrollIntoViewIfNeeded();
  const before = (await table.getByRole('rowheader', { name: 'NAFNet' }).boundingBox())!.y;
  await advanceBenchmark(page);
  await expect(table.getByText('measuring…')).toBeVisible();
  await advanceBenchmark(page);
  await expect(table.getByText('measured', { exact: true })).toBeVisible();
  expect((await table.getByRole('rowheader', { name: 'NAFNet' }).boundingBox())!.y).toBe(before);
  await settings.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(table.getByText('measured', { exact: true })).toBeVisible();
  await expect(settings.locator('.benchmark-hero-score')).toHaveCount(0);
  await expect(
    settings.getByRole('status').filter({ hasText: 'Benchmark cancelled. 1 model was timed.' }),
  ).toHaveCount(1);
  await settings.getByRole('button', { name: 'Forget measured speeds…' }).click();
  await expect(settings.getByText('Forget all measured speeds on this computer?')).toBeVisible();
  await settings.getByRole('button', { name: 'Forget', exact: true }).click();
  await expect(settings.getByText('Measured speeds forgotten.')).toBeAttached();
  await expect(table.getByText('estimate', { exact: true })).toHaveCount(2);
});

test('an old cleared tick does not skip model types; a run that timed none says so', async ({
  page,
}) => {
  // Stored by the tick that 0.8.0 had before every v4 run timed model types.
  await page.addInitScript(() => localStorage.setItem('localsr.benchmark.model-speeds', 'false'));
  await openApp(page, scenario);
  const settings = await panel(page);
  await settings.getByRole('button', { name: 'Run benchmark', exact: true }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
  expect((await hostCalls(page, 'start_benchmark'))[0].args).toMatchObject({
    input: { model_speeds: true },
  });
  // The model-type phase ends without a row (cancelled after the score, or nothing fit).
  await benchmarkRun(page, 'finish-without-model-types');
  const dialog = page.getByRole('dialog', { name: 'Share this result on the public leaderboard?' });
  const speedsLine = dialog
    .getByText('Model type speeds', { exact: true })
    .locator('xpath=following-sibling::dd[1]');
  await expect(speedsLine).toHaveText('none');
  await dialog.getByRole('button', { name: /Show the exact data/ }).click();
  const body = JSON.parse((await dialog.locator('pre').textContent()) ?? '');
  expect(body.arch_speeds).toEqual([]);
  expect(body.sweep_revision).toBe(0);
  expect(await hostCalls(page, 'submit_benchmark_leaderboard')).toHaveLength(0);
  await dialog.getByRole('button', { name: "Don't share" }).click();
  await expect(settings.getByText('Model speeds were not measured in this run.')).toBeVisible();
});

for (const theme of ['light', 'dark'] as const) {
  test(`@visual benchmark window states in ${theme}`, async ({ page }) => {
    await openApp(page, { ...scenario, settings: { ...ready.settings, appearance: theme } });
    const settings = await panel(page);
    const window = settings.locator('.benchmark-panel');
    await expect(window.getByText(/Takes about 5 min/)).toBeVisible();
    await expect(settings).toHaveScreenshot(`benchmark-before-run-${theme}.png`);
    await benchmarkRun(page, 'start');
    await expect(window.getByText(/Running · Quick/)).toBeVisible();
    await emit(page, 'worker-message', {
      type: 'benchmark_tile',
      data: {
        job_id: 'benchmark-1',
        device: 'mps',
        scene_id: 's1-classroom',
        model_name: 'Quick Model',
        phase: 'started',
        output_x: 0,
        output_y: 0,
        output_width: 256,
        output_height: 256,
        image_width: 1024,
        image_height: 1024,
        completed_tiles: 0,
        total_tiles: 16,
      },
    });
    await expect(settings.getByLabel('Tile currently being rendered')).toBeVisible();
    await expect(settings).toHaveScreenshot(`benchmark-running-score-${theme}.png`);
    await advanceBenchmark(page);
    await advanceBenchmark(page);
    await expect(window.getByText('measured', { exact: true })).toBeVisible();
    const violations = await new AxeBuilder({ page }).include('.benchmark-panel').analyze();
    expect(
      violations.violations.filter((v) => v.impact === 'critical' || v.impact === 'serious'),
    ).toEqual([]);
    await settings.locator('.benchmark-speed-card').scrollIntoViewIfNeeded();
    await expect(settings).toHaveScreenshot(`benchmark-running-models-${theme}.png`);
    await benchmarkRun(page, 'finish');
    const dialog = page.getByRole('dialog', {
      name: 'Share this result on the public leaderboard?',
    });
    await expect(dialog.getByText('Model type speeds', { exact: true })).toBeVisible();
    await expect(dialog).toHaveScreenshot(`benchmark-share-speeds-${theme}.png`);
    await dialog.getByRole('button', { name: "Don't share" }).click();
    const doneViolations = await new AxeBuilder({ page }).include('.benchmark-panel').analyze();
    expect(
      doneViolations.violations.filter((v) => v.impact === 'critical' || v.impact === 'serious'),
    ).toEqual([]);
    await settings.locator('.benchmark-speed-card').scrollIntoViewIfNeeded();
    await expect(settings).toHaveScreenshot(`benchmark-done-${theme}.png`);
  });
}

for (const theme of ['light', 'dark'] as const) {
  test(`@visual benchmark models in ${theme} colour-blind palette`, async ({ page }) => {
    await openApp(page, {
      ...scenario,
      settings: { ...ready.settings, appearance: theme, colour_blind_palette: true },
    });
    const settings = await panel(page);
    await benchmarkRun(page, 'start');
    await advanceBenchmark(page);
    await advanceBenchmark(page);
    await expect(settings.getByText('measured', { exact: true })).toBeVisible();
    await settings.locator('.benchmark-speed-card').scrollIntoViewIfNeeded();
    await expect(settings).toHaveScreenshot(`benchmark-running-models-${theme}-colour-blind.png`);
  });
}

test('a run on the CPU engine beside an unused graphics card asks first', async ({ page }) => {
  await openApp(page, { ...scenario, devices: 'cpu' });
  const settings = await panel(page);
  const run = settings.getByRole('button', { name: 'Run benchmark', exact: true });
  await run.click();
  const change = settings.getByRole('button', { name: 'Change engine…' });
  await expect(change).toBeFocused();
  await expect(settings.getByText(/won't measure your graphics card/)).toBeVisible();
  const axe = await new AxeBuilder({ page }).include('.benchmark-hw-card').analyze();
  expect(axe.violations).toEqual([]);
  expect(await hostCalls(page, 'start_benchmark')).toHaveLength(0);

  await change.click();
  const engine = page.getByRole('dialog', { name: 'Engine', exact: true });
  await expect(engine).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(engine).toBeHidden();

  await settings.getByRole('button', { name: 'Run on CPU anyway' }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_benchmark')).length).toBe(1);
});
