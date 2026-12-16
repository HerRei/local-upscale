import { expect, test, type Page } from '@playwright/test';
import { openApp, openUpscalerLibrary, showPane } from './app';
import { hostCalls, progressDownload } from './fake-host';
import { ready, upscale } from './fixtures';

const fix = (page: Page, name: string) =>
  page
    .getByRole('group', { name: /^(Clean up|Detail & look|Clean up & detail)$/ })
    .getByRole('checkbox', { name, exact: true });
const rows = (page: Page) => page.getByRole('list', { name: 'Stages' }).getByRole('listitem');

async function openPlanSheet(page: Page): Promise<void> {
  const trigger = page.locator('.foot-plan');
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click();
  }
  await expect(page.getByRole('group', { name: 'Advanced settings' })).toBeVisible();
}

async function closePlanSheet(page: Page): Promise<void> {
  const trigger = page.locator('.foot-plan');
  if ((await trigger.getAttribute('aria-expanded')) === 'true') {
    await page.keyboard.press('Escape');
    await expect(page.getByRole('group', { name: 'Advanced settings' })).toHaveCount(0);
  }
}

async function savedFixes(page: Page): Promise<string[]> {
  const call = (await hostCalls(page, 'save_settings')).at(-1);
  const settings = (call?.args as { settings: { fix_stages: { fix: string }[] } }).settings;
  return settings.fix_stages.map((stage) => stage.fix);
}

test.describe('plan card', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('combobox', { name: 'Content' }).selectOption('photo');
  });

  test('the plan starts with the upscaler alone', async ({ page }) => {
    for (const name of ['Noise', 'JPEG artifacts', 'Blur'])
      await expect(fix(page, name)).not.toBeChecked();
    await openPlanSheet(page);
    await expect(page.getByRole('group', { name: 'Advanced settings' })).toBeVisible();
    await expect(rows(page)).toHaveCount(1);
    await expect(rows(page).first()).toContainText('LocalSR Photo S');
  });

  test('fix rows add and remove a fix stage before the upscaler', async ({ page }) => {
    await fix(page, 'Noise').click();
    await expect(fix(page, 'Noise')).toBeChecked();
    await openPlanSheet(page);
    await expect(rows(page)).toHaveCount(2);
    await expect(rows(page).last()).toContainText('LocalSR Photo S');
    expect(await savedFixes(page)).toEqual(['noise']);

    await closePlanSheet(page);
    await fix(page, 'Noise').click();
    await expect(fix(page, 'Noise')).not.toBeChecked();
    await openPlanSheet(page);
    await expect(rows(page)).toHaveCount(1);
    expect(await savedFixes(page)).toEqual([]);
  });

  test('fixes keep the default order and can be moved earlier or later', async ({ page }) => {
    // Pick them out of order; the plan still runs noise before blur.
    await fix(page, 'Blur').click();
    await fix(page, 'Noise').click();
    await openPlanSheet(page);
    await expect(rows(page)).toHaveCount(3);
    expect(await savedFixes(page)).toEqual(['noise', 'blur']);
    await expect(page.getByRole('button', { name: 'Move the noise fix earlier' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Move the blur fix later' })).toHaveCount(0);

    await page.getByRole('button', { name: 'Move the noise fix later' }).click();
    expect(await savedFixes(page)).toEqual(['blur', 'noise']);
    await expect(page.getByRole('button', { name: 'Move the noise fix later' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Move the blur fix earlier' })).toHaveCount(0);

    // A moved order stays when another fix is added at its own place.
    await closePlanSheet(page);
    await fix(page, 'JPEG artifacts').click();
    await openPlanSheet(page);
    expect(await savedFixes(page)).toEqual(['jpeg', 'blur', 'noise']);
    await page.getByRole('button', { name: 'Move the noise fix earlier' }).click();
    expect(await savedFixes(page)).toEqual(['jpeg', 'noise', 'blur']);
  });

  test('each model row keeps its name, Change… and arrows on one line', async ({ page }) => {
    for (const name of ['Noise', 'JPEG artifacts', 'Blur']) await fix(page, name).click();
    await openPlanSheet(page);
    await expect(rows(page)).toHaveCount(4);
    const row = rows(page).nth(1);
    const centre = async (selector: string) => {
      const box = (await row.locator(selector).first().boundingBox())!;
      return box.y + box.height / 2;
    };
    const line = await centre('.stage');
    for (const part of ['.name', '.plan-end'])
      expect(Math.abs((await centre(part)) - line)).toBeLessThan(4);
    for (const label of ['Move the noise fix earlier', 'Move the noise fix later']) {
      const arrow = (await page.getByRole('button', { name: label }).boundingBox())!;
      expect(arrow.width).toBeGreaterThanOrEqual(24);
      expect(arrow.height).toBeGreaterThanOrEqual(24);
    }
    // The blur fix's warning stays within two lines under its name.
    const blurRow = rows(page).nth(2);
    const notes = (await blurRow.locator('.plan-note').boundingBox())!;
    expect(notes.height).toBeLessThanOrEqual(2 * 18);
    await expect(blurRow.getByRole('button', { name: /^Change/ })).toHaveCount(0);
    const cut = await rows(page)
      .locator('.name')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    // The note spans the name column to the right edge.
    const name = (await blurRow.locator('.name').boundingBox())!;
    const rowBox = (await blurRow.boundingBox())!;
    expect(Math.abs(notes.x - name.x)).toBeLessThan(1);
    expect(notes.x + notes.width).toBeGreaterThan(rowBox.x + rowBox.width - 4);
  });

  test('Faces is not offered', async ({ page }) => {
    await expect(fix(page, 'Faces')).toHaveCount(0);
  });

  test('the upscaler row opens its list, and All models… opens the library and closes again', async ({
    page,
  }) => {
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });
    await expect(library).toBeVisible();
    await expect(library.getByRole('region', { name: 'Models' })).toBeVisible();
    await page.getByRole('button', { name: 'Close model library' }).click();
    await expect(library).toHaveCount(0);
  });

  test('a fix popover opens the model library from its foot', async ({ page }) => {
    await fix(page, 'JPEG artifacts').click();
    const value = fix(page, 'JPEG artifacts').locator('../..').locator('.fix-value');
    if ((await value.getAttribute('aria-expanded')) !== 'true') await value.click();
    await page
      .getByRole('button', { name: /^(All \d+ models|Open in (?:the )?library)…$/ })
      .click();
    await expect(page.getByRole('dialog', { name: 'Model library' })).toBeVisible();
  });

  test('Fix popover supports keyboard dismissal and one open surface', async ({ page }) => {
    await fix(page, 'Noise').check();
    await fix(page, 'Blur').check();
    const noise = fix(page, 'Noise').locator('../..').locator('.fix-value');
    const blur = fix(page, 'Blur').locator('../..').locator('.fix-value');
    await noise.focus();
    await page.keyboard.press('Enter');
    const options = page.getByRole('group', { name: 'Noise options' });
    await expect(options).toBeVisible();
    await expect(options).toContainText('Model');
    const menu = options.getByRole('menu', { name: 'Model for Noise' });
    await expect(menu).toBeVisible();
    await expect(menu.locator('[role="menuitemradio"][tabindex="0"]')).toBeFocused();
    await expect(
      options.getByRole('button', { name: /^(All \d+ models|Open in (?:the )?library)…$/ }),
    ).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(options).toHaveCount(0);
    await expect(noise).toBeFocused();
    await noise.click();
    await expect(options).toBeVisible();
    await page.keyboard.press('Escape');
    await blur.focus();
    await expect(blur).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(options).toHaveCount(0);
    await expect(page.getByRole('group', { name: 'Blur options' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('group', { name: 'Blur options' })).toHaveCount(0);
    await fix(page, 'Colour').check();
    await fix(page, 'Colour').locator('../..').locator('.fix-value').click();
    await expect(
      page.getByRole('group', { name: 'Colour options' }).getByRole('button', { name: /Change/ }),
    ).toHaveCount(0);
  });

  test('Try others… opens the library for trial runs', async ({ page }) => {
    await openPlanSheet(page);
    await page.getByRole('button', { name: /^Try others on this photo/ }).click();
    await expect(page.getByRole('dialog', { name: 'Model library' })).toBeVisible();
  });
});

test('Try others… waits for a ready worker', async ({ page }) => {
  await openApp(page, upscale);
  await showPane(page, 'enhance');
  await openPlanSheet(page);
  await expect(page.getByRole('button', { name: /^Try others on this photo/ })).toBeDisabled();
});

test('Plan sheet Stages show no percentage or Waiting while a model downloads', async ({
  page,
}) => {
  await openApp(page, { ...ready, installed: [] });
  await showPane(page, 'enhance');
  await page.getByRole('combobox', { name: 'Content' }).selectOption('photo');
  await fix(page, 'Noise').check();
  await page.getByRole('button', { name: /^Download .*, then upscale$/ }).click();
  await progressDownload(page, 'localsr_quick_x4_v1', 42);
  await openPlanSheet(page);
  const stages = page.getByRole('list', { name: 'Stages' });
  await expect(stages).toContainText('LocalSR Photo S');
  await expect(stages).toContainText('RealPLKSR Denoise');
  await expect(stages).not.toContainText(/%|Waiting/);
});

test('Plan sheet uses the shared ModelPicker and blocks stand-ins by pointer and keyboard', async ({
  page,
}) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  const note = page.getByRole('button', { name: 'Not now' });
  if (await note.isVisible()) await note.click();
  await page.getByRole('combobox', { name: 'Content' }).selectOption('illustration');
  await openPlanSheet(page);

  const sheet = page.getByRole('group', { name: 'Advanced settings' });
  await expect(sheet.locator('#advanced-upscale-model')).toHaveCount(0);
  const trigger = sheet.getByRole('button', { name: /^Upscale model/ });
  await trigger.click();

  const pop = page.getByRole('group', { name: 'Upscale model options' });
  await expect(pop).toBeVisible();
  await expect(pop.getByRole('button', { name: /^All \d+ models…$/ })).toBeVisible();

  const menu = pop.getByRole('menu', { name: 'Upscale model' });
  const standIn = menu.getByRole('menuitemradio', { name: /LocalSR Illustration M · soon/ });
  await expect(standIn).toBeVisible();
  await expect(standIn).toBeDisabled();

  const savesBefore = (await hostCalls(page, 'save_settings')).length;
  await standIn.click({ force: true });
  await expect(standIn).toHaveAttribute('aria-checked', 'false');

  const enabled = menu.locator('[role="menuitemradio"]:not(:disabled)');
  await enabled.first().focus();
  await page.keyboard.press('End');
  await expect(standIn).not.toBeFocused();
  await page.keyboard.press('ArrowDown');
  await expect(standIn).not.toBeFocused();
  expect((await hostCalls(page, 'save_settings')).length).toBe(savesBefore);

  // Escape closes the nested picker before the sheet.
  await page.keyboard.press('Escape');
  await expect(pop).toHaveCount(0);
  await expect(sheet).toBeVisible();
});

test('two photos, one at 4× with Noise of its own: both plans, one total', async ({ page }) => {
  await openApp(page, {
    ...ready,
    photos: 2,
    installed: ['localsr_quick_x4_v1'],
    settings: {
      ...ready.settings,
      task: 'upscale',
      quality: 'quick',
      output_scale: 2,
      fixes: [],
      fix_stages: [],
      selected_model_id: 'localsr_quick_x4_v1',
    },
  });
  await showPane(page, 'enhance');
  await page.getByRole('combobox', { name: 'Content' }).selectOption('photo');

  // Switch photo 2 to its own settings: 4× with Noise (whose model is not installed).
  await showPane(page, 'media');
  await page.getByRole('button', { name: /^Alpine lake 2\.jpg/ }).click();
  await showPane(page, 'enhance');
  const scope = page.getByRole('radiogroup', { name: 'Applies to' });
  await scope.getByRole('radio', { name: 'This photo' }).click();
  await page.getByRole('radio', { name: '4×' }).click();
  await fix(page, 'Noise').check();

  // Photo 2's plan line shows Noise -> Upscale 4×.
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /Noise.*Upscale 4×/);
  // Start all carries the download total for the queue (Noise model) and notes 1 of 2 own settings.
  const allBtn = page.locator('.status-actions button.primary.start');
  await expect(allBtn).toContainText(/^Download .*, then upscale all 2$/);
  const totalWithPhoto2Open = (await allBtn.textContent())?.trim() ?? '';
  await expect(allBtn).toHaveAttribute('title', /1 of 2 have their own settings\./);

  // Switch back to photo 1 (uses shared 2×, no Noise): its plan line is Upscale 2×,
  // while Start all keeps the exact same queue download total, and photo 2's row title carries its plan line.
  await showPane(page, 'media');
  const row2 = page.locator('.media-row').nth(1);
  await expect(row2).toHaveAttribute('title', /Noise.*Upscale 4×/);
  await page.getByRole('button', { name: /^Alpine lake 1\.jpg/ }).click();
  await showPane(page, 'enhance');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Upscale 2×$/);
  await expect(allBtn).toHaveText(totalWithPhoto2Open);
});
