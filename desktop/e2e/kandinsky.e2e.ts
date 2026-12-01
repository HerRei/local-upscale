import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls } from './fake-host';
import { kandinsky, kandinskyMid, kandinskySmall, ready, upscale, video } from './fixtures';

// Kandinsky ImageSR 2.0 (Labs) in the Enhance panel and the Model library, against the fake
// host (docs/design/kandinsky-imagesr.md). The preview patch, the download and the recipes of
// the model are in preview-patch.e2e.ts, downloads.e2e.ts and recipes.e2e.ts.

const Q8 = 'kandinsky_imagesr_2_q8';
const QUICK = 'localsr_quick_x4_v1';

/** Q8 downloaded and chosen. */
const installed = { ...kandinsky, installed: [QUICK, Q8] };
/** Quick chosen and a card that can hold the model: the start of the choosing test. */
const quick = {
  ...kandinsky,
  settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
  concurrentDownloads: true,
};

async function panel(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  const later = page.getByRole('button', { name: 'Not now' });
  if (await later.isVisible()) await later.click();
}

const creativity = (page: Page) => page.getByRole('button', { name: /^Creativity options, / });
const plan = (page: Page) => page.locator('.foot-plan');
const size = (page: Page, name: string) =>
  page.getByRole('radiogroup', { name: 'Size' }).getByRole('radio', { name });

async function openLibrary(page: Page) {
  await page.getByRole('button', { name: 'Change the upscaler' }).click();
  return page.getByRole('dialog', { name: 'Model library' });
}

test.describe('Kandinsky ImageSR', () => {
  test('choosing it in the library', async ({ page }) => {
    await openApp(page, quick);
    await panel(page);
    const library = await openLibrary(page);
    await expect(library.getByText('Generative · Labs')).toBeVisible();
    await library.getByRole('button', { name: /^Kandinsky ImageSR 2\.0 Q8/ }).click();
    await library.getByRole('button', { name: 'Use for this job' }).click();
    await expect(library).toHaveCount(0);
    await expect(page.getByText('Kandinsky ImageSR 2.0 Q8 · Labs')).toBeVisible();
    await expect(creativity(page)).toHaveText('Balanced');
    await expect(page.locator('.foot-cost')).toContainText('4.4 GB to download');
    await page.getByRole('button', { name: 'Download 4.4 GB, then upscale' }).click();
    await expect(page.locator('.status-copy strong')).toContainText('Downloading Kandinsky');
    expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);
  });

  test('the arrow keys change the creativity and the plan line follows', async ({ page }) => {
    await openApp(page, installed);
    await panel(page);
    await expect(plan(page)).toHaveText('Upscale 4×');
    await creativity(page).focus();
    await page.keyboard.press('Enter');
    const stops = page.getByRole('radiogroup', { name: 'Creativity' });
    await expect(stops).toBeVisible();
    await expect(stops.locator(':focus')).toHaveCount(1);
    await page.keyboard.press('End');
    await expect(creativity(page)).toHaveText('Creative');
    await expect(plan(page)).toHaveText('Upscale 4× (Creative)');
    await page.keyboard.press('Home');
    await expect(creativity(page)).toHaveText('Faithful');
    await expect(plan(page)).toHaveText('Upscale 4× (Faithful)');
    await page.keyboard.press('ArrowRight');
    await expect(creativity(page)).toHaveText('Balanced');
    await expect(plan(page)).toHaveText('Upscale 4×');
    await page.keyboard.press('Escape');
    await expect(stops).toHaveCount(0);
    await expect(creativity(page)).toBeFocused();
    expect(
      (await hostCalls(page, 'save_settings')).some(
        (call) =>
          (call.args as { settings: { primary_params?: { creativity: number } } }).settings
            .primary_params?.creativity === 0,
      ),
    ).toBe(true);
  });

  test('a click outside keeps the saved stop and closes the popover', async ({ page }) => {
    await openApp(page, installed);
    await panel(page);
    await creativity(page).click();
    await page.getByRole('radio', { name: 'Creative' }).click();
    await expect(plan(page)).toHaveText('Upscale 4× (Creative)');
    // The popover stays open after a stop is taken.
    await expect(page.getByRole('radiogroup', { name: 'Creativity' })).toBeVisible();
    await page.getByRole('heading', { name: 'Enhance' }).click();
    await expect(page.getByRole('radiogroup', { name: 'Creativity' })).toHaveCount(0);
    await expect(creativity(page)).toHaveText('Creative');
  });

  test('Same size runs the model', async ({ page }) => {
    await openApp(page, installed);
    await panel(page);
    await size(page, 'Same size').click();
    await expect(plan(page)).toHaveText('Enhance');
    await expect(page.getByRole('button', { name: 'Restore selected' })).toBeEnabled();
    await expect(creativity(page)).toBeVisible();
    await page.getByRole('button', { name: 'Restore selected' }).click();
    await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
    const input = (
      (await hostCalls(page, 'start_jobs'))[0].args as {
        input: { task: string; output_scale: number; model_id: string };
      }
    ).input;
    expect(input).toMatchObject({ task: 'upscale', output_scale: 1, model_id: Q8 });
  });

  test('the Creativity line and the Chosen by you line add their rows and move nothing above them', async ({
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
      size: await top(page.locator('#size-label')),
      quality: await top(page.getByRole('group', { name: 'Quality' })),
      background: await top(page.getByRole('radiogroup', { name: 'Background' })),
    });
    const before = await tops();
    const library = await openLibrary(page);
    await library.getByRole('button', { name: /^Kandinsky ImageSR 2\.0 Q8/ }).click();
    await library.getByRole('button', { name: 'Use for this job' }).click();
    await expect(creativity(page)).toBeVisible();
    const after = await tops();
    // Neither segment is pressed now: the line under Quality says `Chosen by you` and adds
    // its row; nothing above that row moves.
    const chosen = (await page.locator('.changed-line').locator('..').boundingBox())!;
    expect(chosen.height).toBeGreaterThan(20);
    expect(Math.abs(after.quality - before.quality)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(after.size - before.size - chosen.height)).toBeLessThanOrEqual(0.5);
    const row = (await page.locator('.creativity-row').boundingBox())!;
    expect(
      Math.abs(after.background - before.background - chosen.height - row.height),
    ).toBeLessThanOrEqual(0.5);
    expect(row.height).toBeGreaterThan(20);
    expect(row.height).toBeLessThan(40);
  });

  for (const scale of [100, 125]) {
    test(`nothing is cut at interface_scale ${scale} and the popover is inside the window`, async ({
      page,
    }) => {
      await openApp(page, {
        ...installed,
        settings: { ...installed.settings, interface_scale: scale },
      });
      await panel(page);
      const line = page.locator('.creativity-row');
      const cut = await line
        .locator('.creativity-name, .fix-value-text')
        .evaluateAll((els) =>
          els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
        );
      expect(cut).toEqual([]);
      // The model name may end in an ellipsis; its title holds the name.
      await expect(page.locator('.result-model button')).toHaveAttribute(
        'title',
        'Chosen by you. Pick Quick or Best to go back.',
      );
      await creativity(page).click();
      const pop = (await page.locator('.pop').boundingBox())!;
      const view = page.viewportSize()!;
      expect(pop.x).toBeGreaterThanOrEqual(0);
      expect(pop.y).toBeGreaterThanOrEqual(0);
      expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
      expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
      const group = (await page.getByRole('radiogroup', { name: 'Creativity' }).boundingBox())!;
      expect(group.x + group.width).toBeLessThanOrEqual(pop.x + pop.width);
      const inner = await page
        .locator('.pop .fix-pop-head, .pop .fix-pop-note, .pop [role="radio"]')
        .evaluateAll((els) =>
          els
            .filter((el) => el.scrollWidth > el.clientWidth)
            .map(
              (el) => `${el.textContent?.trim().slice(0, 20)} ${el.scrollWidth}/${el.clientWidth}`,
            ),
        );
      expect(inner).toEqual([]);
    });
  }

  test('a card with too little memory tags both rows and cannot take either', async ({ page }) => {
    await openApp(page, { ...kandinskySmall, settings: { ...ready.settings } });
    await panel(page);
    const library = await openLibrary(page);
    const rows = library.getByRole('button', { name: /^Kandinsky ImageSR 2\.0/ });
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText('Needs 10 GB');
    await expect(rows.nth(1)).toContainText('Needs 16 GB');
    for (const index of [0, 1]) {
      await rows.nth(index).click();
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
    await expect(page.getByRole('button', { name: 'Upscale selected' })).toBeDisabled();
    await expect(creativity(page)).toBeDisabled();
    await expect(creativity(page)).toHaveText('Balanced');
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
