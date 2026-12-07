import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { ready } from './fixtures';

// The well clips a zoomed picture. A clipping box can still be scrolled (focus on a control
// inside it that is out of view, scrollIntoView), which would move the picture away from
// where pan says it is, so the sharp crops and the pan limits would be off from then on.
test('a zoomed picture stays where pan puts it when something inside the well is scrolled to', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, {
    ...ready,
    photos: 1,
    pairs: true,
    finished: true,
    features: ['image_multi_fix', 'compare_regions', 'preview_regions'],
    outputs: { 1: [{ id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 9 }] },
  });
  await showPane(page, 'preview');
  await expect(page.locator('.result-image')).toBeVisible();
  const plus = page.getByRole('button', { name: 'Zoom in' });
  for (let i = 0; i < 3; i++) await plus.click({ force: true });
  const stage = page.locator('.image-stage').first();
  const before = await stage.boundingBox();
  await plus.evaluate((button) => button.scrollIntoView({ block: 'center', inline: 'center' }));
  await page.locator('.canvas-well').evaluate((well) => well.scrollTo(125, 155));
  await page.waitForTimeout(100);
  const well = await page
    .locator('.canvas-well')
    .evaluate((element) => [element.scrollLeft, element.scrollTop]);
  expect(well).toEqual([0, 0]);
  expect(await stage.boundingBox()).toEqual(before);
});
