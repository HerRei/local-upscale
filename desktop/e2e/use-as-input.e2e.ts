import { expect, test } from '@playwright/test';
import { openApp } from './app';
import { hostCalls } from './fake-host';
import { withOutputs } from './fixtures';

test.describe('Use as input', () => {
  test('adds the shown result to Inputs, selects it, and does not add it twice', async ({
    page,
  }) => {
    await openApp(page, { ...withOutputs, worker: 'ready', finished: true, pairs: true });
    const more = page.getByRole('button', { name: 'More actions' });
    await more.click();
    const use = page.getByRole('menuitem', { name: 'Use as input' });
    await expect(use).toHaveAttribute(
      'title',
      'Add this result to Inputs so it can be processed again',
    );
    await page.keyboard.press('Escape');
    const tabs = page.getByRole('tablist', { name: 'Media' });
    await tabs.getByRole('tab', { name: /^Outputs/ }).click();
    await page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ }).click();
    await more.click();
    await use.click();
    await expect(tabs.getByRole('tab', { name: /^Inputs/ })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    const added = page.getByRole('button', { name: /^alpine-lake-1-span\.png/ });
    await expect(added).toHaveAttribute('aria-current', 'true');
    await expect(page.getByRole('button', { name: /^Alpine lake 1\.jpg/ })).not.toHaveAttribute(
      'aria-current',
      'true',
    );
    // The new input has no result yet, so More is gone until a result is shown again.
    await expect(more).toHaveCount(0);
    await tabs.getByRole('tab', { name: /^Outputs/ }).click();
    await page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ }).click();
    await more.click();
    await use.click();
    await expect(page.getByRole('button', { name: /^alpine-lake-1-span\.png/ })).toHaveCount(1);
    expect(await hostCalls(page, 'use_result_as_input')).toHaveLength(2);
  });
});

test('beside mode follows the result used as the next input', async ({ page }) => {
  await openApp(page, {
    ...withOutputs,
    worker: 'ready',
    finished: true,
    pairs: true,
    settings: { ...withOutputs.settings, output_location: 'beside' },
  });
  const tabs = page.getByRole('tablist', { name: 'Media' });
  await tabs.getByRole('tab', { name: /^Outputs/ }).click();
  await page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ }).click();
  await page.getByRole('button', { name: 'More actions' }).click();
  await page.getByRole('menuitem', { name: 'Use as input' }).click();
  const call = (await hostCalls(page, 'use_result_as_input'))[0].args as { path: string };
  const folder = call.path.slice(0, call.path.lastIndexOf('/'));
  await expect(page.locator('.foot-output')).toHaveAttribute(
    'title',
    `Saved next to the original, in ${folder}`,
  );
});
