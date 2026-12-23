import { expect, test, type Page } from '@playwright/test';
import { isCompactLayout, openApp, showPane } from './app';
import { hostCalls, type Scenario } from './fake-host';
import { qwenMac16 } from './fixtures';

// Edit › Mode: Change | Expand (Labs). The Mode row is the one entry; the composer has no Expand
// tool and the viewer no Expand bar; Expand runs the open photo only.

const scenario = (extra: Partial<Scenario> = {}, labs = true): Scenario => ({
  ...qwenMac16,
  installed: ['flux2_klein_4b_q4_0', 'flux2_klein_4b_expand', 'localsr_quick_x4_v1'],
  features: [...(qwenMac16.features ?? []), 'edit_mask', 'edit_references', 'edit_expand'],
  settings: { edit_model_id: 'flux2_klein_4b_q4_0', edit_max_dimension: 512, expand: labs },
  ...extra,
});

const modeRow = (page: Page) => page.getByRole('radiogroup', { name: 'Mode' });

test('Labs › Expand off: Edit has no Mode row and no Expand anywhere', async ({ page }) => {
  await openApp(page, scenario({}, false));
  await showPane(page, 'enhance');
  await expect(page.getByRole('radiogroup', { name: 'Task' })).toBeVisible();
  await expect(modeRow(page)).toHaveCount(0);
  await expect(page.getByText('Expand…')).toHaveCount(0);
  await expect(page.getByRole('region', { name: 'Edit prompt' })).toBeVisible();
});

test('the Mode row swaps What to change for the Expand section, and back', async ({ page }) => {
  await openApp(page, scenario());
  await showPane(page, 'enhance');
  await expect(modeRow(page)).toBeVisible();
  await expect(page.getByText('Expand…')).toHaveCount(0);
  await page.getByRole('textbox', { name: 'What to change' }).fill('Replace the background');
  await modeRow(page).getByRole('radio', { name: 'Expand' }).click();
  const section = page.getByRole('region', { name: 'Expand' });
  await expect(section).toBeVisible();
  await expect(page.getByRole('region', { name: 'Edit prompt' })).toHaveCount(0);
  await expect(section.getByRole('combobox', { name: 'Shape' })).toBeVisible();
  await expect(section.getByText('Paint mask…')).toHaveCount(0);
  await expect(page.locator('.recipe-bar')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Expand', exact: true }).last()).toBeDisabled();
  await expect(
    page.getByText('Set the new size first: drag an edge or choose a shape.').first(),
  ).toBeVisible();
  await modeRow(page).getByRole('radio', { name: 'Change' }).click();
  await expect(page.getByRole('textbox', { name: 'What to change' })).toHaveValue(
    'Replace the background',
  );
});

test('keyboard: arrows choose the Mode; Shape → width → height → prompt', async ({ page }) => {
  await openApp(page, scenario());
  await showPane(page, 'enhance');
  const change = modeRow(page).getByRole('radio', { name: 'Change' });
  const expand = modeRow(page).getByRole('radio', { name: 'Expand' });
  await expect(change).toHaveAttribute('tabindex', '0');
  await expect(expand).toHaveAttribute('tabindex', '-1');
  await change.focus();
  await page.keyboard.press('ArrowRight');
  await expect(expand).toBeFocused();
  await expect(expand).toHaveAttribute('aria-checked', 'true');
  const shape = page.getByRole('combobox', { name: 'Shape' });
  await shape.focus();
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('Width in pixels')).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('Height in pixels')).toBeFocused();
  // Clear is off while nothing is added, so the prompt is next.
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('What the new area should show (optional)')).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Shift+Tab');
  await expect(shape).toBeFocused();
});

test('a shape sets the frame on the viewer; Expand sends the open photo only', async ({ page }) => {
  await openApp(
    page,
    scenario({ photos: 3, settings: { ...scenario().settings, batch_mode: true } }),
  );
  await showPane(page, 'enhance');
  await modeRow(page).getByRole('radio', { name: 'Expand' }).click();
  const size = async () =>
    `${await page.getByLabel('Width in pixels').inputValue()}×${await page
      .getByLabel('Height in pixels')
      .inputValue()}`;
  const before = await size();
  await page.getByRole('combobox', { name: 'Shape' }).selectOption('1:1');
  await expect.poll(size).not.toBe(before);
  if (await isCompactLayout(page)) await showPane(page, 'preview');
  await expect(page.getByRole('slider', { name: 'Right edge' })).toBeVisible();
  await expect(page.getByRole('toolbar', { name: 'Expand' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Done' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /all 3/i })).toHaveCount(0);
  const start = page.locator('#action-start');
  await expect(start).toHaveText('Expand');
  await start.click();
  await expect.poll(async () => (await hostCalls(page, 'start_edit')).length).toBe(1);
  const [call] = await hostCalls(page, 'start_edit');
  const input = (call.args as { input: Record<string, unknown> }).input;
  expect(input.media_ids).toHaveLength(1);
  expect(input.expand).toBeTruthy();
  expect(input.prompt).toBe('');
});
