import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls } from './fake-host';
import { kandinsky } from './fixtures';

const recipe = {
  id: 'r1',
  name: 'Phone photos',
  task: 'upscale',
  model_id: 'span_photo_x4',
  output_scale: 4,
  tile_size: 512,
  halo: 32,
  precision: 'fp32',
  safe_memory: true,
};

test('recipes menu shows plan-line subtitle without delete buttons, applies, and offers Browse recipes…', async ({
  page,
}) => {
  await openApp(page, { devices: 'mac', photos: 1, recipes: [recipe] });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Recipes' }).click();

  const row = page.getByRole('button', { name: /^Phone photos/ });
  await expect(row).toBeVisible();
  await expect(row).toContainText('Upscale 4×');
  await expect(page.getByRole('button', { name: /^Delete / })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Browse recipes…' })).toBeVisible();

  await row.click();
  await expect.poll(async () => (await hostCalls(page, 'save_settings')).length).toBeGreaterThan(0);
  await expect(page.getByRole('group', { name: 'Recipes' })).toHaveCount(0);
});

test('a recipe brings its creativity back and loses its tick at another stop', async ({ page }) => {
  const lively = {
    id: 'k1',
    name: 'Lively',
    task: 'upscale',
    model_id: 'kandinsky_imagesr_2_q8',
    output_scale: 4,
    tile_size: 512,
    halo: 32,
    precision: 'fp16',
    safe_memory: false,
    quality: 'custom',
    stages: [{ kind: 'upscale', model_id: 'kandinsky_imagesr_2_q8', params: { creativity: 8 } }],
  };
  await openApp(page, {
    ...kandinsky,
    installed: [...(kandinsky.installed ?? []), 'kandinsky_imagesr_2_q8'],
    recipes: [lively],
  });
  await showPane(page, 'enhance');
  const note = page.getByRole('button', { name: 'Not now' });
  if (await note.isVisible()) await note.click();
  const group = page.getByRole('radiogroup', { name: 'Creativity' });
  await expect(group.getByRole('radio', { name: 'Balanced' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await page.getByRole('button', { name: 'Recipes' }).click();
  const row = page.getByRole('button', { name: /^Lively/ });
  await expect(row).toContainText('Upscale 4× (Creative)');
  await row.click();
  await expect(group.getByRole('radio', { name: 'Creative' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', 'Upscale 4× (Creative)');
  await page.getByRole('button', { name: 'Recipes' }).click();
  await expect(page.getByRole('button', { name: /^Lively/ })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  await page.keyboard.press('Escape');
  await group.getByRole('radio', { name: 'Faithful' }).click();
  await page.getByRole('button', { name: 'Recipes' }).click();
  await expect(page.getByRole('button', { name: /^Lively/ })).toHaveAttribute(
    'aria-pressed',
    'false',
  );
});

test('opening Recipes keeps the Size row at the same y and offers Save inside the menu', async ({
  page,
}) => {
  await openApp(page, { devices: 'mac', photos: 1, recipes: [recipe] });
  await showPane(page, 'enhance');
  const note = page.getByRole('button', { name: 'Not now' });
  if (await note.isVisible()) await note.click();

  const size = page.getByRole('radiogroup', { name: 'Size' });
  const before = (await size.boundingBox())!;
  await expect(page.locator('.recipe-save-line')).toHaveCount(0);

  await page.getByRole('button', { name: 'Recipes' }).click();
  const menu = page.getByRole('group', { name: 'Recipes' });
  await expect(menu).toBeVisible();
  await expect(menu.getByRole('button', { name: 'Save current as recipe…' })).toBeVisible();

  const after = (await size.boundingBox())!;
  expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(0.5);
});
