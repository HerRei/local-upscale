import { expect, test } from '@playwright/test';
import { contrastOnPage, openApp, openUpscalerLibrary, showPane } from './app';
import { emit } from './fake-host';
import { dusty, lettered, ready, withOutputs } from './fixtures';

for (const [name, appearance, colourBlind, contrast, allShots] of [
  ['light', 'light', false, undefined, true],
  ['black', 'black', false, undefined, true],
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
      await page.getByRole('button', { name: 'More media actions' }).click();
      await page.getByRole('menuitem', { name: 'Clear', exact: true }).click();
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
  ['black', 'black', false, undefined],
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
    const line = page.locator('.preset-meta-copy');
    await expect(line).toContainText('1 custom');
    expect(await contrastOnPage(line.locator('span'))).toBeGreaterThanOrEqual(4.5);
    expect(
      await contrastOnPage(line.getByRole('button', { name: 'Reset custom models to preset' })),
    ).toBeGreaterThanOrEqual(4.5);
    expect(await contrastOnPage(page.locator('.upscale-model-name-text'))).toBeGreaterThanOrEqual(
      4.5,
    );
    // The dot is drawn in the text colour on the row's own background.
    const dot = await page.locator('.upscale-model-row .pick-mark').evaluate((element) => {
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
      settings: { ...ready.settings, appearance, contrast: 'high', auto_detect_content: false },
    });

    await showPane(page, 'media');
    expect(
      await contrastOnPage(page.locator('.media-row.selected .media-copy > span')),
    ).toBeGreaterThanOrEqual(7);

    await showPane(page, 'preview');
    await page.locator('.preview-pane .canvas-well').hover();
    await expect(page.locator('.preview-pane .zoom-hud')).toHaveCSS('opacity', '1');
    expect(
      await contrastOnPage(page.locator('.preview-pane .zoom-readout').first()),
    ).toBeGreaterThanOrEqual(7);

    await showPane(page, 'enhance');
    expect(await contrastOnPage(page.locator('.fix-row .fix-name').first())).toBeGreaterThanOrEqual(
      7,
    );
    expect(
      await contrastOnPage(page.getByRole('button', { name: 'Upscale', exact: true })),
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
        auto_detect_content: false,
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

// The found marks carry a two-tone halo and the paint is a flat fill: in every theme one of the
// two halo lines reads against the photo beside it, over white and black as well, and the paint
// never carries a halo.
const luminance = ([r, g, b]: number[]): number => {
  const [lr, lg, lb] = [r, g, b]
    .map((value) => value / 255)
    .map((value) => (value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4));
  return 0.2126 * lr + 0.7152 * lg + 0.0722 * lb;
};
const contrastOf = (a: number[], b: number[]): number => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

for (const [name, appearance, colourBlind, contrast] of [
  ['light', 'light', false, undefined],
  ['dark', 'dark', false, undefined],
  ['black', 'black', false, undefined],
  ['dark-colour-blind', 'dark', true, undefined],
  ['light-colour-blind', 'light', true, undefined],
  ['high-contrast-dark', 'dark', false, 'high'],
  ['high-contrast-light', 'light', false, 'high'],
] as const) {
  test(`found marks have a halo that reads on any picture, and paint has none, in ${name}`, async ({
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
    await page
      .getByRole('toolbar', { name: 'Dust & scratches' })
      .getByRole('button', { name: '1 mark', exact: true })
      .click();
    await page.getByRole('button', { name: 'Find marks', exact: true }).click();
    await expect(page.locator('.found-halo-dark')).toHaveCount(1);
    await page.keyboard.press('Escape');
    await page.mouse.move(0, 0, { steps: 4 });
    const box = (await page.locator('.image-stage').boundingBox())!;
    /** The pixels of one row, from `from` screen pixels left of x to `to` right of it. */
    const strip = async (x: number, y: number, from: number, to: number) => {
      const shot = await page.screenshot({
        clip: { x: Math.round(x) + from, y: Math.round(y), width: to - from, height: 1 },
      });
      return page.evaluate(
        async ([base64, count]) => {
          const image = new Image();
          image.src = `data:image/png;base64,${base64}`;
          await image.decode();
          const canvas = document.createElement('canvas');
          canvas.width = Number(count);
          canvas.height = 1;
          const context = canvas.getContext('2d')!;
          context.drawImage(image, 0, 0);
          const data = context.getImageData(0, 0, Number(count), 1).data;
          return Array.from({ length: Number(count) }, (_, i) => [...data.slice(i * 4, i * 4 + 3)]);
        },
        [shot.toString('base64'), String(to - from)] as const,
      );
    };
    // The left edge of the found block, over the sky: the halo lines are the pixels beside it.
    const edge = box.x + 0.5 * box.width;
    const row = await strip(edge, box.y + 0.1 * box.height, -10, 2);
    const photo = row[0];
    const halo = row.slice(6, 10);
    expect(Math.max(...halo.map((pixel) => contrastOf(pixel, photo)))).toBeGreaterThanOrEqual(3);
    // The paint is a flat fill: just outside its edge the sky goes on unchanged.
    const radius = (30 * box.width) / 1600;
    const centre = box.x + (250 / 1600) * box.width;
    const outside = await strip(centre + radius, box.y + (160 / 1067) * box.height, 3, 12);
    const far = outside.at(-1)!;
    for (const pixel of outside) expect(contrastOf(pixel, far)).toBeLessThan(1.3);
    // And the halo's two colours read against white and against black, by their tokens.
    const tokens = await page.evaluate(() => {
      const style = getComputedStyle(document.documentElement);
      return ['--found-halo-dark', '--found-halo-light'].map((name) =>
        style.getPropertyValue(name).trim(),
      );
    });
    const rgb = (hex: string) => [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));
    const [dark, light] = tokens.map(rgb);
    expect(contrastOf(dark, [255, 255, 255])).toBeGreaterThanOrEqual(3);
    expect(contrastOf(light, [0, 0, 0])).toBeGreaterThanOrEqual(3);
    expect(contrastOf(dark, photo)).toBeGreaterThanOrEqual(3);
  });
}

for (const [name, appearance, colourBlind] of [
  ['light', 'light', false],
  ['dark', 'dark', false],
  ['dark-colour-blind', 'dark', true],
  ['light-colour-blind', 'light', true],
] as const) {
  test(`Text paint and Not text paint differ in ${name}`, async ({ page }) => {
    await openApp(page, {
      ...lettered,
      settings: {
        ...lettered.settings,
        step_stages: [{ step: 'text' }],
        appearance,
        colour_blind_palette: colourBlind,
      },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.fix-value[data-paints="text"]').click();
    await expect(page.getByRole('toolbar', { name: 'Text' })).toBeVisible();
    const box = (await page.locator('.image-stage').boundingBox())!;
    const paintY = box.y + 0.18 * box.height;
    // Paint a wide Text stroke on the left half of the sky and Not text on the right half.
    await page.mouse.move(box.x + 0.2 * box.width, paintY);
    await page.mouse.down();
    await page.mouse.move(box.x + 0.35 * box.width, paintY, { steps: 4 });
    await page.mouse.up();
    await page.getByRole('radio', { name: 'Not text' }).click();
    await page.mouse.move(box.x + 0.65 * box.width, paintY);
    await page.mouse.down();
    await page.mouse.move(box.x + 0.8 * box.width, paintY, { steps: 4 });
    await page.mouse.up();
    await expect(page.locator('.mask-paint .exclude-tint')).toBeVisible();
    await page.mouse.move(0, 0, { steps: 2 });

    const sampleStrip = async (x: number, y: number, width: number) => {
      const shot = await page.screenshot({
        clip: { x: Math.round(x), y: Math.round(y), width, height: 1 },
      });
      return page.evaluate(
        async ([base64, count]) => {
          const image = new Image();
          image.src = `data:image/png;base64,${base64}`;
          await image.decode();
          const canvas = document.createElement('canvas');
          canvas.width = Number(count);
          canvas.height = 1;
          const context = canvas.getContext('2d')!;
          context.drawImage(image, 0, 0);
          const data = context.getImageData(0, 0, Number(count), 1).data;
          return Array.from({ length: Number(count) }, (_, i) => [...data.slice(i * 4, i * 4 + 3)]);
        },
        [shot.toString('base64'), String(width)] as const,
      );
    };

    const textPixels = await sampleStrip(box.x + 0.25 * box.width, paintY, 12);
    const excludePixels = await sampleStrip(box.x + 0.7 * box.width, paintY, 16);
    const maxContrast = Math.max(
      ...textPixels.flatMap((a) => excludePixels.map((b) => contrastOf(a, b))),
    );
    expect(maxContrast).toBeGreaterThanOrEqual(3);
  });
}

for (const appearance of ['light', 'dark'] as const) {
  test(`open Why this plan has no serious axe violations in ${appearance}`, async ({ page }) => {
    const { default: AxeBuilder } = await import('@axe-core/playwright');
    const { explanation, quicker } = await import('./apx-fixture');
    await openApp(page, {
      ...ready,
      features: [...(ready.features ?? []), 'diagnosis', 'fix_strength', 'stage_params_and_masks'],
      installed: [...(ready.installed ?? []), 'nafnet_sidd_width64', 'fbcnn_color'],
      settings: { ...ready.settings, quality: 'best', suggestions: true, appearance },
      suggestions: { explain: explanation, alternatives: [quicker] },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('button', { name: 'Suggest', exact: true }).click();
    await page.getByRole('button', { name: /Why this plan/ }).click();
    const results = await new AxeBuilder({ page })
      .include('[aria-label="Custom recipe"]')
      .analyze();
    expect(
      results.violations.filter((violation) =>
        ['critical', 'serious'].includes(violation.impact ?? ''),
      ),
    ).toEqual([]);
  });

  for (const colourBlind of [false, true] as const) {
    test(`Look and both Instead rows have no serious axe violations in ${appearance}${colourBlind ? ' colour-blind' : ''}`, async ({
      page,
    }) => {
      const { default: AxeBuilder } = await import('@axe-core/playwright');
      const { explanation, moreDetail, quicker } = await import('./apx-fixture');
      await openApp(page, {
        ...ready,
        features: [
          ...(ready.features ?? []),
          'diagnosis',
          'fix_strength',
          'stage_params_and_masks',
        ],
        installed: [...(ready.installed ?? []), 'nafnet_sidd_width64', 'fbcnn_color'],
        settings: {
          ...ready.settings,
          quality: 'best',
          suggestions: true,
          suggest_look: 'more_detail',
          appearance,
          colour_blind_palette: colourBlind,
        },
        suggestions: {
          explain: explanation,
          lookAvailable: true,
          alternatives: [quicker],
          moreDetail,
        },
      });
      await showPane(page, 'enhance');
      await page.getByRole('button', { name: 'Not now' }).click();
      await page.getByRole('button', { name: 'Suggest', exact: true }).click();
      await page.getByRole('button', { name: /Why this plan/ }).click();
      const results = await new AxeBuilder({ page })
        .include('[aria-label="Custom recipe"]')
        .analyze();
      expect(
        results.violations.filter((violation) =>
          ['critical', 'serious'].includes(violation.impact ?? ''),
        ),
      ).toEqual([]);
    });
  }
}

test('black theme and 150% interface text scale apply from Settings > Appearance', async ({
  page,
}) => {
  await openApp(page, withOutputs);
  await emit(page, 'native-menu-action', 'app.settings');
  const dialog = page.getByRole('dialog', { name: 'Settings' });
  await dialog.getByRole('tab', { name: 'Appearance' }).click();

  await dialog.getByRole('radio', { name: 'Black' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'black');
  await expect(page.locator('html')).toHaveAttribute('data-polarity', 'dark');
  const stageBg = await page.evaluate(() =>
    getComputedStyle(document.documentElement).getPropertyValue('--stage').trim(),
  );
  expect(stageBg).toBe('#000000');

  const scaleSelect = dialog.getByLabel('Interface text');
  await scaleSelect.selectOption('150');
  await expect(scaleSelect).toHaveValue('150');
  const uiScale = await page
    .locator('.app-shell')
    .evaluate((el) => getComputedStyle(el).getPropertyValue('--ui-scale').trim());
  expect(uiScale).toBe('1.5');
});
