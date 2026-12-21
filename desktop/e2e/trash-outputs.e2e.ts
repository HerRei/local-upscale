import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls } from './fake-host';
import { withOutputs } from './fixtures';

test.describe('#248 Move to Trash', () => {
  test('row leaves list without moving rows above it after confirming and shows status line', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      pairs: true,
    });
    await showPane(page, 'media');
    await page.getByRole('tab', { name: /^Outputs/ }).click();

    const list = page.getByRole('group', { name: 'Outputs' });
    const rows = list.locator('.media-row');
    await expect(rows).toHaveCount(6);

    const origBoxBefore = await rows.nth(0).boundingBox();
    const firstResultBoxBefore = await rows.nth(1).boundingBox();
    expect(origBoxBefore).not.toBeNull();
    expect(firstResultBoxBefore).not.toBeNull();

    // Hover the second result row (index 2) and click its trash icon button.
    await rows.nth(2).hover();
    const trashBtn = rows.nth(2).locator('.row-trash');
    await expect(trashBtn).toBeVisible();
    await trashBtn.click();

    // Confirmation dialog opens for single-file move; confirm moves it.
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole('button', { name: /^Move to (Trash|Recycle Bin)$/ }),
    ).toBeFocused();
    await dialog.getByRole('button', { name: /^Move to (Trash|Recycle Bin)$/ }).click();
    await expect(dialog).toHaveCount(0);
    await expect(rows).toHaveCount(5);
    expect(await hostCalls(page, 'trash_result')).toHaveLength(1);

    // Rows above it did not move.
    const origBoxAfter = await rows.nth(0).boundingBox();
    const firstResultBoxAfter = await rows.nth(1).boundingBox();
    expect(origBoxAfter?.y).toBe(origBoxBefore?.y);
    expect(firstResultBoxAfter?.y).toBe(firstResultBoxBefore?.y);

    // 6 s status line confirms move.
    await expect(
      page
        .locator('.status-bar')
        .getByRole('status')
        .filter({ hasText: /^Moved .* to the (Trash|Recycle Bin)\.$/ }),
    ).toBeVisible();
  });

  test('Delete on a focused result row opens confirm and Enter moves it to Trash', async ({
    page,
  }) => {
    // Force Linux platform so Delete is exercised deterministically on every OS.
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'platform', {
        configurable: true,
        get: () => 'Linux x86_64',
      });
    });
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      pairs: true,
    });
    await showPane(page, 'media');
    await page.getByRole('tab', { name: /^Outputs/ }).click();

    const list = page.getByRole('group', { name: 'Outputs' });
    const rows = list.locator('.media-row');
    await expect(rows).toHaveCount(6);

    // Original row ignores Delete.
    await rows.nth(0).locator('.media-select').focus();
    await page.keyboard.press('Delete');
    expect(await hostCalls(page, 'trash_result')).toHaveLength(0);

    // Result row responds to Delete with confirmation; Enter confirms.
    await page.keyboard.press('ArrowDown');
    await expect(rows.nth(1).locator('.media-select')).toBeFocused();
    await page.keyboard.press('Delete');
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole('button', { name: /^Move to (Trash|Recycle Bin)$/ }),
    ).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    await expect(rows).toHaveCount(5);
    expect(await hostCalls(page, 'trash_result')).toHaveLength(1);
  });

  test('Move all dialog defaults to Cancel so Enter cancels, and Move to Trash confirms', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      pairs: true,
    });
    await showPane(page, 'media');
    await page.getByRole('tab', { name: /^Outputs/ }).click();

    const more = page.getByRole('button', { name: 'More output actions' });
    await more.click();
    await page.getByRole('menuitem', { name: /^Move all 4 to (Trash|Recycle Bin)…$/ }).click();

    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText(/^Move all 4 outputs to the (Trash|Recycle Bin)\?/);
    const buttons = dialog.getByRole('button');
    await expect(buttons).toHaveCount(2);
    await expect(buttons.nth(0)).toHaveText(/^Move to (Trash|Recycle Bin)$/);
    await expect(buttons.nth(1)).toHaveText('Cancel');
    await expect(buttons.nth(1)).toBeFocused();

    // Pressing Enter activates Cancel.
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    expect(await hostCalls(page, 'trash_all_results')).toHaveLength(0);

    // Opening again and clicking Move to Trash moves all 4.
    await more.click();
    await page.getByRole('menuitem', { name: /^Move all 4 to (Trash|Recycle Bin)…$/ }).click();
    await dialog.getByRole('button', { name: /^Move to (Trash|Recycle Bin)$/ }).click();
    await expect.poll(async () => (await hostCalls(page, 'trash_all_results')).length).toBe(1);
    await expect(
      page
        .locator('.status-bar')
        .getByRole('status')
        .filter({ hasText: /^Moved 4 outputs to the (Trash|Recycle Bin)\.$/ }),
    ).toBeVisible();
  });

  test('finished StatusBar More menu places Move to Trash last under a separator', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      pairs: true,
    });
    const bar = page.locator('.status-bar');
    await bar.getByRole('button', { name: 'More actions' }).click();
    const menu = bar.getByRole('menu', { name: 'More actions' });
    await expect(menu.getByRole('separator')).toBeVisible();
    const last = menu.getByRole('menuitem').last();
    await expect(last).toHaveText(/^Move to (Trash|Recycle Bin)\s*$/);
    await last.click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: /^Move to (Trash|Recycle Bin)$/ }).click();
    await expect(dialog).toHaveCount(0);
    await expect.poll(async () => (await hostCalls(page, 'trash_result')).length).toBe(1);
  });
});

test.describe('Outputs opener error layout (R5-01)', () => {
  test('Open failure places feedback below the selected row without hiding row controls or overflowing', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      pairs: true,
      openNoHandler: true,
    });
    await showPane(page, 'media');
    await page.getByRole('tab', { name: /^Outputs/ }).click();

    const list = page.getByRole('group', { name: 'Outputs' });
    const firstResult = list.locator('.media-row').nth(1);
    await firstResult.locator('.media-select').click();
    await expect(firstResult).toHaveClass(/selected/);

    await page.locator('.status-bar').getByRole('button', { name: 'Open', exact: true }).click();

    const feedback = list.locator('.row-opener-status');
    await expect(feedback).toBeVisible();
    const copyPath = feedback.getByRole('button', { name: 'Copy path' });
    await expect(copyPath).toBeVisible();

    const listOverflow = await list.evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }));
    expect(listOverflow.scrollWidth).toBeLessThanOrEqual(listOverflow.clientWidth);

    const listBox = (await list.boundingBox())!;
    const rowBox = (await firstResult.boundingBox())!;
    const selectBox = (await firstResult.locator('.media-select').boundingBox())!;
    const pickBox = (await firstResult.locator('.pick-box').boundingBox())!;
    const trashBox = (await firstResult.locator('.row-trash').boundingBox())!;
    const feedbackBox = (await feedback.boundingBox())!;
    const copyBox = (await copyPath.boundingBox())!;

    // Row content and controls stay intact and inside the Outputs list.
    expect(selectBox.width).toBeGreaterThan(80);
    expect(pickBox.x).toBeGreaterThanOrEqual(listBox.x);
    expect(pickBox.x + pickBox.width).toBeLessThanOrEqual(listBox.x + listBox.width + 1);
    expect(trashBox.x).toBeGreaterThanOrEqual(listBox.x);
    expect(trashBox.x + trashBox.width).toBeLessThanOrEqual(listBox.x + listBox.width + 1);

    // Feedback sits below the row and Copy path stays inside the list.
    expect(feedbackBox.y).toBeGreaterThanOrEqual(rowBox.y + rowBox.height - 1);
    expect(feedbackBox.x + feedbackBox.width).toBeLessThanOrEqual(listBox.x + listBox.width + 1);
    expect(copyBox.x).toBeGreaterThanOrEqual(listBox.x);
    expect(copyBox.x + copyBox.width).toBeLessThanOrEqual(listBox.x + listBox.width + 1);
  });
});
