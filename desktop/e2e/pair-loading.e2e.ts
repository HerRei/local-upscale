import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { releasePair } from './fake-host';
import { withOutputs } from './fixtures';

const shots = process.env.SHOTS_DIR;

test.describe('showing a result from the Outputs list', () => {
  test('keeps the picture with a loading note while the host prepares the pair, then splits', async ({
    page,
  }, info) => {
    await openApp(page, { ...withOutputs, worker: 'ready', pairs: true, holdPair: true });
    await showPane(page, 'media');
    await page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    await page.getByRole('button', { name: /^Show Original\b.*Alpine lake 1\.jpg$/ }).click();
    const views = page.getByRole('radiogroup', { name: 'Comparison view' });
    for (const label of ['Original', 'Split', 'Result']) {
      await expect(views.getByRole('radio', { name: label })).toBeDisabled();
    }
    await page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ }).click();
    await expect(page.getByText('Loading SPAN ×4…')).toBeVisible();
    await expect(page.getByRole('slider', { name: 'Before and after comparison' })).toHaveCount(0);
    for (const label of ['Original', 'Split', 'Result']) {
      const radio = views.getByRole('radio', { name: label });
      await expect(radio).toBeDisabled();
      await expect(radio).toHaveAttribute('title', 'Loading the result…');
    }
    await expect(page.locator('.side-placeholder')).toHaveCount(0);
    if (shots) await page.screenshot({ path: `${shots}/loading-${info.project.name}.png` });
    await releasePair(page);
    await expect(views).toBeVisible({ timeout: 5000 });
    await expect(views.getByRole('radio')).toHaveText(['Original', 'Split', 'Result']);
    await expect(views.getByRole('radio', { name: 'Split' })).toBeEnabled({ timeout: 5000 });
    await expect(page.getByText('Loading SPAN ×4…')).toHaveCount(0);
    if (shots) await page.screenshot({ path: `${shots}/result-${info.project.name}.png` });
  });
});
