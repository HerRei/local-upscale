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

    // Bundled zh-CN starts pre-filled above the 80% coverage gate; editing a key keeps it valid.
    const settingsField = page.locator('textarea[data-key="settings.title"]');
    await expect(settingsField).toHaveValue('设置');
    await expect(page.locator('#total-progress-text')).toHaveText(/\((?:[89]\d|100)%\)/);

    // Plural key in Start here (app.clearList.title_other only for zh-CN).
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

    // Download zh-CN.json and verify format, edited entry, and absence of _one keys.
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: 'Download zh-CN.json' }).click(),
    ]);
    expect(download.suggestedFilename()).toBe('zh-CN.json');
    const downloadedPath = await download.path();
    expect(downloadedPath).not.toBeNull();
    const zhExport = JSON.parse(readFileSync(downloadedPath!, 'utf8')) as Record<string, string>;
    expect(zhExport['settings.title']).toBe('设置');
    expect(zhExport['app.clearList.title_other']).toBe('从列表中清除全部 {{count}} 项？');
    expect(Object.keys(zhExport).some((k) => k.endsWith('_one'))).toBe(false);
    expect(Object.keys(zhExport).length).toBeGreaterThan(3800);

    // Switching to an unbundled language starts empty, tracks progress, jumps with Ctrl+Enter, and exports only translated keys.
    await languageSelect.selectOption('__other__');
    await page.getByLabel('BCP 47 tag', { exact: true }).fill('ko');
    await page.getByLabel('BCP 47 tag', { exact: true }).press('Enter');
    await expect(page.locator('textarea[data-key="app.clearList.title_one"]')).toHaveCount(0);
    await expect(page.locator('textarea[data-key="app.clearList.title_other"]')).toBeVisible();
    await settingsField.fill('설정');
    await expect(page.locator('#total-progress-text')).toContainText('1 / ');
    await pluralField.fill('목록에서 {{count}}개 항목을 모두 지우시겠습니까?');
    await pluralField.focus();
    await page.keyboard.press('Control+Enter');
    const focusedKey = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      return el?.tagName === 'TEXTAREA' ? (el.dataset.key ?? null) : null;
    });
    expect(focusedKey).not.toBeNull();
    expect(focusedKey).not.toBe('app.clearList.title_other');
    expect(focusedKey).not.toBe('settings.title');

    const [koDownload] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: 'Download ko.json' }).click(),
    ]);
    expect(koDownload.suggestedFilename()).toBe('ko.json');
    const koPath = await koDownload.path();
    expect(koPath).not.toBeNull();
    expect(readFileSync(koPath!, 'utf8')).toBe(
      `${JSON.stringify(
        {
          'app.clearList.title_other': '목록에서 {{count}}개 항목을 모두 지우시겠습니까?',
          'settings.title': '설정',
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
