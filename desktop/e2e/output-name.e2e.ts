import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { qwenMac16 } from './fixtures';

async function openOutputSheet(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  const trigger = page.locator('.foot-output');
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click();
  }
  await expect(page.getByRole('group', { name: 'Output' })).toBeVisible();
}

test.describe('Output file name pattern', () => {
  test('shows the host example, keeps the Output sheet open on Change…, inserts parts, refuses invalid patterns, and resets on Automatic', async ({
    page,
  }) => {
    await openApp(page, { photos: 1 });
    await openOutputSheet(page);

    const sheet = page.getByRole('group', { name: 'Output' });
    const rowButton = sheet.getByRole('button', { name: /Name: .*upscaled_4x\.png\. Change/ });
    await expect(rowButton).toBeVisible();

    await rowButton.click();
    await expect(sheet).toBeVisible();

    const input = sheet.getByLabel('Name pattern');
    await expect(input).toBeFocused();
    await expect(input).toHaveValue('{name}_{task}_{scale}');
    await expect(sheet.locator('.name-example > span')).toContainText('_upscaled_4x.png');

    // Part button adds its braces and updates the example immediately.
    await sheet.getByRole('button', { name: 'Date' }).click();
    await expect(input).toHaveValue('{name}_{task}_{scale}_{date}');
    await expect(sheet.locator('.name-example > span')).toContainText(/_\d{4}-\d{2}-\d{2}\.png$/);

    // Refused pattern shows the host reason and sets aria-invalid.
    await input.fill('{name}/bad');
    await expect(input).toHaveAttribute('aria-invalid', 'true');
    await expect(sheet.locator('.name-example > span')).toHaveText("A file name can't contain /");

    // Automatic clears the pattern and restores the automatic example.
    await sheet.getByRole('button', { name: 'Automatic' }).click();
    await expect(input).toHaveValue('');
    await expect(sheet.locator('.name-example > span')).toContainText('_upscaled_4x.png');

    // Done closes the editor while keeping the Output sheet open.
    await sheet.getByRole('button', { name: 'Done' }).click();
    await expect(sheet).toBeVisible();
    await expect(
      sheet.getByRole('button', { name: /Name: .*_upscaled_4x\.png\. Change/ }),
    ).toBeVisible();
  });

  test('renders and edits the Name row in Edit Advanced', async ({ page }) => {
    await openApp(page, {
      ...qwenMac16,
      photos: 1,
      settings: { task: 'edit', edit_seed: 42 },
    });
    await showPane(page, 'enhance');

    await page.getByRole('button', { name: /Advanced/ }).click();
    const advanced = page.locator('.advanced-controls');
    const rowButton = advanced.getByRole('button', {
      name: /Name: .*_localsr_edit_….png\. Change/,
    });
    await expect(rowButton).toBeVisible();

    await rowButton.click();
    const input = advanced.getByLabel('Name pattern');
    await expect(input).toBeFocused();
    await advanced
      .getByRole('group', { name: 'Parts' })
      .getByRole('button', { name: 'Seed', exact: true })
      .click();
    await expect(input).toHaveValue('{name}_{task}_{scale}_{seed}');
    await expect(advanced.locator('.name-example > span')).toContainText('_edit_42.png');

    await advanced.getByRole('button', { name: 'Done' }).click();
    await expect(advanced.locator('.name-mode')).toHaveText('Custom');
  });
});
