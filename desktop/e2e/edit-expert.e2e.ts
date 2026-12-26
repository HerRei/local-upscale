import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls, type Scenario } from './fake-host';

const CUDA_EDIT: Scenario = {
  devices: 'cuda',
  platform: 'Win32',
  photos: 1,
  task: 'edit',
  worker: 'ready',
  editRuntime: '/fixture/sd-cli',
  features: ['image_edit', 'edit_placement', 'edit_expert'],
  installed: ['flux2_klein_4b_q4_0', 'qwen_edit_2511_q3_k_s'],
  settings: { edit_model_id: 'flux2_klein_4b_q4_0', edit_max_dimension: 1024 },
};

const MAC_EDIT: Scenario = {
  devices: 'mac',
  platform: 'MacIntel',
  photos: 1,
  task: 'edit',
  worker: 'ready',
  editRuntime: '/fixture/sd-cli',
  features: ['image_edit', 'edit_placement', 'edit_expert'],
  installed: ['flux2_klein_4b_q4_0'],
  settings: { edit_model_id: 'flux2_klein_4b_q4_0', edit_max_dimension: 512 },
};

const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

const box = async (locator: Locator) => (await locator.boundingBox())!;

async function hasFocusRing(locator: Locator): Promise<boolean> {
  return locator.evaluate((element) => {
    const style = getComputedStyle(element);
    const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
    return element.matches(':focus-visible') && (outline || style.boxShadow !== 'none');
  });
}

async function openExpert(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: /^Advanced/ }).click();
  await page.locator('#edit-expert').click();
  await expect(page.locator('.expert-editor')).toBeVisible();
}

test.describe('Edit Expert settings', () => {
  test('offers 1024 px on a 12 GB CUDA card and keeps rows above Expert steady when it opens', async ({
    page,
  }) => {
    await openApp(page, CUDA_EDIT);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: /^Advanced/ }).click();

    await expect(page.locator('#edit-size')).toHaveValue('1024');
    await expect(page.locator('#edit-size option[value="1024"]')).toBeEnabled();

    await page.locator('#edit-expert').scrollIntoViewIfNeeded();
    const scrollTopBefore = await page
      .locator('.inspector-scroll')
      .evaluate((node) => node.scrollTop);
    const sizeTop = (await box(page.locator('#edit-size'))).y + scrollTopBefore;
    const deviceTop = (await box(page.locator('#device'))).y + scrollTopBefore;
    const memoryTop = (await box(page.locator('.hardware-card'))).y + scrollTopBefore;

    await page.locator('#edit-expert').click();
    await expect(page.locator('.expert-editor')).toBeVisible();

    const scrollTopAfter = await page
      .locator('.inspector-scroll')
      .evaluate((node) => node.scrollTop);
    expect(
      Math.abs((await box(page.locator('#edit-size'))).y + scrollTopAfter - sizeTop),
    ).toBeLessThan(0.5);
    expect(
      Math.abs((await box(page.locator('#device'))).y + scrollTopAfter - deviceTop),
    ).toBeLessThan(0.5);
    expect((await box(page.locator('.hardware-card'))).y + scrollTopAfter).toBeGreaterThan(
      memoryTop + 100,
    );

    const sizeLeft = (await box(page.locator('#edit-size'))).x;
    for (const id of ['#edit-text-encoder', '#edit-vae', '#edit-vram-limit']) {
      expect(Math.abs((await box(page.locator(id))).x - sizeLeft), id).toBeLessThanOrEqual(2);
    }
  });

  test('labels and cells fit cleanly at 880 x 640 with 125% interface scale and all tips wrap inside the column', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, {
      ...CUDA_EDIT,
      settings: { ...CUDA_EDIT.settings, interface_scale: 125 },
    });
    await openExpert(page);

    for (const id of ['#edit-text-encoder', '#edit-vae', '#edit-vram-limit']) {
      const control = page.locator(id);
      const row = control.locator('..');
      const label = row.locator('label, .field-label');
      const [scroll, client] = await label.evaluate((node) => [node.scrollWidth, node.clientWidth]);
      expect(scroll, id).toBeLessThanOrEqual(client);
      const labelBox = await box(label);
      const tipBox = await box(row.locator('.help-tip'));
      const controlBox = await box(control);
      expect(labelBox.x + labelBox.width, id).toBeLessThanOrEqual(controlBox.x + 0.5);
      expect(tipBox.x + tipBox.width, id).toBeLessThanOrEqual(controlBox.x + 0.5);
    }

    for (const id of ['#edit-text-encoder', '#edit-vae']) {
      const radios = page.locator(`${id} button[role="radio"]`);
      const radioCount = await radios.count();
      expect(radioCount).toBe(3);
      for (let index = 0; index < radioCount; index++) {
        const cell = radios.nth(index);
        const [scroll, client] = await cell.evaluate((node) => [
          node.scrollWidth,
          node.clientWidth,
        ]);
        expect(scroll, `${id} cell ${index}`).toBeLessThanOrEqual(client);
      }
    }

    const column = await box(page.locator('.inspector-scroll'));
    const tips = page.locator('.expert-editor .help-tip');
    const count = await tips.count();
    expect(count).toBe(6);
    for (let index = 0; index < count; index++) {
      const tip = tips.nth(index);
      await tip.scrollIntoViewIfNeeded();
      const target = await box(tip);
      expect(
        Math.min(target.width, target.height),
        await tip.getAttribute('aria-label'),
      ).toBeGreaterThanOrEqual(24);
      await tip.click();
      const tooltip = page.getByRole('tooltip').filter({ visible: true });
      await expect(tooltip).toHaveCount(1);
      const label = await tip.getAttribute('aria-label');
      const [scroll, client] = await tooltip.evaluate((node) => [
        node.scrollWidth,
        node.clientWidth,
      ]);
      expect(scroll, label).toBeLessThanOrEqual(client);
      const shown = await box(tooltip);
      expect(shown.x, label).toBeGreaterThanOrEqual(column.x);
      expect(shown.x + shown.width, label).toBeLessThanOrEqual(column.x + column.width);
      expect(shown.y, label).toBeGreaterThanOrEqual(0);
      expect(shown.y + shown.height, label).toBeLessThanOrEqual(640);
      await page.keyboard.press('Escape');
      await expect(page.locator('.expert-editor')).toBeVisible();
    }
  });

  test('saves Expert overrides, reflects them on the card summary and Model line, and resets all five', async ({
    page,
  }) => {
    await openApp(page, CUDA_EDIT);
    await openExpert(page);

    await page.locator('#edit-text-encoder').getByRole('radio', { name: 'CPU' }).click();
    await expect(page.locator('.plan-note')).toContainText('Expert settings');
    let saved = (await hostCalls(page, 'save_settings')).at(-1)?.args as {
      settings: Record<string, unknown>;
    };
    expect(saved.settings.edit_text_encoder).toBe('cpu');

    await page.locator('#edit-expert-done').click();
    await expect(page.locator('#edit-expert')).toBeFocused();
    await expect(page.locator('.expert-summary')).toHaveText('Text encoder on the CPU');
    await expect(page.locator('#edit-expert')).toHaveAttribute(
      'aria-label',
      'Expert: Text encoder on the CPU. Change',
    );

    await page.locator('#edit-expert').click();
    await page.locator('#edit-expert-reset').click();
    await expect(page.locator('.expert-editor')).toBeVisible();
    await expect(page.locator('#edit-expert-reset')).toBeDisabled();
    // The size word is in the Size row, so with nothing else to say the Model line has no note.
    await expect(page.locator('.edit-model-row')).not.toContainText('Expert settings');
    saved = (await hostCalls(page, 'save_settings')).at(-1)?.args as {
      settings: Record<string, unknown>;
    };
    expect(saved.settings).toMatchObject({
      edit_text_encoder: 'auto',
      edit_vae: 'auto',
      edit_vram_limit_mb: 0,
      edit_allow_any_size: false,
      edit_allow_over_minimum: false,
    });

    await page.locator('#edit-expert-done').click();
    await expect(page.locator('.expert-summary')).toHaveText('Automatic');
  });

  test('updates recommended sizes with GPU memory and sends Expert fields on Start', async ({
    page,
  }) => {
    await openApp(page, {
      ...CUDA_EDIT,
      settings: { edit_model_id: 'qwen_edit_2511_q3_k_s', edit_max_dimension: 512 },
    });
    await openExpert(page);

    await expect(page.locator('#edit-size option[value="768"]')).toBeDisabled();
    await expect(page.locator('#edit-size option[value="1024"]')).toBeDisabled();

    await page.locator('#edit-vram-limit').selectOption('11264');
    await expect(page.locator('#edit-size option[value="768"]')).toBeEnabled();
    await expect(page.locator('#edit-size option[value="1024"]')).toBeDisabled();

    await page.locator('#edit-any-size').check();
    await expect(page.locator('#edit-size option[value="1024"]')).toBeEnabled();
    await page.locator('#edit-size').selectOption('1024');
    await page.getByLabel('What to change', { exact: true }).fill('Brighten the sky');
    await page.getByRole('button', { name: 'Edit', exact: true }).click();

    await expect.poll(async () => (await hostCalls(page, 'start_edit')).length).toBe(1);
    const start = (await hostCalls(page, 'start_edit')).at(-1);
    expect((start?.args as { input: Record<string, unknown> }).input).toMatchObject({
      max_dimension: 1024,
      edit_allow_any_size: true,
      edit_vram_limit_mb: 11264,
    });
  });

  test('omits GPU memory and ticks on a Mac', async ({ page }) => {
    await openApp(page, MAC_EDIT);
    await openExpert(page);

    await expect(page.locator('#edit-text-encoder')).toBeVisible();
    await expect(page.locator('#edit-vae')).toBeVisible();
    await expect(page.locator('#edit-expert-reset')).toBeVisible();
    await expect(page.locator('#edit-expert-reset')).toBeDisabled();
    await expect(page.locator('#edit-vram-limit')).toHaveCount(0);
    await expect(page.locator('#edit-any-size')).toHaveCount(0);
    await expect(page.locator('#edit-over-minimum')).toHaveCount(0);
  });

  test('disables placements with CPU chosen and omits GPU memory for Mage-Flow on a PC', async ({
    page,
  }) => {
    await openApp(page, {
      ...CUDA_EDIT,
      installed: ['mage_flow_edit_turbo_q6_k'],
      settings: {
        edit_model_id: 'mage_flow_edit_turbo_q6_k',
        edit_max_dimension: 512,
        edit_text_encoder: 'gpu',
        edit_vae: 'gpu',
      },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: /^Advanced/ }).click();
    await expect(page.locator('.expert-summary')).toHaveText('Runs on the CPU');

    await page.locator('#edit-expert').click();
    await expect(page.locator('#edit-expert-done')).toBeFocused();

    for (const id of ['#edit-text-encoder', '#edit-vae']) {
      await expect(page.locator(id)).toHaveAttribute(
        'title',
        'Mage-Flow runs on the CPU on every computer.',
      );
      const radios = page.locator(`${id} button[role="radio"]`);
      await expect(radios).toHaveCount(3);
      for (let index = 0; index < 3; index++) {
        await expect(radios.nth(index)).toBeDisabled();
      }
      await expect(page.locator(id).getByRole('radio', { name: 'CPU' })).toHaveAttribute(
        'aria-checked',
        'true',
      );
    }
    await expect(page.locator('#edit-vram-limit')).toHaveCount(0);
    await expect(page.locator('#edit-any-size')).toBeVisible();
    await expect(page.locator('#edit-over-minimum')).toBeVisible();
  });

  test('shows a focus ring on the card, each cell, list, ticks, reset, and Done', async ({
    page,
    browserName,
  }) => {
    await openApp(page, {
      ...CUDA_EDIT,
      settings: { ...CUDA_EDIT.settings, edit_text_encoder: 'cpu' },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: /^Advanced/ }).click();

    // Tab from the preceding control (Run at low priority's ?) onto #edit-expert so :focus-visible triggers.
    await page.getByRole('button', { name: 'About Run at low priority' }).focus();
    await page.keyboard.press(tabKey(browserName));
    await expect(page.locator('#edit-expert')).toBeFocused();
    const missing: string[] = [];
    if (!(await hasFocusRing(page.locator('#edit-expert')))) missing.push('#edit-expert');

    await page.keyboard.press('Enter');
    await expect(page.locator('.expert-editor')).toBeVisible();
    const chosenTe = page.locator('#edit-text-encoder').getByRole('radio', { name: 'CPU' });
    await expect(chosenTe).toBeFocused();
    if (!(await hasFocusRing(chosenTe))) missing.push('#edit-text-encoder[cpu]');

    // Arrow keys move and choose across all three cells in each radiogroup.
    for (const [groupId, firstKey] of [
      ['#edit-text-encoder', 'ArrowRight'],
      ['#edit-vae', 'ArrowRight'],
    ] as const) {
      const group = page.locator(groupId);
      const active = group.locator('button[role="radio"][aria-checked="true"]');
      await active.focus();
      for (let step = 0; step < 3; step++) {
        await page.keyboard.press(firstKey);
        const focused = group.locator('button[role="radio"]:focus');
        await expect(focused).toHaveCount(1);
        if (!(await hasFocusRing(focused))) missing.push(`${groupId}[${step}]`);
      }
    }

    const targets = [
      '#edit-expert-done',
      '#edit-vram-limit',
      '#edit-any-size',
      '#edit-over-minimum',
      '#edit-expert-reset',
    ];
    await page.locator('.expert-editor .help-tip').first().focus();
    const seen = new Set<string>();
    for (let step = 0; step < 20 && seen.size < targets.length; step++) {
      await page.keyboard.press(tabKey(browserName));
      const hit = await page.evaluate(
        (ids) =>
          ids.find((selector) => document.querySelector(selector) === document.activeElement),
        targets,
      );
      if (hit) {
        seen.add(hit);
        if (!(await hasFocusRing(page.locator(hit)))) missing.push(hit);
      }
    }
    expect([...seen].sort()).toEqual([...targets].sort());
    expect(missing).toEqual([]);

    await page.keyboard.press('Escape');
    await expect(page.locator('.expert-editor')).toHaveCount(0);
    await expect(page.locator('#edit-expert')).toBeFocused();
  });
});

test.describe('Edit memory notes', () => {
  test('shows Larger than this GPU in the panel and library on a 4 GB card with larger models allowed', async ({
    page,
  }) => {
    await openApp(page, {
      ...CUDA_EDIT,
      memoryGb: 4,
      installed: ['flux2_klein_4b_q4_0', 'qwen_edit_2511_q2_k'],
      settings: {
        edit_model_id: 'qwen_edit_2511_q2_k',
        edit_max_dimension: 512,
        edit_allow_over_minimum: true,
      },
    });
    await showPane(page, 'enhance');
    await expect(page.locator('.plan-note')).toHaveText('Larger than this GPU · Expert settings');
    await expect(page.getByRole('button', { name: 'Size, Compact · Q2_K' })).toBeVisible();
    await expect(page.locator('.panel-foot [role="status"]')).toHaveText(
      'Larger than this GPU: needs 8 GB of GPU memory, the card has 4 GB. The edit may be very slow or run out of memory.',
    );

    await page.getByRole('button', { name: /^Advanced/ }).click();
    await expect(page.locator('#edit-size option[value="512"]')).toHaveText(
      '512 px · longest edge',
    );
    await expect(page.locator('#edit-size option[value="768"]')).toHaveText(
      '768 px · needs more GPU memory',
    );
    await expect(page.locator('#edit-size option[value="1024"]')).toHaveText(
      '1024 px · needs more system memory',
    );
    await expect(page.locator('.advanced-controls .inline-warning')).toHaveCount(0);

    await page.getByRole('button', { name: /^Edit model,/ }).click();
    await page
      .getByRole('group', { name: 'Edit model options' })
      .getByRole('button', { name: /^All \d+ models…$/ })
      .click();
    const library = page.getByRole('dialog', { name: 'Model library' });
    await expect(library).toBeVisible();
    await expect(library.locator('.detail .fit')).toHaveText(
      'Larger than this GPU · needs 8 GB of GPU memory, the card has 4 GB',
    );
    const quantisations = library.getByRole('list', { name: 'Sizes of this model' });
    await expect(quantisations.getByRole('button', { name: /Q2_K,/ })).toContainText(
      'Larger than this GPU',
    );
    await expect(quantisations.getByRole('button', { name: /Q4_K_M,/ })).toContainText('Too heavy');
  });

  test('marks Mage-Flow 768 and 1024 px by system memory and shows the Start note when Any edit size is on', async ({
    page,
  }) => {
    await openApp(page, {
      ...CUDA_EDIT,
      memoryGb: 4,
      installed: ['mage_flow_edit_turbo_q6_k'],
      settings: {
        edit_model_id: 'mage_flow_edit_turbo_q6_k',
        edit_max_dimension: 1024,
        edit_allow_any_size: true,
      },
    });
    await showPane(page, 'enhance');
    await expect(page.locator('.plan-note')).toHaveText('High detail · Expert settings');
    await expect(page.locator('.panel-foot [role="status"]')).toHaveText(
      '1024 px needs about 14 GB of system memory; this computer has 16 GB. The edit may be very slow or run out of memory.',
    );

    await page.getByRole('button', { name: /^Advanced/ }).click();
    await expect(page.locator('#edit-size option[value="512"]')).toHaveText(
      '512 px · longest edge',
    );
    await expect(page.locator('#edit-size option[value="768"]')).toHaveText('768 px · may not fit');
    await expect(page.locator('#edit-size option[value="1024"]')).toHaveText(
      '1024 px · may not fit',
    );
  });

  test('case 5 note', async ({ page }) => {
    await openApp(page, {
      ...CUDA_EDIT,
      memoryGb: 4,
      systemRamGb: 32,
      installed: ['flux2_klein_4b_q4_0'],
      settings: {
        edit_model_id: 'flux2_klein_4b_q4_0',
        edit_max_dimension: 1024,
        edit_allow_any_size: true,
      },
    });
    await showPane(page, 'enhance');
    await expect(page.locator('.panel-foot [role="status"]')).toHaveText(
      '1024 px is above the 512 px LocalSR recommends here. The edit may be very slow or run out of memory.',
    );
  });
});
