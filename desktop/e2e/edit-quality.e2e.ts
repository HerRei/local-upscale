import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { finishDownload, hostCalls, type Scenario } from './fake-host';
import { qwenCard, qwenMac16 } from './fixtures';

const MODEL = 'qwen_edit_2511_q2_k';
const FILE = 'qwen_edit_2511_lightning_4step';
const NOTE = 'Compact · Needs most of the memory';

const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

const box = async (locator: Locator) => (await locator.boundingBox())!;

/** The focused element shows an outline or a ring; a bare focus would be invisible. */
async function hasFocusRing(locator: Locator): Promise<boolean> {
  return locator.evaluate((element) => {
    const style = getComputedStyle(element);
    const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
    return element.matches(':focus-visible') && (outline || style.boxShadow !== 'none');
  });
}

const quality = (page: Page) => page.getByRole('radiogroup', { name: 'Quality' });
const radio = (page: Page, name: 'Quick' | 'Best') => quality(page).getByRole('radio', { name });
const startsEdits = async (page: Page) => (await hostCalls(page, 'start_edit')).length;
const lastEdit = async (page: Page) =>
  ((await hostCalls(page, 'start_edit')).at(-1)?.args as { input: Record<string, unknown> }).input;

async function openPanel(page: Page, scenario: Scenario): Promise<void> {
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  await expect(quality(page)).toBeVisible();
}

test.describe('Edit quality', () => {
  test('Quality is the second row in Edit, under Task, and the model section follows', async ({
    page,
  }) => {
    // Without the engine feature the row is still there, greyed: nothing moves.
    const other = await page.context().newPage();
    await openApp(other, {
      ...qwenMac16,
      features: qwenMac16.features!.filter((feature) => feature !== 'edit_lightning'),
    });
    await showPane(other, 'enhance');
    await expect(quality(other)).toBeVisible();
    await expect(radio(other, 'Quick')).toBeDisabled();
    const bare = {
      row: (await box(quality(other).locator('..'))).y,
      model: (await box(other.locator('.plan-row'))).y,
      advanced: (await box(other.getByRole('button', { name: /^Advanced/ }))).y,
    };
    await other.close();

    await openPanel(page, qwenMac16);
    const task = await box(page.getByRole('group', { name: 'Task' }));
    const row = await box(quality(page).locator('..'));
    expect(row.y).toBeGreaterThan(task.y);
    expect(row.y - (task.y + task.height)).toBeLessThan(40);
    // The model's section follows the row, and nothing below it moved.
    const modelRow = await box(page.locator('.plan-row'));
    expect(modelRow.y).toBeGreaterThan(row.y + row.height - 0.5);
    expect(Math.abs(row.y - bare.row)).toBeLessThan(0.5);
    expect(Math.abs(modelRow.y - bare.model)).toBeLessThan(0.5);
    expect(
      Math.abs((await box(page.getByRole('button', { name: /^Advanced/ }))).y - bare.advanced),
    ).toBeLessThan(0.5);
    await expect(page.getByText(NOTE)).toBeVisible();
    await expect(radio(page, 'Quick')).toHaveAttribute('aria-checked', 'true');
    // The note stays on one line at the wide and at the narrow panel.
    expect((await box(page.getByText(NOTE))).height).toBeLessThan(20);
    const narrow = await page.context().newPage();
    await narrow.setViewportSize({ width: 880, height: 640 });
    await openPanel(narrow, qwenMac16);
    await narrow.getByText(NOTE).scrollIntoViewIfNeeded();
    expect((await box(narrow.getByText(NOTE))).height).toBeLessThan(20);
    await narrow.close();
  });

  test('its tip opens while the segments are disabled', async ({ page }) => {
    await openPanel(page, {
      ...qwenMac16,
      settings: { ...qwenMac16.settings, edit_model_id: 'flux2_klein_4b_q4_0' },
    });
    await expect(radio(page, 'Quick')).toBeDisabled();
    await expect(radio(page, 'Best')).toBeDisabled();
    await expect(radio(page, 'Quick')).toHaveAttribute('aria-checked', 'false');
    await expect(radio(page, 'Best')).toHaveAttribute('aria-checked', 'false');
    const tip = page.getByRole('button', { name: 'About Quality' });
    await expect(tip).toBeEnabled();
    await tip.click();
    await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveText(
      'FLUX.2 klein 4B always runs in 4 steps, so there is nothing to choose here.',
    );
  });

  test('the arrow keys move and choose, and both segments show a focus ring', async ({
    page,
    browserName,
  }) => {
    await openPanel(page, qwenMac16);
    await page.getByRole('group', { name: 'Task' }).getByRole('button', { name: 'Edit' }).focus();
    await page.keyboard.press(tabKey(browserName));
    // The row follows Task; its tip comes first, then the group.
    await expect(page.getByRole('button', { name: 'About Quality' })).toBeFocused();
    await page.keyboard.press(tabKey(browserName));
    await expect(radio(page, 'Quick')).toBeFocused();
    expect(await hasFocusRing(radio(page, 'Quick'))).toBe(true);
    await page.keyboard.press('ArrowRight');
    await expect(radio(page, 'Best')).toBeFocused();
    await expect(radio(page, 'Best')).toHaveAttribute('aria-checked', 'true');
    expect(await hasFocusRing(radio(page, 'Best'))).toBe(true);
    await page.keyboard.press('ArrowLeft');
    await expect(radio(page, 'Quick')).toBeFocused();
    await expect(radio(page, 'Quick')).toHaveAttribute('aria-checked', 'true');
    await page.keyboard.press('End');
    await expect(radio(page, 'Best')).toHaveAttribute('aria-checked', 'true');
    await page.keyboard.press('Home');
    await expect(radio(page, 'Quick')).toHaveAttribute('aria-checked', 'true');
  });

  for (const view of [
    { name: '1024 x 700', width: 1024, height: 700, scale: 100 },
    { name: '880 x 640', width: 880, height: 640, scale: 100 },
    { name: '880 x 640 at interface scale 125', width: 880, height: 640, scale: 125 },
  ]) {
    test(`nothing in the row is cut at ${view.name}`, async ({ page }) => {
      await page.setViewportSize({ width: view.width, height: view.height });
      await openApp(page, {
        ...qwenMac16,
        settings: { ...qwenMac16.settings, interface_scale: view.scale },
      });
      await showPane(page, 'enhance');
      const label = quality(page).locator('..').locator('.panel-label');
      const parts = [label, radio(page, 'Quick'), radio(page, 'Best'), page.getByText(NOTE)];
      for (const part of parts) {
        await part.scrollIntoViewIfNeeded();
        const [scroll, client] = await part.evaluate((node) => [
          node.scrollWidth,
          node.clientWidth,
        ]);
        expect(scroll, await part.innerText()).toBeLessThanOrEqual(client);
      }
      // The tip button stays a full target beside the label, inside the column.
      const column = await box(page.locator('.inspector-scroll'));
      const tip = page.getByRole('button', { name: 'About Quality' });
      const target = await box(tip);
      expect(Math.min(target.width, target.height)).toBeGreaterThanOrEqual(24);
      expect(target.x + target.width).toBeLessThanOrEqual(
        (await box(radio(page, 'Quick'))).x + 0.5,
      );
      const note = await box(page.getByText(NOTE));
      expect(note.x + note.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    });
  }

  test('the tip wraps inside the column and the window', async ({ page }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openPanel(page, qwenMac16);
    const column = await box(page.locator('.inspector-scroll'));
    const tip = page.getByRole('button', { name: 'About Quality' });
    await tip.scrollIntoViewIfNeeded();
    await tip.click();
    const text = page.getByRole('tooltip').filter({ visible: true });
    await expect(text).toHaveCount(1);
    await expect(text).toContainText('Measured on a 16 GB M1 Pro Mac at 512 px');
    const [scroll, client] = await text.evaluate((node) => [node.scrollWidth, node.clientWidth]);
    expect(scroll).toBeLessThanOrEqual(client);
    const shown = await box(text);
    expect(shown.x).toBeGreaterThanOrEqual(column.x);
    expect(shown.x + shown.width).toBeLessThanOrEqual(column.x + column.width);
    expect(shown.y).toBeGreaterThanOrEqual(0);
    expect(shown.y + shown.height).toBeLessThanOrEqual(640);
  });

  test('Start with the model and the file both missing downloads both, then edits in Quick', async ({
    page,
  }) => {
    await openPanel(page, qwenMac16);
    await page.getByLabel('What to change').fill('Add snow');
    await expect(page.locator('.foot-cost')).toContainText('12.4 GB to download');
    await page.getByRole('button', { name: 'Download 12.4 GB, then edit' }).click();
    expect(await startsEdits(page)).toBe(0);
    await finishDownload(page, MODEL);
    expect(await startsEdits(page)).toBe(0);
    await finishDownload(page, FILE);
    await expect.poll(() => startsEdits(page)).toBe(1);
    expect(await lastEdit(page)).toMatchObject({
      model_id: MODEL,
      speed: 'lightning',
      steps: 4,
    });
  });

  test('on a card, Best starts with 40 steps and the full quality', async ({ page }) => {
    await openPanel(page, qwenCard);
    await expect(radio(page, 'Quick')).toHaveAttribute('aria-checked', 'true');
    await page.getByLabel('What to change').fill('Add snow');
    await radio(page, 'Best').click();
    await expect(page.locator('.foot-cost')).toHaveCount(0);
    await page.getByRole('button', { name: 'Edit selected' }).click();
    await expect.poll(() => startsEdits(page)).toBe(1);
    expect(await lastEdit(page)).toMatchObject({
      model_id: 'qwen_edit_2511_q4_k_m',
      speed: 'full',
      steps: 40,
    });
  });

  test('in Quick the Steps field reads 4 and is disabled, and Edit size does not move', async ({
    page,
  }) => {
    await openPanel(page, {
      ...qwenCard,
      settings: { ...qwenCard.settings, edit_steps: 30 },
    });
    await page.getByRole('button', { name: /^Advanced/ }).click();
    const steps = page.locator('#edit-steps');
    await expect(steps).toBeDisabled();
    await expect(steps).toHaveValue('4');
    await expect(steps).toHaveAttribute('title', 'Quick always runs 4 steps.');
    await expect(page.getByText('Quick runs 4 steps. The same seed')).toBeVisible();
    const size = await box(page.locator('#edit-size'));
    const stepsBox = await box(steps);

    // Best frees the field, with the saved number, and nothing around it moves.
    await radio(page, 'Best').click();
    await expect(steps).toBeEnabled();
    await expect(steps).toHaveValue('30');
    const after = await box(page.locator('#edit-size'));
    expect(Math.abs(after.y - size.y)).toBeLessThan(0.5);
    expect(Math.abs(after.x - size.x)).toBeLessThan(0.5);
    expect(Math.abs((await box(steps)).y - stepsBox.y)).toBeLessThan(0.5);
  });

  test('the cost line shows a time once two edits of the same kind have run', async ({ page }) => {
    await openPanel(page, { ...qwenCard, estimateEditSeconds: 140 });
    await page.getByLabel('What to change').fill('Add snow');
    const start = page.getByRole('button', { name: 'Edit selected' });
    await start.click();
    await expect.poll(() => startsEdits(page)).toBe(1);
    // A start shows the viewer when the panes are pages; come back to the panel.
    await showPane(page, 'enhance');
    await expect(page.locator('.foot-cost')).toHaveCount(0);
    await start.click();
    await expect.poll(() => startsEdits(page)).toBe(2);
    await showPane(page, 'enhance');
    await expect(page.locator('.foot-cost')).toContainText('about 2:20');
    // A change of quality is other work: no time until it has run twice.
    await radio(page, 'Best').click();
    await expect(page.locator('.foot-cost')).toHaveCount(0);
  });
});
