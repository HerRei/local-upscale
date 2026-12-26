import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { answer, dropFilesAt, emit, hostCalls, type Scenario } from './fake-host';
import { qwenMac16 } from './fixtures';

const maskScenario: Scenario = {
  ...qwenMac16,
  features: [...(qwenMac16.features ?? []), 'edit_mask'],
};

const composerScenario: Scenario = {
  ...qwenMac16,
  memoryGb: 36,
  installed: ['qwen_edit_2511_q2_k', 'qwen_edit_2511_lightning_4step', 'mage_flow_edit_turbo_q6_k'],
  features: [...(qwenMac16.features ?? []), 'edit_mask', 'edit_references'],
  editReferences: {
    picked: ['/fixture/refs/Evening sky.jpg'],
  },
};

const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

async function paintOnWell(page: Page): Promise<void> {
  const well = page.locator('.canvas-well');
  const box = (await well.boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.35, box.y + box.height * 0.4);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.55, box.y + box.height * 0.55, { steps: 6 });
  await page.mouse.up();
}

// GUI round 2, #4: with a reference attached the Examples popover has six category tabs, and
// the last one, Subject, was cut off at the right edge of the 296 px popover.
test('every Examples category tab is whole inside its bar', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 860 });
  await openApp(page, composerScenario);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Add reference image' }).click();
  await expect(
    page.getByRole('list', { name: 'Images for this edit' }).locator('.ref-tile'),
  ).toHaveCount(2);
  await page.getByRole('button', { name: 'Examples' }).click();
  const examples = page.getByRole('group', { name: 'Prompt examples' });
  const bar = examples.getByRole('tablist');
  await expect(bar.getByRole('tab')).toHaveText([
    'All',
    'Reference',
    'Restore',
    'Light',
    'Scene',
    'Subject',
  ]);
  const cut = await bar.evaluate((node) => {
    const right = node.getBoundingClientRect().right;
    return [...node.querySelectorAll<HTMLElement>('[role="tab"]')]
      .filter(
        (tab) =>
          tab.getBoundingClientRect().right > right + 0.5 || tab.scrollWidth > tab.clientWidth,
      )
      .map((tab) => tab.textContent?.trim());
  });
  expect(cut).toEqual([]);
  // At the default text size they still sit on one line; the wrap is for larger sizes.
  const lines = await bar
    .getByRole('tab')
    .evaluateAll(
      (tabs) => new Set(tabs.map((tab) => Math.round(tab.getBoundingClientRect().top))).size,
    );
  expect(lines).toBe(1);
});

test.describe('Edit composer and mask', () => {
  test('paints an edit mask, focuses Painted area on Done, previews on hover, and clears', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1360, height: 860 });
    await openApp(page, maskScenario);
    await showPane(page, 'enhance');

    const paintBtn = page.getByRole('button', { name: 'Paint mask…' });
    await expect(paintBtn).toBeVisible();
    await paintBtn.click();

    const bar = page.getByRole('toolbar', { name: 'Edit: area' });
    await expect(bar).toBeVisible();
    await expect(bar.getByRole('button', { name: 'Invert' })).toBeVisible();
    await expect(paintBtn).toHaveAttribute('aria-pressed', 'true');

    await paintOnWell(page);
    await bar.getByRole('button', { name: 'Done' }).click();
    await expect(bar).toHaveCount(0);

    const paintedBtn = page.getByRole('button', { name: 'Painted area' });
    await expect(paintedBtn).toBeFocused();
    await expect(paintedBtn).toBeVisible();

    const savedSteps = (await hostCalls(page, 'set_step_strokes')).map(
      (call) => (call.args as { step: string }).step,
    );
    expect(savedSteps).toContain('edit');

    // Wait for Done linger to clear, then verify hovering Painted area reveals the read-only mask.
    await expect(page.locator('.mask-peek.on')).toHaveCount(0, { timeout: 2500 });
    await paintedBtn.hover();
    await expect(page.locator('.mask-peek.on')).toHaveCount(1);
    await expect(page.locator('.mask-peek.on .brush-ring')).toHaveCount(0);

    await page.getByRole('button', { name: 'Clear the mask' }).click();
    await expect(page.getByRole('button', { name: 'Paint mask…' })).toBeVisible();
    const calls = await hostCalls(page, 'set_step_strokes');
    expect(calls.at(-1)?.args).toMatchObject({ step: 'edit', strokes: [] });
  });

  test('typing in the prompt while painting keeps the bar up and paints nothing', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1360, height: 860 });
    await openApp(page, maskScenario);
    await showPane(page, 'enhance');

    await page.getByRole('button', { name: 'Paint mask…' }).click();
    const bar = page.getByRole('toolbar', { name: 'Edit: area' });
    await expect(bar).toBeVisible();

    const prompt = page.getByLabel('What to change', { exact: true });
    await prompt.click();
    await prompt.type('be bright');

    await expect(bar).toBeVisible();
    await expect(prompt).toHaveValue('be bright');
    await expect(bar.getByRole('radio', { name: 'Paint' })).toHaveAttribute('aria-checked', 'true');
    expect(await hostCalls(page, 'set_step_strokes')).toHaveLength(0);
  });

  test('keeps the composer foot on one line without overflow at 880×640 and 125% scale', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, maskScenario);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Paint mask…' }).click();
    await showPane(page, 'preview');
    await paintOnWell(page);
    await page
      .getByRole('toolbar', { name: 'Edit: area' })
      .getByRole('button', { name: 'Done' })
      .click();
    await showPane(page, 'enhance');
    await page.evaluate(() => {
      document.documentElement.style.zoom = '1.25';
    });

    const foot = page.locator('.composer-foot');
    await expect(foot).toBeVisible();
    const metrics = await foot.evaluate((el) => {
      const buttons = [...el.querySelectorAll('button')];
      return {
        overflow: el.scrollWidth > el.clientWidth + 1,
        tops: buttons.map((b) => Math.round(b.getBoundingClientRect().top)),
      };
    });
    expect(metrics.overflow).toBe(false);
    expect(new Set(metrics.tops).size).toBe(1);
  });

  test('tabs cleanly from Edit head help tip through prompt, mask controls, and Lightning', async ({
    page,
    browserName,
  }) => {
    await page.setViewportSize({ width: 1360, height: 860 });
    await openApp(page, maskScenario);
    await showPane(page, 'enhance');

    const tab = tabKey(browserName);
    const helpBtn = page.getByRole('button', { name: 'About What to change' });
    const prompt = page.getByLabel('What to change', { exact: true });
    const paintBtn = page.getByRole('button', { name: 'Paint mask…' });
    const lightning = page.getByRole('switch', { name: 'Lightning' });

    await helpBtn.focus();
    await page.keyboard.press(tab);
    await expect(page.getByRole('button', { name: 'Examples' })).toBeFocused();
    await page.keyboard.press(tab);
    await expect(prompt).toBeFocused();
    await page.keyboard.press(tab);
    await expect(paintBtn).toBeFocused();
    await page.keyboard.press(tab);
    await expect(lightning).toBeFocused();

    // When a mask is already present, Tab reaches Painted area then Clear before Lightning.
    await paintBtn.click();
    await paintOnWell(page);
    await page
      .getByRole('toolbar', { name: 'Edit: area' })
      .getByRole('button', { name: 'Done' })
      .click();

    await prompt.focus();
    await page.keyboard.press(tab);
    await expect(page.getByRole('button', { name: 'Painted area' })).toBeFocused();
    await page.keyboard.press(tab);
    await expect(page.getByRole('button', { name: 'Clear the mask' })).toBeFocused();
    await page.keyboard.press(tab);
    await expect(lightning).toBeFocused();
  });

  test('adds references up to the model limit, removes, handles over-limit on model switch, and tabs cleanly', async ({
    page,
    browserName,
  }) => {
    await page.setViewportSize({ width: 1360, height: 860 });
    await openApp(page, composerScenario);
    await showPane(page, 'enhance');

    const prompt = page.getByLabel('What to change', { exact: true });
    await prompt.fill('Replace the sky with image 2.');

    const refBtn = page.getByRole('button', { name: 'Add reference image' });
    await expect(refBtn).toBeEnabled();
    await refBtn.click();

    const shelf = page.getByRole('list', { name: 'Images for this edit' });
    await expect(shelf.locator('.ref-tile')).toHaveCount(2);
    await expect(shelf.getByAltText('image 2, Evening sky.jpg')).toBeVisible();

    // Add a second reference via the dialog to reach Qwen's 2-reference limit.
    await answer(page, 'choose_edit_references', ['/fixture/refs/Jacket.jpg']);
    await refBtn.click();
    await expect(shelf.locator('.ref-tile')).toHaveCount(3);
    await expect(refBtn).toBeDisabled();
    await expect(refBtn).toHaveAttribute('title', 'Qwen Image Edit 2511 takes 2 references.');

    // Tab order: Examples -> prompt -> remove buttons -> Paint mask… -> Reference (disabled) -> Lightning (tips skipped).
    const tab = tabKey(browserName);
    await page.getByRole('button', { name: 'Examples' }).focus();
    await page.keyboard.press(tab);
    await expect(prompt).toBeFocused();
    await page.keyboard.press(tab);
    await expect(
      page.getByRole('button', { name: 'Remove image 2, Evening sky.jpg' }),
    ).toBeFocused();
    await page.keyboard.press(tab);
    await expect(page.getByRole('button', { name: 'Remove image 3, Jacket.jpg' })).toBeFocused();
    await page.keyboard.press(tab);
    await expect(page.getByRole('button', { name: 'Paint mask…' })).toBeFocused();
    await page.keyboard.press(tab);
    await expect(page.getByRole('switch', { name: 'Lightning' })).toBeFocused();

    // Removing the second reference re-enables Reference.
    await page.getByRole('button', { name: 'Remove image 3, Jacket.jpg' }).click();
    await expect(shelf.locator('.ref-tile')).toHaveCount(2);
    await expect(refBtn).toBeEnabled();

    // Switching to Mage-Flow (limit 0) marks the attached tile over, disables Start, and offers Remove them.
    await page.getByRole('button', { name: /^Edit model,/ }).click();
    await page
      .getByRole('group', { name: 'Edit model options' })
      .getByRole('button', { name: /^All \d+ models…$/ })
      .click();
    const sheet = page.getByRole('dialog', { name: 'Model library' });
    await sheet.getByRole('button', { name: /^Mage-Flow/ }).click();
    await sheet.getByRole('button', { name: 'Use for this job' }).click();
    await expect(sheet).toHaveCount(0);

    const note = page.locator('.composer-note');
    await expect(note).toContainText('This model takes no references.');
    await expect(shelf.locator('.ref-tile.over')).toHaveCount(1);
    const startBtn = page.getByRole('button', { name: 'Edit', exact: true });
    await expect(startBtn).toBeDisabled();
    await expect(startBtn).toHaveAttribute(
      'title',
      'This model takes no references. Remove them first.',
    );

    await note.getByRole('button', { name: 'Remove them' }).click();
    await expect(shelf).toHaveCount(0);
    await expect(startBtn).toBeEnabled();
  });

  test('routes drops onto the composer to references and keeps foot on one line at 880×640 and 125% scale', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, composerScenario);
    await showPane(page, 'enhance');

    const composerBox = (await page.locator('.composer').boundingBox())!;
    const dropPoint = {
      x: Math.round(composerBox.x + composerBox.width / 2),
      y: Math.round(composerBox.y + composerBox.height / 2),
    };
    await emit(page, 'tauri://drag-enter', {
      paths: ['/fixture/refs/Dropped sky.jpg'],
      position: dropPoint,
    });
    await expect(page.locator('.composer.dropping')).toHaveCount(1);
    await expect(page.locator('.shelf-hint')).toContainText('Drop to add as image 2');

    await dropFilesAt(page, ['/fixture/refs/Dropped sky.jpg'], dropPoint);
    const shelf = page.getByRole('list', { name: 'Images for this edit' });
    await expect(shelf.getByAltText('image 2, Dropped sky.jpg')).toBeVisible();
    expect(await hostCalls(page, 'add_edit_references')).toHaveLength(1);

    // Check Examples includes Reference first when a reference is attached.
    await page.getByRole('button', { name: 'Examples' }).click();
    const examples = page.getByRole('group', { name: 'Prompt examples' });
    await expect(examples.getByRole('tab').nth(1)).toHaveText('Reference');
    await page.keyboard.press('Escape');

    // Verify 125% interface scale keeps composer foot on one line without horizontal overflow.
    await page.evaluate(() => {
      document.documentElement.style.zoom = '1.25';
    });
    const foot = page.locator('.composer-foot');
    const metrics = await foot.evaluate((el) => {
      const buttons = [...el.querySelectorAll('button')];
      return {
        overflow: el.scrollWidth > el.clientWidth + 1,
        tops: buttons.map((b) => Math.round(b.getBoundingClientRect().top)),
      };
    });
    expect(metrics.overflow).toBe(false);
    expect(new Set(metrics.tops).size).toBe(1);
  });
});
