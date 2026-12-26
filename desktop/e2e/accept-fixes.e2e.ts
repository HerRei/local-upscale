import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane, openUpscalerLibrary } from './app';
import { answer, hostCalls, type Scenario } from './fake-host';
import { ready } from './fixtures';
import { explanation, quicker } from './apx-fixture';
import type { Estimate } from '../src/lib/types';

const model = 'localsr_quick_x4_v1';
const best = 'realplksr_nomoswebphoto_x4';
const naf = 'nafnet_sidd_width64';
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
const basic = (): Scenario => ({
  ...ready,
  features: [...(ready.features ?? []), 'speed_probe_v1'],
  startEstimate: rough,
  speedProbe: { models: [model], measured },
});
const suggestion = (): Scenario => ({
  ...basic(),
  features: [
    ...(basic().features ?? []),
    'diagnosis',
    'fix_strength',
    'stage_params_and_masks',
    'patch_preview',
  ],
  installed: [model, best, naf, 'fbcnn_color'],
  settings: { ...ready.settings, quality: 'best', selected_model_id: best, suggestions: true },
  suggestions: { estimate: rough, explain: explanation, alternatives: [quicker] },
});
async function open(page: Page, scene = basic()) {
  await page.clock.setFixedTime(new Date('2026-12-13T12:00:00Z'));
  await openApp(page, scene);
  await showPane(page, 'enhance');
}
async function advance(page: Page) {
  await page.evaluate(() => window.__fakeHost.advanceSpeedProbe());
}
async function suggest(page: Page, scene = suggestion()) {
  await open(page, scene);
  await page.getByRole('button', { name: 'Suggest', exact: true }).click();
  await expect(
    page.getByRole('group', { name: 'Custom recipe' }).getByText('Found: Strong noise'),
  ).toBeVisible();
}

test('1 checked plan and Stop survive the native busy snapshot', async ({ page }) => {
  await suggest(page);
  const card = page.getByRole('group', { name: 'Custom recipe' });
  await card.getByRole('button', { name: 'Improve estimate' }).focus();
  await page.keyboard.press('Space');
  await expect
    .poll(
      async () =>
        await page.evaluate(
          async () =>
            ((await window.__TAURI_INTERNALS__.invoke('get_snapshot')) as any).runtime.autopilot
              .reason.code,
        ),
    )
    .toBe('busy');
  await expect(card.getByRole('button', { name: 'Stop' })).toBeFocused();
  await expect(card.getByRole('button', { name: 'Use the quicker plan' })).toBeVisible();
});

test('2 trials replace the estimate and restore focus after Stop', async ({ page }) => {
  const second = 'localsr_best_x4_v1';
  await open(page, {
    ...basic(),
    installed: [model, second],
    trialEstimate: rough,
    speedProbe: { models: [model, second], measured },
  });
  await page.locator('.foot-plan').click();
  await page.getByRole('button', { name: 'Try others on this photo (upscalers)' }).click();
  const lib = page.getByRole('dialog', { name: 'Model library' });
  for (const name of [/LocalSR Photo S/, /LocalSR Photo M/])
    await lib.getByRole('checkbox', { name }).check();
  const summary = lib.locator('.trial-summary');
  await summary.getByRole('button', { name: 'Improve estimate' }).focus();
  await page.keyboard.press('Space');
  await advance(page);
  await expect(summary).toContainText('2 of 2');
  await expect(summary).not.toContainText('estimate in total');
  await expect(
    summary.locator('.progress-text').locator('xpath=ancestor::*[@aria-live="polite"]'),
  ).toHaveCount(0);
  await page.keyboard.press('Enter');
  await expect(summary.getByRole('button', { name: 'Improve estimate' })).toBeFocused();
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
});

test('3 library measurement ends on the result line', async ({ page }) => {
  await open(page, { ...basic(), modelTimes: [{ model_id: model, estimate: rough }] });
  await openUpscalerLibrary(page);
  const lib = page.getByRole('dialog', { name: 'Model library' });
  await lib
    .getByRole('button', { name: /^LocalSR Photo S/ })
    .first()
    .click();
  const link = lib.getByRole('button', { name: 'Improve estimate' });
  await link.focus();
  await page.keyboard.press('Enter');
  await expect(lib.getByRole('button', { name: 'Stop' })).toBeFocused();
  await advance(page);
  await expect(lib.locator('.time-basis')).toContainText('Measured on');
  await expect(lib.locator('.time-basis')).toBeFocused();
});

test('4 foot stays compact and stable across estimate and measured states', async ({ page }) => {
  await open(page, {
    ...basic(),
    installed: [model, best],
    startEstimate: { ...rough, seconds: 6000, low: 3000, high: 13800 },
  });
  const foot = page.locator('.panel-foot');
  const line = page.locator('.foot-cost');
  await expect(line.locator('.foot-cost-value')).toHaveText('50 min to 3 h 50 min');
  await expect(line.getByRole('button', { name: 'estimate' })).toBeVisible();
  const box = async () => {
    const r = await foot.boundingBox();
    return [r?.y, r?.height];
  };
  const before = await box();
  await answer(page, 'estimate_start', measured);
  await page.getByRole('radio', { name: 'Best', exact: true }).click();
  await expect(line).toContainText(/4 min\s*measured/);
  expect(await box()).toEqual(before);
});

test('5 card time exposes spoken duration and description', async ({ page }) => {
  await suggest(page);
  const cost = page.locator('.suggestion-cost');
  await expect(cost.locator('[aria-describedby] .visually-hidden')).toHaveText(
    'adds about 2 to 8 minutes, estimate',
  );
  await expect(cost.locator('[aria-description], [aria-describedby]')).toHaveCount(1);
});

test('6 refused main plan uses the agreed wording', async ({ page }) => {
  await suggest(page, {
    ...suggestion(),
    suggestions: { ...suggestion().suggestions, refuseUse: true },
  });
  const card = page.getByRole('group', { name: 'Custom recipe' });
  await card.getByRole('button', { name: 'Use', exact: true }).click();
  await expect(card).toContainText('Not used: the photo or the settings changed.');
});

for (const theme of ['light', 'dark'] as const) {
  for (const choice of ['main', 'quicker'] as const) {
    test(`refusal stays visible and preserves focus: ${choice}, ${theme}`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme });
      await suggest(page, {
        ...suggestion(),
        suggestions: { ...suggestion().suggestions, refuseUse: true },
      });
      const card = page.getByRole('group', { name: 'Custom recipe' });
      const use = card.getByRole('button', {
        name: choice === 'main' ? 'Use' : 'Use the quicker plan',
        exact: true,
      });
      const refusal = card.locator('.suggestion-refused');
      const expectVisible = async () => {
        await expect(refusal).toHaveText('Not used: the photo or the settings changed.');
        await expect
          .poll(() =>
            refusal.evaluate((element) => {
              const scroll = element.closest('.inspector-scroll') as HTMLElement;
              const message = element.getBoundingClientRect();
              const rect = scroll.getBoundingClientRect();
              const top = rect.top + scroll.clientTop;
              return message.top >= top && message.bottom <= top + scroll.clientHeight;
            }),
          )
          .toBe(true);
      };
      await use.click();
      await expectVisible();
      await use.focus();
      await page.keyboard.press('Enter');
      await expectVisible();
      await expect(use).toBeFocused();
    });
  }
}

test('fixture retry assigns a new probe ID', async ({ page }) => {
  await suggest(page, {
    ...suggestion(),
    speedProbe: { models: [model], measured, fail: 'memory' },
  });
  const card = page.getByRole('group', { name: 'Custom recipe' });
  await card.getByRole('button', { name: 'Improve estimate' }).focus();
  await page.keyboard.press('Space');
  await advance(page);
  await expect(card.getByRole('button', { name: 'Try again' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(card.getByRole('button', { name: 'Stop' })).toBeFocused();
  expect(await hostCalls(page, 'improve_estimate')).toHaveLength(2);
});

test('polish keeps duration numbers with their units', async ({ page }) => {
  await suggest(page);
  await page.getByRole('button', { name: /Why this plan/ }).click();
  const why = page.locator('.why');
  expect(await why.textContent()).toContain('40\u00a0s');
  expect(await page.locator('.instead').textContent()).toContain('2\u00a0min');
});

test('1 quicker Use changes settings for later jobs while a job runs', async ({ page }) => {
  await suggest(page, { ...suggestion(), startRuns: true });
  const card = page.getByRole('group', { name: 'Custom recipe' });
  await page.locator('.status-actions button.primary.start').click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  await showPane(page, 'enhance');
  await expect(card.getByRole('button', { name: 'Use the quicker plan' })).toBeEnabled();
  await card.getByRole('button', { name: 'Use the quicker plan' }).click();
  await expect(card).toContainText('Quicker plan in use');
  const settings = await page.evaluate(
    async () => ((await window.__TAURI_INTERNALS__.invoke('get_snapshot')) as any).settings,
  );
  expect(settings.quality).toBe('quick');
});

test('3 keyboard focus reveals Improve above the pinned library actions', async ({
  page,
}, info) => {
  await open(page, { ...basic(), modelTimes: [{ model_id: model, estimate: rough }] });
  await openUpscalerLibrary(page);
  const lib = page.getByRole('dialog', { name: 'Model library' });
  await lib
    .getByRole('button', { name: /^LocalSR Photo S/ })
    .first()
    .click();
  const link = lib.getByRole('button', { name: 'Improve estimate' });
  const previous = lib
    .locator('.detail')
    .getByRole('radiogroup', { name: 'Example picture' })
    .getByRole('radio')
    .last();
  if (await previous.count()) await previous.focus();
  else await lib.locator('.list button.row').last().focus();
  for (let i = 0; i < 40; i++) {
    await page.keyboard.press(info.project.name.startsWith('webkit') ? 'Alt+Tab' : 'Tab');
    if (await link.evaluate((element) => element === document.activeElement)) break;
  }
  await expect(link).toBeFocused();
  expect(
    await link.evaluate((element) => {
      const r = element.getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === element;
    }),
  ).toBe(true);
});

test('5 measurement status speaks full duration at start and result at end', async ({ page }) => {
  await suggest(page);
  const status = page.getByRole('status', { name: 'Estimate measurement' });
  const card = page.getByRole('group', { name: 'Custom recipe' });
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await expect(status).toHaveText('Measuring 1 model, about 15 seconds.');
  await advance(page);
  await expect(status).toHaveText('Measured. about 4 minutes, measured.');
});

test('2 Stop announces the partial result once', async ({ page }) => {
  await suggest(page, { ...suggestion(), speedProbe: { models: [model, naf], measured } });
  const card = page.getByRole('group', { name: 'Custom recipe' });
  const status = page.getByRole('status', { name: 'Estimate measurement' });
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await advance(page);
  await expect(card).toContainText('2 of 2');
  await card.getByRole('button', { name: 'Stop' }).click();
  await expect(status).toContainText('1 of 2 measured.');
});

test('2 Stop before the first model announces no measurements', async ({ page }) => {
  await suggest(page, { ...suggestion(), speedProbe: { models: [model, naf], measured } });
  const card = page.getByRole('group', { name: 'Custom recipe' });
  const status = page.getByRole('status', { name: 'Estimate measurement' });
  await card.getByRole('button', { name: 'Improve estimate' }).click();
  await card.getByRole('button', { name: 'Stop' }).click();
  await expect(status).toHaveText('0 of 2 measured. about 2 to 8 minutes, estimate.');
});
