import { expect, test } from '@playwright/test';
import { openApp } from './app';
import { emit, hostCalls } from './fake-host';
import { withOutputs } from './fixtures';

test.describe('Save as', () => {
  test('orders Show in Finder/folder, Open, More (Save as…, Use as input) and shows/clears the saved-copy note', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      pairs: true,
      saveAs: { name: 'Cliffs at dusk.png' },
    });
    const bar = page.locator('.status-bar');
    const buttons = bar.locator('.status-actions > button, .status-actions > .more-menu > button');
    await expect(buttons).toHaveCount(5);
    await expect(buttons.nth(0)).toHaveText(/^Show in /);
    await expect(buttons.nth(1)).toHaveText('Open');
    await expect(buttons.nth(2)).toHaveAttribute('aria-label', 'More actions');

    await buttons.nth(2).click();
    const menuItems = bar.locator('.more-pop [role="menuitem"]');
    await expect(menuItems.nth(0)).toHaveText('Save as…');
    await expect(menuItems.nth(1)).toHaveText('Use as input');
    await menuItems.nth(0).click();
    expect(await hostCalls(page, 'save_result_as')).toHaveLength(1);
    const note = bar.getByRole('status').filter({ hasText: 'Saved a copy as Cliffs at dusk.png' });
    await expect(note).toBeVisible();
    await note.getByRole('button', { name: 'Show' }).click();
    expect(await hostCalls(page, 'reveal_saved_copy')).toHaveLength(1);
  });

  test('is absent for an image-sequence .frames result', async ({ page }) => {
    await openApp(page, {
      worker: 'ready',
      task: 'video',
      video: true,
      videoSelected: true,
      imageSequence: true,
      videoResults: [
        {
          id: 'seq-1',
          label: 'Real-ESRGAN ×4',
          fps: 24,
          duration: 12,
          sequence: true,
        },
      ],
    });
    const bar = page.locator('.status-bar');
    await expect(bar.getByRole('button', { name: 'Open folder' })).toBeVisible();
    await bar.getByRole('button', { name: 'More actions' }).click();
    await expect(bar.getByRole('menuitem', { name: 'Save as…' })).toHaveCount(0);
  });

  test('shows nothing when cancelled and reports failure inline with Details on demand', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      saveAs: null,
    });
    const bar = page.locator('.status-bar');
    await bar.getByRole('button', { name: 'More actions' }).click();
    await bar.getByRole('menuitem', { name: 'Save as…' }).click();
    expect(await hostCalls(page, 'save_result_as')).toHaveLength(1);
    await expect(bar.getByRole('status')).toHaveCount(0);

    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      saveAs: { fail: 'That is the result itself. Choose another name or folder.' },
    });
    const bar2 = page.locator('.status-bar');
    await bar2.getByRole('button', { name: 'More actions' }).click();
    await bar2.getByRole('menuitem', { name: 'Save as…' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    const alert = bar2.getByRole('alert');
    await expect(alert).toBeVisible();
    await expect(alert).toContainText('Could not save the copy');
    await expect(alert).toContainText('That is the result itself. Choose another name or folder.');
    await bar2.getByRole('button', { name: 'Details', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Could not save the copy' });
    await expect(dialog).toContainText('That is the result itself. Choose another name or folder.');
    await expect(dialog.getByRole('button', { name: 'Copy details' })).toBeVisible();
  });

  test('runs via the File menu event (Ctrl+Shift+S) and does nothing without a result', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: false,
      saveAs: { name: 'From menu.png' },
    });
    await emit(page, 'native-menu-action', 'file.save-result-as');
    expect(await hostCalls(page, 'save_result_as')).toHaveLength(0);

    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      finished: true,
      saveAs: { name: 'From menu.png' },
    });
    await emit(page, 'native-menu-action', 'file.save-result-as');
    expect(await hostCalls(page, 'save_result_as')).toHaveLength(1);
    await expect(
      page
        .locator('.status-bar')
        .getByRole('status')
        .filter({ hasText: 'Saved a copy as From menu.png' }),
    ).toBeVisible();
  });
});
