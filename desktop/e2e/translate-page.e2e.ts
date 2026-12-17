import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { expect, test } from '@playwright/test';

const TRANSLATE_PAGE_URL = pathToFileURL(
  resolve(dirname(fileURLToPath(import.meta.url)), '../../translate/LocalSR-translate.html'),
).href;

test.describe('standalone LocalSR translation page (file://)', () => {
  test('translates a Start here key and plural key, downloads valid zh-CN.json, and makes no network requests', async ({
    page,
  }) => {
    const networkRequests: string[] = [];
    const pageErrors: string[] = [];

    page.on('request', (request) => {
      const url = request.url();
      if (!url.startsWith('file:') && !url.startsWith('blob:')) {
        networkRequests.push(url);
      }
    });
    page.on('pageerror', (error) => {
      pageErrors.push(error.message);
    });

    await page.goto(TRANSLATE_PAGE_URL);

    await expect(
      page.getByRole('heading', { level: 1, name: 'LocalSR Translation Editor' }),
    ).toBeVisible();
    const languageSelect = page.getByLabel('Language', { exact: true });
    await expect(languageSelect).toHaveValue('zh-CN');
    await expect(page.getByRole('heading', { level: 2, name: 'Start here' })).toBeVisible();

    // Translate a Start here key (settings.title).
    const settingsField = page.locator('textarea[data-key="settings.title"]');
    await settingsField.fill('设置');
    await expect(page.locator('#total-progress-text')).toContainText('1 / ');

    // Translate a plural key in Start here (app.clearList.title_other for zh-CN).
    const pluralField = page.locator('textarea[data-key="app.clearList.title_other"]');
    await expect(page.locator('textarea[data-key="app.clearList.title_one"]')).toHaveCount(0);

    // Missing placeholder triggers a live error.
    await pluralField.fill('从列表中清除全部项？');
    await expect(pluralField).toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('#error-jump-btn')).toBeVisible();
    await expect(page.locator('#error-jump-btn')).toContainText('1 error');

    // Fixing the placeholder clears the error.
    await pluralField.fill('从列表中清除全部 {{count}} 项？');
    await expect(pluralField).not.toHaveAttribute('aria-invalid', 'true');
    await expect(page.locator('#error-jump-btn')).toBeHidden();

    // Ctrl+Enter jumps to the next untranslated field.
    await pluralField.focus();
    await page.keyboard.press('Control+Enter');
    const focusedKey = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      return el?.tagName === 'TEXTAREA' ? (el.dataset.key ?? null) : null;
    });
    expect(focusedKey).not.toBeNull();
    expect(focusedKey).not.toBe('app.clearList.title_other');
    expect(focusedKey).not.toBe('settings.title');

    // Download zh-CN.json and verify format and contents.
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: 'Download zh-CN.json' }).click(),
    ]);
    expect(download.suggestedFilename()).toBe('zh-CN.json');
    const downloadedPath = await download.path();
    expect(downloadedPath).not.toBeNull();
    const rawJson = readFileSync(downloadedPath!, 'utf8');
    expect(rawJson).toBe(
      `${JSON.stringify(
        {
          'app.clearList.title_other': '从列表中清除全部 {{count}} 项？',
          'settings.title': '设置',
        },
        null,
        2,
      )}\n`,
    );

    // Switching language updates plural forms dynamically (de -> one + other, ru -> 4 forms).
    await languageSelect.selectOption('de');
    await expect(page.locator('textarea[data-key="app.clearList.title_one"]')).toBeVisible();
    await expect(page.locator('textarea[data-key="app.clearList.title_other"]')).toBeVisible();

    await languageSelect.selectOption('__other__');
    await page.getByLabel('BCP 47 tag', { exact: true }).fill('ru');
    await page.getByLabel('BCP 47 tag', { exact: true }).press('Enter');
    await expect(page.locator('textarea[data-key="app.clearList.title_one"]')).toBeVisible();
    await expect(page.locator('textarea[data-key="app.clearList.title_few"]')).toBeVisible();
    await expect(page.locator('textarea[data-key="app.clearList.title_many"]')).toBeVisible();
    await expect(page.locator('textarea[data-key="app.clearList.title_other"]')).toBeVisible();

    expect(networkRequests).toEqual([]);
    expect(pageErrors).toEqual([]);
  });
});
