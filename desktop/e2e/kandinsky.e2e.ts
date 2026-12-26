import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, openUpscalerLibrary, showPane } from './app';
import { hostCalls } from './fake-host';
import { kandinsky, kandinskyMid, kandinskySmall, ready, upscale, video } from './fixtures';

// Kandinsky ImageSR 2.0 (Labs) in the Enhance panel and the Model library, against the fake
// host (docs/design/kandinsky-imagesr.md). The preview patch, the download and the recipes of
// the model are in preview-patch.e2e.ts, downloads.e2e.ts and recipes.e2e.ts.

const Q8 = 'kandinsky_imagesr_2_q8';
const QUICK = 'localsr_quick_x4_v1';

/** Q8 downloaded and chosen. */
const installed = { ...kandinsky, installed: [QUICK, Q8] };
/** Quick chosen on a card that meets the Q8 minimum. */
const quick = {
  ...kandinsky,
  memoryGb: 4,
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
  concurrentDownloads: true,
};

async function panel(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  const later = page.getByRole('button', { name: 'Not now' });
  if (await later.isVisible()) await later.click();
}

const creativityGroup = (page: Page) => page.getByRole('radiogroup', { name: 'Creativity' });
const creativityStop = (page: Page, name: 'Faithful' | 'Balanced' | 'Creative') =>
  creativityGroup(page).getByRole('radio', { name });
const activeCreativity = (page: Page) =>
  creativityGroup(page).locator('[role="radio"][aria-checked="true"]');
const plan = (page: Page) => page.locator('.foot-plan');
const size = (page: Page, name: string) =>
  page.getByRole('radiogroup', { name: 'Size' }).getByRole('radio', { name });

async function openLibrary(page: Page) {
  await openUpscalerLibrary(page);
  return page.getByRole('dialog', { name: 'Model library' });
}

test.describe('Kandinsky ImageSR', () => {
  test('choosing it in the library', async ({ page }) => {
    await openApp(page, quick);
    await panel(page);
    const library = await openLibrary(page);
    await expect(library.getByText('Generative · Labs')).toBeVisible();
    await library.getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ }).click();
    await library
      .getByRole('list', { name: 'Sizes of this model' })
      .getByRole('button', { name: /Q8/ })
      .click();
    await library.getByRole('button', { name: 'Use for this job' }).click();
    await expect(library).toHaveCount(0);
    await expect(page.locator('.upscale-model-name-text')).toHaveText('Kandinsky ImageSR 2.0 Q8');
    await expect(activeCreativity(page)).toHaveText('Balanced');
    await expect(page.locator('.upscale-model-row .plan-note:not(.try-others)')).toContainText(
      '4.4 GB download',
    );
    await page.getByRole('button', { name: 'Download 4.4 GB, then upscale' }).click();
    await expect(page.locator('.status-copy strong')).toContainText('Downloading Kandinsky');
    expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);
  });

  test('the arrow keys change the creativity and the plan line follows', async ({ page }) => {
    await openApp(page, installed);
    await panel(page);
    await expect(plan(page)).toHaveAttribute('title', 'Upscale 4×');
    const stops = creativityGroup(page);
    await expect(stops).toBeVisible();
    await creativityStop(page, 'Balanced').focus();
    await expect(stops.locator(':focus')).toHaveCount(1);
    await page.keyboard.press('End');
    await expect(activeCreativity(page)).toHaveText('Creative');
    await expect(plan(page)).toHaveAttribute('title', 'Upscale 4× (Creative)');
    await page.keyboard.press('Home');
    await expect(activeCreativity(page)).toHaveText('Faithful');
    await expect(plan(page)).toHaveAttribute('title', 'Upscale 4× (Faithful)');
    await page.keyboard.press('ArrowRight');
    await expect(activeCreativity(page)).toHaveText('Balanced');
    await expect(plan(page)).toHaveAttribute('title', 'Upscale 4×');
    await expect(creativityStop(page, 'Balanced')).toBeFocused();
    expect(
      (await hostCalls(page, 'save_settings')).some(
        (call) =>
          (call.args as { settings: { primary_params?: { creativity: number } } }).settings
            .primary_params?.creativity === 0,
      ),
    ).toBe(true);
  });

  test('clicking a stop saves it inline and clicking outside keeps the row visible', async ({
    page,
  }) => {
    await openApp(page, installed);
    await panel(page);
    await creativityStop(page, 'Creative').click();
    await expect(plan(page)).toHaveAttribute('title', 'Upscale 4× (Creative)');
    await expect(creativityGroup(page)).toBeVisible();
    await page.locator('#preset-label').click();
    await expect(creativityGroup(page)).toBeVisible();
    await expect(activeCreativity(page)).toHaveText('Creative');
  });

  test('Same size runs the model', async ({ page }) => {
    await openApp(page, installed);
    await panel(page);
    await size(page, 'Same size').click();
    await expect(plan(page)).toHaveAttribute('title', 'Enhance');
    await expect(page.getByRole('button', { name: 'Restore' })).toBeEnabled();
    await expect(creativityGroup(page)).toBeVisible();
    await page.getByRole('button', { name: 'Restore' }).click();
    await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
    const input = (
      (await hostCalls(page, 'start_jobs'))[0].args as {
        input: { task: string; output_scale: number; model_id: string };
      }
    ).input;
    expect(input).toMatchObject({ task: 'upscale', output_scale: 1, model_id: Q8 });
  });

  test('the Creativity line and Custom model state keep Preset and Method steady above them', async ({
    page,
  }) => {
    const withCutout = {
      ...kandinsky,
      installed: [QUICK, Q8],
      features: [...(kandinsky.features ?? []), 'image_background_removal'],
      settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
    };
    await openApp(page, withCutout);
    await panel(page);
    // Rows are measured inside the scrolling body: opening the library from the row below
    // may scroll it.
    const top = (locator: Locator) =>
      locator.evaluate(
        (el) =>
          el.getBoundingClientRect().y -
          el.closest('.inspector-scroll')!.getBoundingClientRect().y +
          el.closest('.inspector-scroll')!.scrollTop,
      );
    const tops = async () => ({
      preset: await top(page.getByRole('radiogroup', { name: 'Preset' })),
      method: await top(page.getByRole('radiogroup', { name: 'Method' })),
      background: await top(
        page
          .getByRole('region', { name: 'Clean up' })
          .getByRole('checkbox', { name: 'Remove background' }),
      ),
    });
    const before = await tops();
    const library = await openLibrary(page);
    await library.getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ }).click();
    await library
      .getByRole('list', { name: 'Sizes of this model' })
      .getByRole('button', { name: /Q8/ })
      .click();
    await library.getByRole('button', { name: 'Use for this job' }).click();
    await expect(creativityGroup(page)).toBeVisible();
    const after = await tops();
    // Preset reserves `.preset-meta` space, so neither Preset nor Method shifts vertically.
    await expect(
      page.getByRole('radiogroup', { name: 'Method' }).getByRole('radio', { name: 'Redraw' }),
    ).toHaveAttribute('aria-checked', 'true');
    expect(Math.abs(after.preset - before.preset)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(after.method - before.method)).toBeLessThanOrEqual(0.5);
    const row = (await page.locator('.creativity-row').boundingBox())!;
    expect(row.height).toBeGreaterThan(20);
    expect(row.height).toBeLessThan(70);
    expect(after.background).toBeGreaterThan(await top(page.locator('.creativity-row')));
  });

  for (const scale of [100, 125]) {
    test(`nothing is cut at interface_scale ${scale} and the creativity controls fit inside the column`, async ({
      page,
    }) => {
      await openApp(page, {
        ...installed,
        settings: { ...installed.settings, interface_scale: scale },
      });
      await panel(page);
      const line = page.locator('.creativity-row');
      const cut = await line
        .locator('.panel-label, [role="radio"]')
        .evaluateAll((els) =>
          els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
        );
      expect(cut).toEqual([]);
      // The model name may end in an ellipsis; its title holds the custom pick explanation.
      await expect(page.locator('.upscale-model-name')).toHaveAttribute(
        'title',
        'Chosen by you. Pick Quick or Best to go back.',
      );
      const column = (await page.locator('.inspector-scroll').boundingBox())!;
      const view = page.viewportSize()!;
      const group = (await creativityGroup(page).boundingBox())!;
      expect(group.x).toBeGreaterThanOrEqual(column.x - 0.5);
      expect(group.y).toBeGreaterThanOrEqual(0);
      expect(group.x + group.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
      expect(group.x + group.width).toBeLessThanOrEqual(view.width);
      expect(group.y + group.height).toBeLessThanOrEqual(view.height);
      const inner = await creativityGroup(page)
        .locator('[role="radio"]')
        .evaluateAll((els) =>
          els
            .filter((el) => el.scrollWidth > el.clientWidth)
            .map(
              (el) => `${el.textContent?.trim().slice(0, 20)} ${el.scrollWidth}/${el.clientWidth}`,
            ),
        );
      expect(inner).toEqual([]);
      const fastRow = page.locator('.panel-switch-row');
      await expect(fastRow).toBeVisible();
      const fastLabel = fastRow.locator('label[for="fast-preview-decoder"]');
      const fastLabelBox = (await fastLabel.boundingBox())!;
      // Single-line label rather than wrapping into the narrow 76 px key column.
      expect(fastLabelBox.height).toBeLessThan(scale === 100 ? 26 : 32);
      const fastToggle = (await page
        .getByRole('switch', { name: 'Fast preview decoder' })
        .boundingBox())!;
      expect(fastToggle.x + fastToggle.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    });
  }

  test('a card with too little memory tags both quantisations and cannot take either', async ({
    page,
  }) => {
    await openApp(page, { ...kandinskySmall, settings: { ...ready.settings } });
    await panel(page);
    const library = await openLibrary(page);
    const familyRow = library.getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ });
    await expect(familyRow).toHaveCount(1);
    await expect(familyRow.locator('.pill.bad')).toHaveText('Needs 4 GB GPU');
    await familyRow.click();
    const quants = library.getByRole('list', { name: 'Sizes of this model' }).getByRole('button');
    await expect(quants).toHaveCount(2);
    await expect(quants.nth(0)).toContainText('graphics card 4 GB+ · Mac 16 GB+');
    await expect(quants.nth(1)).toContainText('graphics card 16 GB+ · Mac 24 GB+');
    for (const index of [0, 1]) {
      await quants.nth(index).click();
      await expect(library.getByRole('button', { name: 'Use for this job' })).toBeDisabled();
    }
  });

  test('BF16 saved on a 12 GB card says what it needs and keeps Start off', async ({ page }) => {
    await openApp(page, {
      ...kandinskyMid,
      installed: [QUICK, 'kandinsky_imagesr_2_bf16'],
      settings: { ...kandinskyMid.settings, selected_model_id: 'kandinsky_imagesr_2_bf16' },
    });
    await panel(page);
    await expect(page.locator('.inline-warning')).toHaveText(
      'Kandinsky ImageSR 2.0 BF16 needs 16 GB of GPU memory. This GPU has 12 GB.',
    );
    await expect(page.getByRole('button', { name: 'Upscale', exact: true })).toBeDisabled();
    for (const stop of ['Faithful', 'Balanced', 'Creative'] as const) {
      await expect(creativityStop(page, stop)).toBeDisabled();
    }
    await expect(activeCreativity(page)).toHaveText('Balanced');
  });

  test('a video and an engine without the feature have no rows', async ({ page }) => {
    await openApp(page, { ...video, features: kandinsky.features, devices: 'cuda' });
    await showPane(page, 'enhance');
    let library = await openLibrary(page);
    await expect(library.getByText('Generative · Labs')).toHaveCount(0);
    await page.keyboard.press('Escape');
    await page.reload();
    await openApp(page, upscale);
    await panel(page);
    library = await openLibrary(page);
    await expect(library.getByText('Generative · Labs')).toHaveCount(0);
    await expect(library.getByRole('button', { name: /^Kandinsky/ })).toHaveCount(0);
  });
});
