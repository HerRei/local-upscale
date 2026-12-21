import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { finishDownload, hostCalls, type Scenario } from './fake-host';
import { qwenCard, qwenMac16 } from './fixtures';

const MODEL = 'qwen_edit_2511_q2_k';
const FILE = 'qwen_edit_2511_lightning_4step';
// Qwen has several sizes: the Size row names Compact, the note under Model only the fit.
const NOTE = 'Needs most of the memory';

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

const lightning = (page: Page) => page.getByRole('switch', { name: 'Lightning' });
const lightningRow = (page: Page) => page.locator('.edit-lightning-row');
const startsEdits = async (page: Page) => (await hostCalls(page, 'start_edit')).length;
const lastEdit = async (page: Page) =>
  ((await hostCalls(page, 'start_edit')).at(-1)?.args as { input: Record<string, unknown> }).input;

async function openPanel(page: Page, scenario: Scenario): Promise<void> {
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  await expect(lightning(page)).toBeVisible();
}

test.describe('Edit quality', () => {
  test('Lightning sits directly under What to change, and the Model and Advanced sections follow', async ({
    page,
  }) => {
    // Without the engine feature, the Lightning row is omitted cleanly.
    const other = await page.context().newPage();
    await openApp(other, {
      ...qwenMac16,
      features: qwenMac16.features!.filter((feature) => feature !== 'edit_lightning'),
    });
    await showPane(other, 'enhance');
    await expect(other.getByRole('radiogroup', { name: 'Quality' })).toHaveCount(0);
    await expect(lightning(other)).toHaveCount(0);
    await other.close();

    await openPanel(page, qwenMac16);
    const task = await box(page.getByRole('radiogroup', { name: 'Task' }));
    const promptBox = await box(page.locator('.composer'));
    const row = await box(lightningRow(page));
    expect(promptBox.y).toBeGreaterThan(task.y);
    expect(row.y).toBeGreaterThanOrEqual(promptBox.y + promptBox.height - 0.5);
    expect(row.y - (promptBox.y + promptBox.height)).toBeLessThan(16);
    // The model's section follows the row, and Advanced follows the model section.
    const modelRow = await box(page.locator('.plan-row'));
    expect(modelRow.y).toBeGreaterThan(row.y + row.height - 0.5);
    const advancedRow = await box(page.getByRole('button', { name: /^Advanced/ }));
    expect(advancedRow.y).toBeGreaterThan(modelRow.y + modelRow.height - 0.5);
    await expect(page.getByText(NOTE)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Size, Compact · Q2_K' })).toBeVisible();
    await expect(lightning(page)).toBeChecked();
    // The note stays on one line at the wide and at the narrow panel.
    expect((await box(page.getByText(NOTE))).height).toBeLessThan(20);
    const narrow = await page.context().newPage();
    await narrow.setViewportSize({ width: 880, height: 640 });
    await openPanel(narrow, qwenMac16);
    await narrow.getByText(NOTE).scrollIntoViewIfNeeded();
    expect((await box(narrow.getByText(NOTE))).height).toBeLessThan(20);
    await narrow.close();
  });

  test('FLUX.2 klein hides the Lightning switch and keeps its fixed 4-step default in Advanced', async ({
    page,
  }) => {
    await openApp(page, {
      ...qwenMac16,
      settings: { ...qwenMac16.settings, edit_model_id: 'flux2_klein_4b_q4_0', edit_steps: 0 },
    });
    await showPane(page, 'enhance');
    await expect(page.getByRole('radiogroup', { name: 'Quality' })).toHaveCount(0);
    await expect(lightning(page)).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'About Lightning' })).toHaveCount(0);
    await page.getByRole('button', { name: /^Advanced/ }).click();
    await expect(page.locator('#edit-steps')).toBeEnabled();
    await expect(page.locator('#edit-steps')).toHaveValue('4');
    await expect(page.getByText(/FLUX\.2 klein 4B.*is tuned for 4 steps\./)).toBeVisible();
  });

  test('Tab skips About Lightning straight to the switch with a focus ring, ? opens its tip, and Space toggles speed', async ({
    page,
    browserName,
  }) => {
    await openPanel(page, qwenMac16);
    await page.getByLabel('What to change', { exact: true }).focus();
    await page.keyboard.press(tabKey(browserName));
    // Tips are out of Tab order; Tab goes straight from What to change to the switch.
    await expect(lightning(page)).toBeFocused();
    await expect(lightning(page)).toHaveAttribute('aria-describedby', /help-lightning/);
    await page.keyboard.press('?');
    await expect(page.getByRole('tooltip')).toBeVisible();
    await page.keyboard.press('Escape');
    expect(await hasFocusRing(lightning(page))).toBe(true);
    await expect(lightning(page)).toBeChecked();
    await page.keyboard.press('Space');
    await expect(lightning(page)).toBeFocused();
    await expect(lightning(page)).not.toBeChecked();
    expect(await hasFocusRing(lightning(page))).toBe(true);
    await expect(lightningRow(page).locator('.edit-lightning-meta')).toHaveText('40 steps');
    await page.keyboard.press('Space');
    await expect(lightning(page)).toBeChecked();
    await expect(lightningRow(page).locator('.edit-lightning-meta')).toContainText('4 steps');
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
      const label = lightningRow(page).locator('.panel-label');
      const meta = lightningRow(page).locator('.edit-lightning-meta');
      const parts = [label, meta, page.getByText(NOTE)];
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
      await lightningRow(page).scrollIntoViewIfNeeded();
      const tip = page.getByRole('button', { name: 'About Lightning' });
      const target = await box(tip);
      expect(Math.min(target.width, target.height)).toBeGreaterThanOrEqual(24);
      expect(target.x + target.width).toBeLessThanOrEqual((await box(lightning(page))).x + 0.5);
      const swBox = await box(lightning(page));
      expect(swBox.x + swBox.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
      await page.getByText(NOTE).scrollIntoViewIfNeeded();
      const note = await box(page.getByText(NOTE));
      expect(note.x + note.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    });
  }

  test('the tip wraps inside the column and the window', async ({ page }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openPanel(page, qwenMac16);
    const column = await box(page.locator('.inspector-scroll'));
    const tip = page.getByRole('button', { name: 'About Lightning' });
    await tip.scrollIntoViewIfNeeded();
    await tip.click();
    const text = page.getByRole('tooltip').filter({ visible: true });
    await expect(text).toHaveCount(1);
    await expect(text).toContainText('Turn it off to remove objects or replace a background.');
    const [scroll, client] = await text.evaluate((node) => [node.scrollWidth, node.clientWidth]);
    expect(scroll).toBeLessThanOrEqual(client);
    const shown = await box(text);
    expect(shown.x).toBeGreaterThanOrEqual(column.x);
    expect(shown.x + shown.width).toBeLessThanOrEqual(column.x + column.width);
    expect(shown.y).toBeGreaterThanOrEqual(0);
    expect(shown.y + shown.height).toBeLessThanOrEqual(640);
  });

  test('Start with the model and the file both missing downloads both, then edits with Lightning', async ({
    page,
  }) => {
    await openPanel(page, qwenMac16);
    await page.getByLabel('What to change', { exact: true }).fill('Add snow');
    await expect(lightningRow(page).locator('.edit-lightning-meta')).toContainText(
      '850 MB download',
    );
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

  test('on a card, turning Lightning off starts with 40 steps and the full quality', async ({
    page,
  }) => {
    await openPanel(page, qwenCard);
    await expect(lightning(page)).toBeChecked();
    await page.getByLabel('What to change', { exact: true }).fill('Add snow');
    await lightning(page).click();
    await expect(page.locator('.foot-cost')).toHaveCount(0);
    await page.getByRole('button', { name: 'Edit', exact: true }).click();
    await expect.poll(() => startsEdits(page)).toBe(1);
    expect(await lastEdit(page)).toMatchObject({
      model_id: 'qwen_edit_2511_q4_k_m',
      speed: 'full',
      steps: 40,
    });
  });

  test('with Lightning on the Steps field reads 4 and is disabled, and Edit size does not move', async ({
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
    await expect(steps).toHaveAttribute('title', 'Lightning always runs 4 steps.');
    await expect(page.getByText('Lightning runs 4 steps. The same seed')).toBeVisible();
    const size = await box(page.locator('#edit-size'));
    const stepsBox = await box(steps);

    // Turning Lightning off frees the field, with the saved number, and nothing around it moves.
    await lightning(page).click();
    await expect(steps).toBeEnabled();
    await expect(steps).toHaveValue('30');
    const after = await box(page.locator('#edit-size'));
    expect(Math.abs(after.y - size.y)).toBeLessThan(0.5);
    expect(Math.abs(after.x - size.x)).toBeLessThan(0.5);
    expect(Math.abs((await box(steps)).y - stepsBox.y)).toBeLessThan(0.5);
  });

  test('the cost line shows a time once two edits of the same kind have run', async ({ page }) => {
    await openPanel(page, { ...qwenCard, estimateEditSeconds: 140 });
    await page.getByLabel('What to change', { exact: true }).fill('Add snow');
    const start = page.getByRole('button', { name: 'Edit', exact: true });
    await start.click();
    await expect.poll(() => startsEdits(page)).toBe(1);
    // A start shows the viewer when the panes are pages; come back to the panel.
    await showPane(page, 'enhance');
    await expect(page.locator('.foot-cost')).toHaveCount(0);
    await start.click();
    await expect.poll(() => startsEdits(page)).toBe(2);
    await showPane(page, 'enhance');
    await expect(page.locator('.foot-cost-time [aria-hidden="true"]')).toHaveText('2 min measured');
    // Turning Lightning off is other work: no time until it has run twice.
    await lightning(page).click();
    await expect(page.locator('.foot-cost')).toHaveCount(0);
  });
});
