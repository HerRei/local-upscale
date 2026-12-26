import { expect, test, type Page } from '@playwright/test';
import { contentButton, openApp, showPane } from './app';
import { hostCalls, type Scenario } from './fake-host';
import { ready } from './fixtures';

const fix = (page: Page, name: string) =>
  page
    .getByRole('group', { name: /^(Clean up|Detail & look|Clean up & detail)$/ })
    .getByRole('checkbox', { name, exact: true });

const scenario: Scenario = {
  ...ready,
  installed: ['span_photo_x4'],
};

test.describe('Size decides', () => {
  test('photo switches between 4×, Same size (with and without fixes) and back', async ({
    page,
  }) => {
    await openApp(page, scenario);
    await showPane(page, 'enhance');

    await fix(page, 'Noise').click();
    await fix(page, 'Blur').click();
    await page.getByRole('radio', { name: 'Same size' }).click();

    const content = contentButton(page);
    await expect(content).toBeVisible();
    await expect(content).toBeDisabled();
    await expect(content).toHaveAccessibleName(/^Content, Photo/);
    await expect(content).toHaveAttribute(
      'title',
      'Content chooses the upscaler. Nothing is enlarged at Same size.',
    );
    await expect(page.locator('.field-value')).toHaveText('1600 × 1067');
    await page.locator('.foot-plan').click();
    const stages = page.getByRole('list', { name: 'Stages' });
    await expect(stages).not.toContainText('Upscale');
    await page.keyboard.press('Escape');

    // Noise + Blur aren't installed in `scenario`, so the primary button downloads then restores.
    const start = page.locator('.status-actions button.primary.start');
    await expect(start).toHaveText(/^Restore$|then restore$/);

    // Click Start (with installed models in a fresh scenario) to check start_jobs payload.
    await openApp(page, {
      ...ready,
      installed: [
        'span_photo_x4',
        'denoise_realplksr_1x',
        'nafnet_gopro_deblur',
        'nafnet_sidd_width64',
      ],
    });
    await showPane(page, 'enhance');
    await fix(page, 'Noise').click();
    await fix(page, 'Blur').click();
    await page.getByRole('radio', { name: 'Same size' }).click();
    await expect(page.getByRole('button', { name: 'Restore' })).toBeVisible();
    await page.getByRole('button', { name: 'Restore' }).click();
    await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
    const { input } = (await hostCalls(page, 'start_jobs'))[0].args as {
      input: { task: string; output_scale: number; fix_stages: { fix: string }[] };
    };
    expect(input.task).toBe('denoise');
    expect(input.output_scale).toBe(1);
    expect(input.fix_stages.map((s) => s.fix)).toEqual(['noise', 'blur']);

    // Click 4×: Upscale row and enabled Content come back, result is 6400 × 4268, both fixes stay on.
    await showPane(page, 'enhance');
    await page.getByRole('radio', { name: '4×' }).click();
    await expect(content).toBeVisible();
    await expect(content).toBeEnabled();
    await content.click();
    const contentMenu = page.getByRole('menu', { name: 'Content' });
    for (const label of ['Photo', 'Illustration']) {
      await expect(
        contentMenu.getByRole('menuitemradio', { name: new RegExp(`^${label}`) }),
      ).toHaveCount(1);
    }
    await page.keyboard.press('Escape');
    await expect(contentMenu).toHaveCount(0);
    await expect(page.locator('.field-value')).toHaveText('1600 × 1067 → 6400 × 4268');
    await expect(fix(page, 'Noise')).toBeChecked();
    await expect(fix(page, 'Blur')).toBeChecked();
    await page.locator('.foot-plan').click();
    await expect(stages).toContainText('Upscale 4×');
    await page.keyboard.press('Escape');

    // Same size, untick both: photo line shows and Start is disabled.
    await page.getByRole('radio', { name: 'Same size' }).click();
    await fix(page, 'Noise').click();
    await fix(page, 'Blur').click();
    await expect(
      page.getByText('Nothing to run. Pick what to fix, or choose a larger size.'),
    ).toBeVisible();
    await expect(page.getByRole('button', { name: 'Restore' })).toBeDisabled();
  });

  test('Best and Quick switch fix models and download sizes at Same size', async ({ page }) => {
    await openApp(page, scenario);
    await showPane(page, 'enhance');
    await fix(page, 'Noise').click();
    await page.getByRole('radio', { name: 'Same size' }).click();

    const quick = page.getByRole('radio', { name: /^Quick/ });
    const best = page.getByRole('radio', { name: /^Best/ });
    const stages = page.getByRole('list', { name: 'Stages' });
    await expect(quick).toHaveAttribute('title', /30 MB download/);
    await expect(best).toHaveAttribute('title', /72 MB download/);
    await page.locator('.foot-plan').click();
    await expect(stages).toContainText('RealPLKSR Denoise');
    await page.keyboard.press('Escape');

    await best.click();
    await page.locator('.foot-plan').click();
    await expect(stages).toContainText('SCUNet Color');
    await page.keyboard.press('Escape');

    await quick.click();
    await page.locator('.foot-plan').click();
    await expect(stages).toContainText('RealPLKSR Denoise');
  });

  test('Size is one radiogroup and arrow keys move focus and selection', async ({ page }) => {
    await openApp(page, scenario);
    await showPane(page, 'enhance');

    const sizeGroup = page.getByRole('radiogroup', { name: 'Size' });
    const radios = sizeGroup.getByRole('radio');
    await expect(radios).toHaveCount(5);

    const fourX = sizeGroup.getByRole('radio', { name: '4×' });
    await fourX.focus();
    await expect(fourX).toHaveAttribute('aria-checked', 'true');

    await page.keyboard.press('ArrowLeft');
    const threeX = sizeGroup.getByRole('radio', { name: '3×' });
    await expect(threeX).toBeFocused();
    await expect(threeX).toHaveAttribute('aria-checked', 'true');

    await page.keyboard.press('ArrowRight');
    await expect(fourX).toBeFocused();
    await expect(fourX).toHaveAttribute('aria-checked', 'true');

    // Custom is the fifth segment: reaching it by key opens its popover on the number.
    await page.keyboard.press('ArrowRight');
    const customSegment = sizeGroup.getByRole('radio', { name: 'Custom' });
    await expect(customSegment).toHaveAttribute('aria-checked', 'true');
    await expect(page.getByRole('textbox', { name: 'Long edge' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(customSegment).toBeFocused();

    await page.keyboard.press('ArrowRight');
    const sameSize = sizeGroup.getByRole('radio', { name: 'Same size' });
    await expect(sameSize).toBeFocused();
    await expect(sameSize).toHaveAttribute('aria-checked', 'true');
  });
});

const custom = (page: Page) => page.getByRole('radio', { name: 'Custom' });
const sizeBox = (page: Page) => page.getByRole('group', { name: 'Size', exact: true });

test('Custom: the plan line reads Upscale ×3.2 to 5120 × 3414 px', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await custom(page).click();
  await expect(page.getByRole('textbox', { name: 'Long edge' })).toBeFocused();
  await expect(page.getByRole('textbox', { name: 'Long edge' })).toHaveValue('6400');
  await page.getByRole('textbox', { name: 'Long edge' }).fill('5120');
  await page.keyboard.press('Enter');
  await expect(page.locator('.foot-plan')).toHaveAttribute(
    'title',
    'Upscale ×3.2 to 5120 × 3414 px',
  );
  await expect(sizeBox(page).getByRole('status')).toHaveText('5120 × 3414 px · ×3.2');
  await expect(page.locator('.field-value')).toHaveText('1600 × 1067 → 5120 × 3414');
  await page.keyboard.press('Escape');
  await expect(custom(page)).toHaveAttribute('aria-checked', 'true');
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { target_size: unknown; output_scale: number };
  };
  expect(saved.settings.target_size).toEqual({ kind: 'long_edge', pixels: 5120 });
  // A factor takes the size off again.
  await page.getByRole('radio', { name: '3×' }).click();
  await expect(page.locator('.field-value')).toHaveText('1600 × 1067 → 4800 × 3201');
  await expect(custom(page)).toHaveAttribute('aria-checked', 'false');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', 'Upscale 3×');
});

test('Custom: a print size writes the PPI and the Start input carries the box', async ({
  page,
}) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await custom(page).click();
  await page.getByRole('combobox', { name: 'Kind of size' }).selectOption('print');
  await expect(page.getByRole('textbox', { name: 'Width' })).toHaveValue('20');
  await expect(page.getByRole('textbox', { name: 'Height' })).toHaveValue('30');
  await expect(sizeBox(page).getByRole('status')).toHaveText('3542 × 2362 px · ×2.21');
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { target_size: unknown };
  };
  expect(saved.settings.target_size).toEqual({
    kind: 'print',
    width: 20,
    height: 30,
    unit: 'cm',
    ppi: 300,
  });
});

for (const scale of [100, 125]) {
  test(`Custom: the popover is inside the window and five segments fit at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(page, { ...ready, settings: { ...ready.settings, interface_scale: scale } });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const group = page.getByRole('radiogroup', { name: 'Size' });
    const column = (await page.locator('.inspector-scroll').boundingBox())!;
    const row = (await group.boundingBox())!;
    expect(row.x + row.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    const cut = await group
      .getByRole('radio')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    expect(await group.getByRole('radio').count()).toBe(5);
    await custom(page).click();
    for (const kind of ['long_edge', 'print']) {
      await page.getByRole('combobox', { name: 'Kind of size' }).selectOption(kind);
      const pop = (await page.locator('.pop').boundingBox())!;
      const view = page.viewportSize()!;
      expect(pop.x).toBeGreaterThanOrEqual(0);
      expect(pop.y).toBeGreaterThanOrEqual(0);
      expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
      expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
      const inner = await page
        .locator('.pop input, .pop select, .pop .size-status')
        .evaluateAll(
          (els) =>
            els.filter((el) => el.scrollWidth > el.clientWidth + 1 && el.tagName !== 'P').length,
        );
      expect(inner).toBe(0);
      const fields = page.locator('.pop .size-fields');
      const fieldsBox = (await fields.boundingBox())!;
      expect(fieldsBox.x + fieldsBox.width).toBeLessThanOrEqual(pop.x + pop.width + 0.5);
    }
  });
}
