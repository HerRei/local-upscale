import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { withOutputs } from './fixtures';

// On the light well the photo is separated by a hairline, not by the heavy dark-theme shadow, so a
// white photo stays visible. Dark keeps its shadow.

/** Replaces the shown picture by a plain white one of the same size. */
async function whitePhoto(page: Page) {
  await page.evaluate(async () => {
    const image = document.querySelector('.image-stage img') as HTMLImageElement;
    const canvas = document.createElement('canvas');
    canvas.width = image.naturalWidth || 640;
    canvas.height = image.naturalHeight || 400;
    const context = canvas.getContext('2d')!;
    context.fillStyle = '#ffffff';
    context.fillRect(0, 0, canvas.width, canvas.height);
    image.src = canvas.toDataURL('image/png');
    await image.decode();
  });
}

test('white photo on the light well keeps a hairline edge @visual', async ({ page }) => {
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, appearance: 'light' },
  });
  await showPane(page, 'preview');
  const stage = page.locator('.preview-pane .image-stage').first();
  await expect(stage).toBeVisible();
  await whitePhoto(page);
  await page.evaluate(() => document.fonts.ready);
  await expect(page).toHaveScreenshot('photo-edge-white-on-light.png');
});

test('the photo has a hairline in light and its shadow in dark', async ({ page }) => {
  for (const appearance of ['light', 'dark'] as const) {
    await openApp(page, { ...withOutputs, settings: { ...withOutputs.settings, appearance } });
    await showPane(page, 'preview');
    const stage = page.locator('.preview-pane .image-stage').first();
    await expect(stage).toBeVisible();
    const shadow = await stage.evaluate((node) => getComputedStyle(node).boxShadow);
    if (appearance === 'light') expect(shadow).toMatch(/0px 0px 0px 1px/);
    else expect(shadow).toMatch(/0px 18px 60px 0px/);
  }
});
