import { expect, test } from '@playwright/test';
import { openApp } from './app';
import { emit, hostCalls } from './fake-host';

test('skip hides the offered version', async ({ page }) => {
  await openApp(page, { update: '0.5.0' });
  const notice = page.getByRole('status').filter({ hasText: 'LocalSR 0.5.0 is available' });
  await expect(notice).toBeVisible();
  await notice.getByRole('button', { name: 'Skip this version' }).click();
  await expect(notice).toBeHidden();
  expect(await hostCalls(page, 'skip_update')).toHaveLength(1);
});

test('report previews diagnostics and opens the prefilled issue', async ({ page }) => {
  await openApp(page, {
    diagnosticSummary: JSON.stringify({ platform: 'linux', file: '/home/alice/photo.jpg' }),
  });
  await emit(page, 'native-menu-action', 'help.report-problem');
  const dialog = page.getByRole('dialog', { name: 'Report a problem' });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel('What happened?').fill('It stopped');
  await dialog.getByText('Preview diagnostics').click();
  await expect(dialog.locator('textarea[readonly]')).not.toContainText('alice');
  await dialog.getByRole('button', { name: 'Open GitHub issue' }).click();
  await expect.poll(async () => (await hostCalls(page, 'open_bug_report')).length).toBe(1);
  const calls = await hostCalls(page, 'open_bug_report');
  const url = new URL((calls[0].args as { url: string }).url);
  expect(url.searchParams.get('what-happened')).toBe('It stopped');
  expect(url.searchParams.get('hardware')).not.toContain('alice');
});

test('the diagnostics view opens the report dialog', async ({ page }) => {
  await openApp(page, {});
  await emit(page, 'native-menu-action', 'view.performance');
  await page
    .getByRole('dialog', { name: 'Performance & Diagnostics' })
    .getByRole('button', { name: 'Report a Problem…' })
    .click();
  await expect(page.getByRole('dialog', { name: 'Report a problem' })).toBeVisible();
  await expect(page.getByRole('dialog', { name: 'Performance & Diagnostics' })).toHaveCount(0);
});

test('report dialog supports full keyboard Tab navigation collapsed and expanded', async ({
  page,
}) => {
  await openApp(page, {
    diagnosticSummary: JSON.stringify({ platform: 'linux', file: '/home/alice/photo.jpg' }),
  });
  await emit(page, 'native-menu-action', 'help.report-problem');
  const dialog = page.getByRole('dialog', { name: 'Report a problem' });
  await expect(dialog).toBeVisible();

  const happened = dialog.getByLabel('What happened?');
  const includeDiagnostics = dialog.getByRole('checkbox', { name: 'Include diagnostics' });
  const summary = dialog.locator('summary');
  const details = dialog.locator('details');
  const diagnostics = dialog.getByRole('textbox', { name: 'Preview diagnostics' });
  const cancel = dialog.getByRole('button', { name: 'Cancel' });
  const openIssue = dialog.getByRole('button', { name: 'Open GitHub issue' });

  await expect(openIssue).toBeEnabled();
  await expect(details).toHaveJSProperty('open', false);
  await expect(dialog).toBeFocused();

  // Forward Tab through the collapsed disclosure reaches Cancel, Open Issue, and wraps.
  await page.keyboard.press('Tab');
  await expect(happened).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(includeDiagnostics).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(summary).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(cancel).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(openIssue).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(happened).toBeFocused();

  // Reverse wrap from first control goes to the last control.
  await page.keyboard.press('Shift+Tab');
  await expect(openIssue).toBeFocused();

  // Expand the disclosure via keyboard and visit the labelled diagnostics textarea.
  await page.keyboard.press('Shift+Tab');
  await expect(cancel).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(summary).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(details).toHaveJSProperty('open', true);
  await expect(diagnostics).toBeVisible();

  await page.keyboard.press('Tab');
  await expect(diagnostics).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(cancel).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(openIssue).toBeFocused();

  // Reverse through all expanded controls and wrap back to the last control.
  await page.keyboard.press('Shift+Tab');
  await expect(cancel).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(diagnostics).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(summary).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(includeDiagnostics).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(happened).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(openIssue).toBeFocused();
});
