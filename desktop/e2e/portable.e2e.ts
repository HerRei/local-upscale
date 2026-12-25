import { expect, test, type Locator, type Page } from '@playwright/test';
import { contrastOnPage, openApp } from './app';
import { emit, hostCalls, type Scenario } from './fake-host';
import { portableStick } from './fixtures';

// A portable copy (#200) looks like any other: one block in Settings › Storage, one line in
// the update notice and a paragraph in the update window, all from the host's `portable`.

const LINE =
  'A portable copy is updated by hand: unpack the new zip, quit LocalSR, and move LocalSR-Data into the new folder.';
const PARAGRAPH =
  'This is a portable copy, so LocalSR does not replace it by itself. To update: download the new zip, unpack it, quit LocalSR, and move the folder LocalSR-Data from this folder into the new one. Your settings, recipes, queue, models and engines are in LocalSR-Data. LocalSR backs up your profile on the first launch of the new version.';

// Safari, and so WebKit on macOS, skips buttons with a plain Tab unless "Press Tab to
// highlight each item" is on; Option+Tab does it (as in keyboard.e2e.ts).
const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

type Box = { x: number; y: number; width: number; height: number };
const apart = (a: Box, b: Box) =>
  a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y;
const box = async (locator: Locator): Promise<Box> => {
  const found = await locator.boundingBox();
  expect(found).not.toBeNull();
  return found!;
};

async function openStorage(page: Page, scenario: Scenario = portableStick): Promise<Locator> {
  await openApp(page, scenario);
  await emit(page, 'native-menu-action', 'app.settings');
  const dialog = page.getByRole('dialog', { name: 'Settings' });
  await dialog.getByRole('tab', { name: 'Storage' }).click();
  await expect(dialog.locator('.setting-block').first()).toContainText('Data folder');
  return dialog;
}

async function openUpdateWindow(page: Page): Promise<Locator> {
  await openApp(page, portableStick);
  await emit(page, 'native-menu-action', 'app.updates');
  const dialog = page.getByRole('dialog', { name: 'Software update' });
  await expect(dialog).toContainText(PARAGRAPH);
  return dialog;
}

test.describe('portable copy', () => {
  test('the update notice sends the copy to the download page, in one strip on a wide window', async ({
    page,
  }) => {
    await openApp(page, portableStick);
    const notice = page.locator('.update-notice');
    await expect(notice).toContainText('LocalSR 0.7.1-beta is available');
    await expect(notice).toContainText(LINE);
    const buttons = notice.getByRole('button');
    await expect(buttons).toHaveText(['Download', 'Skip this version', "What's new", '×']);

    for (const width of [page.viewportSize()!.width, 880]) {
      await page.setViewportSize({ width, height: 640 });
      const text = await box(notice.locator('.text'));
      const group = await box(notice.locator('.buttons'));
      const strip = await box(notice);
      expect(apart(text, group), `text and buttons overlap at ${width} px`).toBe(true);
      // The text wraps inside its column and never runs out of the strip.
      const line = notice.locator('.text span').first();
      expect(await line.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(
        true,
      );
      expect(text.x + text.width).toBeLessThanOrEqual(group.x + 0.5);
      for (const button of await buttons.all()) {
        const own = await box(button);
        expect(own.x + own.width).toBeLessThanOrEqual(strip.x + strip.width + 0.5);
        expect(own.y + own.height).toBeLessThanOrEqual(strip.y + strip.height + 0.5);
      }
      if (width >= 1440) {
        // One strip: the line on one line, the four buttons in one row beside it.
        const tops = await Promise.all((await buttons.all()).map(async (b) => (await box(b)).y));
        expect(Math.max(...tops) - Math.min(...tops)).toBeLessThanOrEqual(0.5);
        const lineHeight = await line.evaluate((element) =>
          parseFloat(getComputedStyle(element).lineHeight || '0'),
        );
        const lineBox = await box(line);
        expect(lineBox.height).toBeLessThan((lineHeight || 16) * 1.5);
      }
    }

    await notice.getByRole('button', { name: 'Download', exact: true }).click();
    await expect.poll(async () => (await hostCalls(page, 'open_download_page')).length).toBe(1);
    expect(await hostCalls(page, 'download_update')).toHaveLength(0);
    expect(await hostCalls(page, 'install_update')).toHaveLength(0);
  });

  test('Settings › Storage shows the data folder first, as wide as the model folder', async ({
    page,
  }) => {
    const dialog = await openStorage(page);
    const blocks = dialog.locator('.setting-block');
    await expect(blocks.nth(0).locator('.setting-label')).toHaveText('Data folder');
    await expect(blocks.nth(1).locator('.setting-label')).toHaveText('Model folder');
    await expect(blocks.nth(0)).toContainText('41.0 GB free on this drive');
    await expect(blocks.nth(1)).toContainText(
      'A folder outside the data folder does not travel with this copy.',
    );
    const data = blocks.nth(0).locator('.directory-field');
    const models = blocks.nth(1).locator('.directory-field');
    await expect(data.locator('.file-name')).toHaveAttribute('title', 'E:\\LocalSR\\LocalSR-Data');
    await expect(data.locator('b')).toHaveText('Reveal');
    const [own, other] = [await box(data), await box(models)];
    expect(Math.abs(own.width - other.width)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(own.x - other.x)).toBeLessThanOrEqual(0.5);

    await dialog.getByRole('button', { name: 'Show the data folder in File Explorer' }).click();
    await expect.poll(async () => (await hostCalls(page, 'reveal_data_folder')).length).toBe(1);
  });

  test('a long data folder path is cut in its middle, not wrapped', async ({ page }) => {
    const long = `E:\\${'Portable copies of LocalSR for the photo club\\'.repeat(3)}${'x'.repeat(26)}\\LocalSR-Data`;
    expect(long.length).toBe(180);
    const dialog = await openStorage(page, {
      ...portableStick,
      portable: { ...portableStick.portable!, dataDirectory: long },
    });
    const blocks = dialog.locator('.setting-block');
    const data = blocks.nth(0).locator('.directory-field');
    const models = blocks.nth(1).locator('.directory-field');
    await expect(data.locator('.file-name')).toHaveAttribute('title', long);
    const head = data.locator('.file-name-head');
    expect(await head.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true);
    // The end of the path stays readable.
    const tail = (await data.locator('.file-name-tail').textContent()) ?? '';
    expect(tail.length).toBeGreaterThan(5);
    expect(long.endsWith(tail)).toBe(true);
    const [own, other] = [await box(data), await box(models)];
    expect(Math.abs(own.height - other.height)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(own.width - other.width)).toBeLessThanOrEqual(0.5);
  });

  test('Tab reaches Reveal and shows its focus ring', async ({ page, browserName }) => {
    // By keyboard alone: the section rail's arrows, then Tab.
    await openApp(page, portableStick);
    await emit(page, 'native-menu-action', 'app.settings');
    const dialog = page.getByRole('dialog', { name: 'Settings' });
    await dialog.getByRole('tab', { name: 'General' }).focus();
    for (let step = 0; step < 5; step++) await page.keyboard.press('ArrowDown');
    await expect(dialog.getByRole('tab', { name: 'Storage' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    const reveal = dialog.getByRole('button', { name: 'Show the data folder in File Explorer' });
    let reached = false;
    for (let press = 0; press < 12 && !reached; press++) {
      await page.keyboard.press(tabKey(browserName));
      reached = await reveal.evaluate((element) => element === document.activeElement);
    }
    expect(reached).toBe(true);
    expect(
      await reveal.evaluate((element) => {
        const style = getComputedStyle(element);
        return (
          element.matches(':focus-visible') &&
          style.outlineStyle !== 'none' &&
          parseFloat(style.outlineWidth) > 0
        );
      }),
    ).toBe(true);
  });

  test('the update window fits 880 × 640 and opens the download page', async ({ page }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    const dialog = await openUpdateWindow(page);
    await expect(dialog).toContainText(
      'Installed build: windows-x86_64-cpu-native · portable copy',
    );
    await expect(dialog.getByRole('combobox', { name: 'Release channel' })).toBeVisible();
    await expect(dialog.getByRole('button', { name: /Download update/ })).toHaveCount(0);
    expect(
      await dialog.evaluate((element) => element.scrollWidth <= element.clientWidth),
      'the update window scrolls sideways',
    ).toBe(true);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
    const frame = await box(dialog);
    expect(frame.x).toBeGreaterThanOrEqual(0);
    expect(frame.x + frame.width).toBeLessThanOrEqual(880);
    await dialog.getByRole('button', { name: 'Open download page' }).click();
    await expect.poll(async () => (await hostCalls(page, 'open_download_page')).length).toBe(1);
    expect(await hostCalls(page, 'download_update')).toHaveLength(0);
  });

  for (const appearance of ['dark', 'light'] as const)
    test(`the portable texts keep their contrast in ${appearance}`, async ({ page }) => {
      const dialog = await openStorage(page, {
        ...portableStick,
        settings: { ...portableStick.settings, appearance },
      });
      await expect(page.locator('html')).toHaveAttribute('data-theme', appearance);
      const block = dialog.locator('.setting-block').first();
      for (const part of [
        block.locator('.setting-label'),
        block.locator('.setting-desc'),
        block.locator('.file-name-head'),
        block.locator('.directory-field b'),
        block.locator('.settings-note'),
      ])
        expect(await contrastOnPage(part)).toBeGreaterThanOrEqual(4.5);
      await page.keyboard.press('Escape');
      const line = page.locator('.update-notice .text span').first();
      await expect(line).toHaveText(LINE);
      expect(await contrastOnPage(line)).toBeGreaterThanOrEqual(4.5);
    });
});

test.describe('portable copy screens @visual', () => {
  test('Settings › Storage of a portable copy', async ({ page }) => {
    await openStorage(page);
    await page.evaluate(() => document.fonts.ready);
    await expect(page).toHaveScreenshot('settings-storage-portable.png');
  });

  test('the update notice of a portable copy', async ({ page }) => {
    await openApp(page, portableStick);
    await expect(page.locator('.update-notice')).toContainText(LINE);
    await page.evaluate(() => document.fonts.ready);
    await expect(page).toHaveScreenshot('update-notice-portable.png');
  });

  test('the update window of a portable copy', async ({ page }) => {
    await openUpdateWindow(page);
    await page.evaluate(() => document.fonts.ready);
    await expect(page).toHaveScreenshot('update-window-portable.png');
  });
});
