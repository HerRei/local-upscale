import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { openApp } from './app';
import { emit } from './fake-host';
import { empty, firstRun, ready, video } from './fixtures';

// Captures the 12 acceptance screenshots plus high-contrast and Atkinson Hyperlegible checks
// into WHATS_NEW_SHOTS_DIR for visual review. Skipped when WHATS_NEW_SHOTS_DIR is unset.
const dir = process.env.WHATS_NEW_SHOTS_DIR;
test.skip(!dir, 'WHATS_NEW_SHOTS_DIR not set');

const LABS_FEATURES = [
  ...(ready.features ?? []),
  'diagnosis',
  'edit_expand',
  'image_seedvr2_recover_labs',
];

async function settleAndSave(page: Page, name: string): Promise<void> {
  mkdirSync(dir!, { recursive: true });
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.all([...document.images].map((img) => img.decode().catch(() => {})));
  });
  await page.waitForTimeout(150);
  await page.screenshot({ path: join(dir!, `${name}.png`) });
}

test('1440x900 Light 100% EN empty viewer with Welcome dismissed', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'light', interface_scale: 100, language: 'en' },
  });
  await settleAndSave(page, '01-empty-light-1440x900-en-100');
});

test('1440x900 Dark 100% EN first-run viewer with Welcome visible', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, {
    ...firstRun,
    features: LABS_FEATURES,
    settings: { appearance: 'dark', interface_scale: 100, language: 'en' },
  });
  await settleAndSave(page, '02-first-run-dark-1440x900-en-100');
});

test('1440x900 Light 100% EN dialog', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'light', interface_scale: 100, language: 'en' },
  });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await settleAndSave(page, '03-dialog-light-1440x900-en-100');
});

test('1440x900 Dark 100% EN dialog over loaded photo', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, {
    ...ready,
    features: LABS_FEATURES,
    settings: { ...ready.settings, appearance: 'dark', interface_scale: 100, language: 'en' },
  });
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await settleAndSave(page, '04-dialog-dark-1440x900-en-photo');
});

test('1440x900 Black 100% EN dialog over loaded video', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, {
    ...video,
    features: LABS_FEATURES,
    settings: { ...video.settings, appearance: 'black', interface_scale: 100, language: 'en' },
  });
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await settleAndSave(page, '05-dialog-black-1440x900-en-video');
});

test('880x640 Light 100% EN empty viewer with Welcome', async ({ page }) => {
  await page.setViewportSize({ width: 880, height: 640 });
  await openApp(page, {
    ...firstRun,
    features: LABS_FEATURES,
    settings: { appearance: 'light', interface_scale: 100, language: 'en' },
  });
  await settleAndSave(page, '06-empty-welcome-light-880x640-en-100');
});

test('880x640 Dark 150% EN dialog top and bottom scroll positions', async ({ page }) => {
  await page.setViewportSize({ width: 880, height: 640 });
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'dark', interface_scale: 150, language: 'en' },
  });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  const dialog = page.getByRole('dialog', { name: "What's new in 0.8.0" });
  await expect(dialog).toBeVisible();
  await settleAndSave(page, '07a-dialog-dark-880x640-en-150-top');

  await dialog.locator('.whats-new-body').evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await settleAndSave(page, '07b-dialog-dark-880x640-en-150-bottom');
});

test('880x640 Black 150% de-DE empty viewer and dialog', async ({ page }) => {
  await page.setViewportSize({ width: 880, height: 640 });
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'black', interface_scale: 150, language: 'de' },
  });
  await settleAndSave(page, '08a-empty-black-880x640-de-150');

  await page.getByRole('button', { name: 'Neu in 0.8.0' }).click();
  await expect(page.getByRole('dialog', { name: 'Neu in 0.8.0' })).toBeVisible();
  await settleAndSave(page, '08b-dialog-black-880x640-de-150');
});

test('880x640 Light 150% zh-CN dialog', async ({ page }) => {
  await page.setViewportSize({ width: 880, height: 640 });
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'light', interface_scale: 150, language: 'zh-CN' },
  });
  await page.getByRole('button', { name: '0.8.0 新功能' }).click();
  await expect(page.getByRole('dialog', { name: '0.8.0 新功能' })).toBeVisible();
  await settleAndSave(page, '09-dialog-light-880x640-zh-cn-150');
});

test('880x640 Dark 150% Pseudo dialog with opener failure', async ({ page }) => {
  await page.setViewportSize({ width: 880, height: 640 });
  await page.addInitScript(() => localStorage.setItem('localsr.i18n.pseudo', '1'));
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    openNoHandler: true,
    settings: { appearance: 'dark', interface_scale: 150, language: 'pseudo' },
  });
  await emit(page, 'native-menu-action', 'help.whats-new');
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('h2')).toContainText('[');
  await dialog.locator('.whats-new-footer .link-button').first().click();
  await expect(dialog.getByRole('status')).toBeVisible();
  await settleAndSave(page, '10-dialog-dark-880x640-pseudo-150-error');
});

test('880x613 Light 150% de-DE reduced content height with native menu', async ({ page }) => {
  await page.setViewportSize({ width: 880, height: 613 });
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'light', interface_scale: 150, language: 'de' },
  });
  await settleAndSave(page, '11a-empty-light-880x613-de-150');

  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: 'Neu in 0.8.0' })).toBeVisible();
  await settleAndSave(page, '11b-dialog-light-880x613-de-150');
});

test('1280x800 Forced Colors 150% EN focused link and inline error', async ({
  page,
}, testInfo) => {
  test.skip(!testInfo.project.name.startsWith('chromium'), 'forced-colors is Chromium-only');
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.emulateMedia({ forcedColors: 'active' });
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    openNoHandler: true,
    settings: { interface_scale: 150, language: 'en' },
  });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  const dialog = page.getByRole('dialog', { name: "What's new in 0.8.0" });
  const notesBtn = dialog.getByRole('button', { name: 'Full release notes' });
  await notesBtn.click();
  await expect(dialog.getByRole('status')).toBeVisible();
  // Move focus with keyboard so :focus-visible outline renders in Forced Colors.
  await page.keyboard.press('Tab');
  await page.keyboard.press('Shift+Tab');
  await expect(notesBtn).toBeFocused();
  await settleAndSave(page, '12-dialog-forced-colors-1280x800-en-150');
});

test('High-contrast Light, High-contrast Dark, and Atkinson Hyperlegible at 150%', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });

  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'light', contrast: 'high', interface_scale: 100, language: 'en' },
  });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  await settleAndSave(page, '13a-dialog-hc-light-1280x800-en-100');

  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: { appearance: 'dark', contrast: 'high', interface_scale: 100, language: 'en' },
  });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  await settleAndSave(page, '13b-dialog-hc-dark-1280x800-en-100');

  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    settings: {
      appearance: 'dark',
      interface_font: 'legible',
      interface_scale: 150,
      language: 'en',
    },
  });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  await settleAndSave(page, '13c-dialog-atkinson-dark-1280x800-en-150');
});
