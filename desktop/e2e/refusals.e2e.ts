import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { answer, hostCalls, refuse } from './fake-host';
import { webpTooBig, withOutputs } from './fixtures';

// The host refuses a command (an unsupported file, a queue that just became busy). The
// window says so in a dialog instead of doing nothing.
test.describe('a refused host call', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, { ...withOutputs, photos: 3 });
    await showPane(page, 'media');
  });

  test('Add Media… names the problem', async ({ page }) => {
    await answer(page, 'choose_media_files', ['/fixture/photo.heic']);
    await refuse(page, 'add_media', 'unsupported media file type');
    await page.getByRole('button', { name: 'Add Media…' }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not add files');
    await expect(page.getByRole('dialog')).toContainText('unsupported media file type');
  });

  test('Add folder… names the problem', async ({ page }) => {
    await answer(page, 'choose_media_folder', '/fixture/folder');
    await refuse(page, 'scan_media_folder', 'Permission denied (os error 13)');
    await page.getByRole('button', { name: 'Add folder…' }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not add the folder');
    await expect(page.getByRole('dialog')).toContainText('Permission denied');
  });

  test('clicking an item names the problem', async ({ page }) => {
    await refuse(page, 'select_media', 'media item not found');
    await page.getByRole('button', { name: /^Alpine lake 3\.jpg/ }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not select the item');
  });

  test('Remove names the problem and keeps the item', async ({ page }) => {
    await refuse(page, 'remove_media', 'wait for the current queue to finish');
    await page.getByRole('button', { name: 'Remove Alpine lake 3.jpg' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('Could not remove the item');
    await dialog.getByRole('button', { name: 'OK', exact: true }).click();
    await expect(page.getByRole('button', { name: /^Alpine lake 3\.jpg/ })).toBeVisible();
  });
});

test.describe('an engine the host gave up on', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, { engineGivenUp: true });
    await expect(page.locator('footer.status-bar')).toContainText('Try again, or restart LocalSR.');
  });

  test('Try again starts the engine and the button goes away', async ({ page }) => {
    const bar = page.locator('footer.status-bar');
    await bar.getByRole('button', { name: 'Try again' }).click();
    await expect(bar).toContainText('Starting engine');
    await expect(bar.getByRole('button', { name: 'Try again' })).toHaveCount(0);
  });

  test('a refusal is shown in a dialog', async ({ page }) => {
    await refuse(page, 'retry_engine', 'the inference engine is not waiting to be tried again');
    await page.getByRole('button', { name: 'Try again' }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not restart the engine');
    await expect(page.getByRole('dialog')).toContainText('not waiting to be tried again');
  });
});

// A size the output format cannot store is refused where it is typed, before the host is asked.
test.describe('a size the output format cannot store', () => {
  const limit = 'A WebP image holds at most 16383 pixels on a side.';

  test('is refused in the Custom popover and never reaches the host', async ({ page }) => {
    await openApp(page, webpTooBig);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('radio', { name: 'Custom' }).click();
    const field = page.getByRole('textbox', { name: 'Long edge' });
    await field.fill('20000');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('status').filter({ hasText: limit })).toHaveText(
      `${limit} Choose a smaller size or another format.`,
    );
    await expect(field).toHaveAttribute('aria-invalid', 'true');
    await expect(field).toHaveValue('20000');
    const saved = await hostCalls(page, 'save_settings');
    expect(
      saved.some(
        (call) =>
          (call.args as { settings: { target_size?: { pixels?: number } } }).settings.target_size
            ?.pixels === 20_000,
      ),
    ).toBe(false);
    // The first press wrote what the format can store, and a number it can store is taken.
    await field.fill('16000');
    await page.keyboard.press('Enter');
    await expect(field).not.toHaveAttribute('aria-invalid', 'true');
  });

  test('a factor that makes the photo too large says so in the foot and refuses to start', async ({
    page,
  }) => {
    await openApp(page, webpTooBig);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const start = page.locator('.status-actions button.primary.start');
    await expect(page.locator('.panel-foot .inline-warning')).toHaveText(
      '4× makes this photo 24000 px wide. A WebP image holds at most 16383 pixels on a side.',
    );
    await expect(start).toBeDisabled();
    await expect(start).toHaveAttribute(
      'title',
      'A WebP image holds at most 16383 pixels on a side, and this one would be 24000 × 16000 px. Choose a smaller size or another format.',
    );
    await page.getByRole('radio', { name: '2×' }).click();
    await expect(page.locator('.panel-foot .inline-warning')).toHaveCount(0);
    await expect(start).toBeEnabled();
  });

  test('the Format list disables WebP and reads its limit', async ({ page }) => {
    await openApp(page, {
      ...webpTooBig,
      settings: { ...webpTooBig.settings, output_format: 'png' },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-output').click();
    const webp = page.locator('#format option[value="webp"]');
    await expect(webp).toHaveText('WebP · up to 16383 px');
    await expect(webp).toBeDisabled();
    await expect(page.locator('#format option[value="jpg"]')).toBeEnabled();
  });
});
