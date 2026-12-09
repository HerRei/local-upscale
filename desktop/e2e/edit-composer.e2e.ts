import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls, type Scenario } from './fake-host';
import { qwenMac16 } from './fixtures';

const maskScenario: Scenario = {
  ...qwenMac16,
  features: [...(qwenMac16.features ?? []), 'edit_mask'],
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
    await expect(page.getByRole('button', { name: 'About Lightning' })).toBeFocused();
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
    await expect(page.getByRole('button', { name: 'About Lightning' })).toBeFocused();
    await page.keyboard.press(tab);
    await expect(lightning).toBeFocused();
  });
});
