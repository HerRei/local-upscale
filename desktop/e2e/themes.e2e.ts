import { expect, test } from '@playwright/test';
import { contrastOnPage, openApp, openUpscalerLibrary, showPane } from './app';
import { emit } from './fake-host';
import { dusty, ready, withOutputs } from './fixtures';

for (const [name, appearance, colourBlind, contrast, allShots] of [
  ['light', 'light', false, undefined, true],
  ['dark-colour-blind', 'dark', true, undefined, true],
  ['light-colour-blind', 'light', true, undefined, true],
  ['high-contrast-dark', 'dark', false, 'high', true],
  ['high-contrast-light', 'light', false, 'high', true],
  ['high-contrast-dark-colour-blind', 'dark', true, 'high', false],
  ['high-contrast-light-colour-blind', 'light', true, 'high', false],
] as const) {
  test(`appearance ${name} @visual`, async ({ page }) => {
    await openApp(page, {
      ...withOutputs,
      settings: {
        ...withOutputs.settings,
        appearance,
        colour_blind_palette: colourBlind,
        ...(contrast ? { contrast } : {}),
      },
    });
    await expect(page.locator('html')).toHaveAttribute('data-theme', appearance);
    if (contrast) await expect(page.locator('html')).toHaveAttribute('data-contrast', contrast);
    await page.evaluate(() => document.fonts.ready);
    if (allShots) {
      await expect(page).toHaveScreenshot(`theme-${name}-main.png`);
      await showPane(page, 'enhance');
      await expect(page).toHaveScreenshot(`theme-${name}-enhance.png`);
      await showPane(page, 'media');
      await page.getByRole('button', { name: 'Clear', exact: true }).click();
      await expect(page.getByRole('dialog')).toBeVisible();
      await expect(page).toHaveScreenshot(`theme-${name}-dialog.png`);
    } else {
      await showPane(page, 'enhance');
      await expect(page).toHaveScreenshot(`theme-${name}-enhance.png`);
    }
  });
}

for (const [name, appearance, colourBlind, contrast] of [
  ['light', 'light', false, undefined],
  ['dark', 'dark', false, undefined],
  ['dark-colour-blind', 'dark', true, undefined],
  ['light-colour-blind', 'light', true, undefined],
  ['high-contrast-dark', 'dark', false, 'high'],
  ['high-contrast-light', 'light', false, 'high'],
] as const) {
  test(`the changed line and the mark have a contrast of at least 4.5 in ${name}`, async ({
    page,
  }) => {
    await openApp(page, {
      ...ready,
      settings: {
        ...ready.settings,
        appearance,
        colour_blind_palette: colourBlind,
        ...(contrast ? { contrast } : {}),
      },
    });
    await showPane(page, 'enhance');
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library
      .getByRole('button', { name: /^HAT-L/ })
      .first()
      .click();
    await library.getByRole('button', { name: 'Use for this job' }).click();
    const line = page.locator('.changed-line');
    await expect(line).toContainText('1 changed by you');
    expect(await contrastOnPage(line.locator('span'))).toBeGreaterThanOrEqual(4.5);
    expect(
      await contrastOnPage(line.getByRole('button', { name: 'Reset the models you changed' })),
    ).toBeGreaterThanOrEqual(4.5);
    expect(await contrastOnPage(page.locator('.result-model-name'))).toBeGreaterThanOrEqual(4.5);
    // The dot is drawn in the text colour on the row's own background.
    const dot = await page.locator('.result-model .pick-mark').evaluate((element) => {
      const rgb = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number).slice(0, 3);
      let back = [0, 0, 0];
      for (let node = element.parentElement; node; node = node.parentElement) {
        const parts = (getComputedStyle(node).backgroundColor.match(/[\d.]+/g) ?? []).map(Number);
        if ((parts[3] ?? 1) >= 1 && parts.length >= 3) {
          back = parts.slice(0, 3);
          break;
        }
      }
      const lum = (c: number[]) =>
        c
          .map((v) => v / 255)
          .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
          .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
      const [hi, lo] = [lum(rgb(getComputedStyle(element).backgroundColor)), lum(back)].sort(
        (x, y) => y - x,
      );
      return (hi + 0.05) / (lo + 0.05);
    });
    expect(dot).toBeGreaterThanOrEqual(4.5);
  });
}

test('system contrast follows prefers-contrast without a reload when contrast is omitted', async ({
  page,
}) => {
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, contrast: undefined },
  });
  await expect(page.locator('html')).toHaveAttribute('data-contrast', 'standard');
  await page.emulateMedia({ contrast: 'more' });
  await expect(page.locator('html')).toHaveAttribute('data-contrast', 'high');
  await page.emulateMedia({ contrast: 'no-preference' });
  await expect(page.locator('html')).toHaveAttribute('data-contrast', 'standard');
});

test('stored standard ignores system prefers-contrast', async ({ page }) => {
  await page.emulateMedia({ contrast: 'more' });
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, contrast: 'standard' },
  });
  await expect(page.locator('html')).toHaveAttribute('data-contrast', 'standard');
});

test('explicit high contrast stays high with nothing emulated', async ({ page }) => {
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, contrast: 'high' },
  });
  await expect(page.locator('html')).toHaveAttribute('data-contrast', 'high');
});

test('forced-colors activates high contrast and keeps switches and canvas readable @visual', async ({
  page,
}, testInfo) => {
  test.skip(!testInfo.project.name.startsWith('chromium'), 'forced-colors is Chromium-only');
  await page.emulateMedia({ forcedColors: 'active' });
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, contrast: undefined },
  });
  await expect(page.locator('html')).toHaveAttribute('data-contrast', 'high');
  expect(
    await page.locator('.canvas-well').evaluate((el) => getComputedStyle(el).forcedColorAdjust),
  ).toBe('none');

  await emit(page, 'native-menu-action', 'app.settings');
  const settingsDialog = page.getByRole('dialog', { name: 'Settings' });
  await expect(settingsDialog).toBeVisible();
  const checkedBg = await settingsDialog
    .locator('input.switch:checked')
    .first()
    .evaluate((el) => getComputedStyle(el).backgroundColor);
  const uncheckedBg = await settingsDialog
    .locator('input.switch:not(:checked)')
    .first()
    .evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(checkedBg).not.toBe(uncheckedBg);
  await page.keyboard.press('Escape');
  await expect(settingsDialog).toHaveCount(0);

  await showPane(page, 'enhance');
  await page.evaluate(() => document.fonts.ready);
  await expect(page).toHaveScreenshot('forced-colors-enhance.png');
});

for (const appearance of ['dark', 'light'] as const) {
  test(`high contrast ${appearance} keeps measured contrast >= 7`, async ({ page }) => {
    await openApp(page, {
      ...ready,
      settings: { ...ready.settings, appearance, contrast: 'high' },
    });

    await showPane(page, 'media');
    expect(
      await contrastOnPage(page.locator('.media-row.selected .media-copy > span')),
    ).toBeGreaterThanOrEqual(7);

    await showPane(page, 'preview');
    await page.locator('.preview-pane .canvas-well').hover();
    await expect(page.locator('.preview-pane .zoom-hud')).toHaveCSS('opacity', '1');
    expect(
      await contrastOnPage(page.locator('.preview-pane .zoom-hud span')),
    ).toBeGreaterThanOrEqual(7);

    await showPane(page, 'enhance');
    expect(await contrastOnPage(page.locator('.fix-row .fix-name').first())).toBeGreaterThanOrEqual(
      7,
    );
    expect(
      await contrastOnPage(page.getByRole('button', { name: 'Upscale selected' })),
    ).toBeGreaterThanOrEqual(7);

    await page.locator('.foot-plan').click();
    expect(await contrastOnPage(page.locator('.plan-row .stage').first())).toBeGreaterThanOrEqual(
      7,
    );
    await page.keyboard.press('Escape');
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });
    await expect(library).toBeVisible();
    expect(await contrastOnPage(library.locator('.pill.quick').first())).toBeGreaterThanOrEqual(7);
    await page.keyboard.press('Escape');

    // Measure .plan-row .state using a custom model slot that needs a file.
    await openApp(page, {
      ...ready,
      settings: {
        ...ready.settings,
        appearance,
        contrast: 'high',
        selected_model_id: '__custom__',
        custom_model_path: '',
      },
    });
    await showPane(page, 'enhance');
    await page.locator('.foot-plan').click();
    const state = page.locator('.plan-row .state').first();
    await expect(state).toContainText('Needs your file');
    expect(await contrastOnPage(state)).toBeGreaterThanOrEqual(7);
  });
}

test('settings appearance @visual', async ({ page }) => {
  await openApp(page, withOutputs);
  await emit(page, 'native-menu-action', 'app.settings');
  const dialog = page.getByRole('dialog', { name: 'Settings' });
  await dialog.getByRole('tab', { name: 'Appearance' }).click();
  await page.evaluate(() => document.fonts.ready);
  await expect(page).toHaveScreenshot('settings-appearance.png');
});

test('settings appearance high contrast light @visual', async ({ page }) => {
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, appearance: 'light', contrast: 'high' },
  });
  await emit(page, 'native-menu-action', 'app.settings');
  const dialog = page.getByRole('dialog', { name: 'Settings' });
  await dialog.getByRole('tab', { name: 'Appearance' }).click();
  await page.evaluate(() => document.fonts.ready);
  await expect(page).toHaveScreenshot('settings-appearance-high-contrast-light.png');
});

// The found marks (amber) and the paint (magenta) over the same sky, in every theme: three
// sampled pixels, the photo, the paint and the found layer, must each differ clearly in colour.
for (const [name, appearance, colourBlind, contrast] of [
  ['light', 'light', false, undefined],
  ['dark', 'dark', false, undefined],
  ['dark-colour-blind', 'dark', true, undefined],
  ['light-colour-blind', 'light', true, undefined],
  ['high-contrast-dark', 'dark', false, 'high'],
  ['high-contrast-light', 'light', false, 'high'],
] as const) {
  test(`found marks and paint differ from each other and from the photo in ${name}`, async ({
    page,
  }) => {
    await openApp(page, {
      ...dusty,
      marks: { 1: [{ mode: 'paint', size: 60, points: [250, 160] }] },
      settings: {
        ...dusty.settings,
        appearance,
        colour_blind_palette: colourBlind,
        ...(contrast ? { contrast } : {}),
      },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Dust & scratches', exact: true }).check();
    await page.locator('.fix-value[data-paints="repair"]').click();
    await page.getByRole('button', { name: /^Find…/ }).click();
    await page.getByRole('button', { name: 'Find marks', exact: true }).click();
    await expect(page.locator('.found-tint')).toHaveCount(1);
    await page.keyboard.press('Escape');
    await page.mouse.move(0, 0, { steps: 4 });
    const box = (await page.locator('.image-stage').boundingBox())!;
    const pixel = async (fx: number, fy: number) => {
      const shot = await page.screenshot({
        clip: {
          x: Math.round(box.x + fx * box.width),
          y: Math.round(box.y + fy * box.height),
          width: 1,
          height: 1,
        },
      });
      return page.evaluate(async (base64) => {
        const image = new Image();
        image.src = `data:image/png;base64,${base64}`;
        await image.decode();
        const canvas = document.createElement('canvas');
        canvas.width = 1;
        canvas.height = 1;
        const context = canvas.getContext('2d')!;
        context.drawImage(image, 0, 0);
        return Array.from(context.getImageData(0, 0, 1, 1).data).slice(0, 3);
      }, shot.toString('base64'));
    };
    const photo = await pixel(0.9, 0.05);
    const paint = await pixel(250 / 1600, 160 / 1067);
    const found = await pixel(0.62, 0.1);
    const distance = (a: number[], b: number[]) =>
      Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
    expect(distance(paint, photo)).toBeGreaterThan(60);
    expect(distance(found, photo)).toBeGreaterThan(60);
    expect(distance(found, paint)).toBeGreaterThan(60);
  });
}
