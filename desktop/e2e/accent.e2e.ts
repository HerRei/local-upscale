import { expect, test } from '@playwright/test';
import { contrastOnPage, openApp } from './app';
import { ready } from './fixtures';

const YELLOW = { light: '#ffc726', dark: '#ffc600' };

test('system accent on macOS sets yellow accent, black text, inset edge, and >= 4.5 contrast', async ({
  page,
}) => {
  await openApp(page, {
    ...ready,
    systemAccent: YELLOW,
    settings: { ...ready.settings, appearance: 'light', accent: 'system' },
  });

  const start = page.getByRole('button', { name: 'Upscale', exact: true });
  await expect(start).toHaveCSS('background-color', 'rgb(255, 199, 38)');
  await expect(start).toHaveCSS('color', 'rgb(0, 0, 0)');
  const boxShadow = await start.evaluate((el) => getComputedStyle(el).boxShadow);
  expect(boxShadow).toContain('inset');
  expect(boxShadow).toContain('rgb(178, 139, 27)');
  expect(await contrastOnPage(start)).toBeGreaterThanOrEqual(4.5);
});

test('colour-blind palette and high contrast keep the stylesheet accent over the system accent', async ({
  page,
}) => {
  await openApp(page, {
    ...ready,
    systemAccent: YELLOW,
    settings: {
      ...ready.settings,
      appearance: 'light',
      accent: 'system',
      colour_blind_palette: true,
    },
  });
  const startCb = page.getByRole('button', { name: 'Upscale', exact: true });
  await expect(startCb).toHaveCSS('background-color', 'rgb(23, 80, 42)');
  await expect(startCb).toHaveCSS('color', 'rgb(255, 255, 255)');

  await openApp(page, {
    ...ready,
    systemAccent: YELLOW,
    settings: {
      ...ready.settings,
      appearance: 'light',
      accent: 'system',
      contrast: 'high',
    },
  });
  const startHc = page.getByRole('button', { name: 'Upscale', exact: true });
  await expect(startHc).toHaveCSS('background-color', 'rgb(20, 67, 143)');
  await expect(startHc).toHaveCSS('color', 'rgb(255, 255, 255)');
});

test('accent localsr keeps default blue with white text', async ({ page }) => {
  await openApp(page, {
    ...ready,
    systemAccent: YELLOW,
  });

  const start = page.getByRole('button', { name: 'Upscale', exact: true });
  await expect(start).toHaveCSS('background-color', 'rgb(41, 104, 222)');
  await expect(start).toHaveCSS('color', 'rgb(255, 255, 255)');
});

test('theme grid previews use the current system accent and custom accent persists across reload', async ({
  page,
}) => {
  const PINK = { light: '#f74f9e', dark: '#f74f9e' };
  await openApp(page, {
    ...ready,
    systemAccent: PINK,
    settings: { ...ready.settings, appearance: 'dark', accent: 'system' },
  });

  // Open Settings > Appearance
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Settings' });
  await dialog.getByRole('tab', { name: 'Appearance' }).click();

  // Both Dark and Black theme previews must show the current Pink accent (not Dark blue / Black pink).
  const darkCta = dialog.getByRole('radio', { name: 'Dark' }).locator('.setup-mock-cta');
  const blackCta = dialog.getByRole('radio', { name: 'Black' }).locator('.setup-mock-cta');
  const lightCta = dialog.getByRole('radio', { name: 'Light' }).locator('.setup-mock-cta');
  await expect(darkCta).toHaveCSS('background-color', 'rgb(247, 79, 158)');
  await expect(blackCta).toHaveCSS('background-color', 'rgb(247, 79, 158)');
  await expect(lightCta).toHaveCSS('background-color', 'rgb(247, 79, 158)');

  // Choose Custom accent and pick a custom colour via the native colour input (live, no Save button).
  await dialog.getByLabel('Accent colour', { exact: true }).selectOption('custom');
  const colorInput = dialog.getByLabel('Pick a custom accent colour');
  await colorInput.fill('#f37513');

  // Theme previews and primary button update live.
  await expect(darkCta).toHaveCSS('background-color', 'rgb(243, 117, 19)');
  await expect(blackCta).toHaveCSS('background-color', 'rgb(243, 117, 19)');
  await expect(lightCta).toHaveCSS('background-color', 'rgb(243, 117, 19)');
  await page.keyboard.press('Escape');
  const start = page.getByRole('button', { name: 'Upscale', exact: true });
  await expect(start).toHaveCSS('background-color', 'rgb(243, 117, 19)');

  // Reload the fake host and confirm the custom colour is still active.
  await page.reload();
  await expect(page.locator('.app-shell')).not.toHaveClass(/booting/);
  await expect(page.getByRole('button', { name: 'Upscale', exact: true })).toHaveCSS(
    'background-color',
    'rgb(243, 117, 19)',
  );
});
