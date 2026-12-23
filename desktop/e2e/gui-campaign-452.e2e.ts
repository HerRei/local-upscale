import { expect, test, type Page } from '@playwright/test';
import { classicScrollbars, openApp, openUpscalerLibrary, showPane } from './app';
import { qwenMac16, ready } from './fixtures';

// Layout fixes from the ddp GUI campaign (lane 452), each at the size and language it was found
// at. SHOTS_DIR (optional) receives a screenshot of each state for the before/after record.
const shotsDir = process.env.SHOTS_DIR;
async function shot(page: Page, name: string): Promise<void> {
  if (shotsDir) await page.screenshot({ path: `${shotsDir}/${name}.png` });
}

const withSettings = (settings: Record<string, unknown>) => ({
  ...ready,
  settings: { ...ready.settings, ...settings },
});

for (const language of ['en', 'de', 'zh-CN'] as const) {
  test(`E1: the engine banner keeps its buttons on the text's line at 880 × 640 (${language})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, withSettings({ language }));
    const banner = page.locator('.engine-recommendation-card');
    await expect(banner).toBeVisible();
    await shot(page, `E1-banner-880-${language}`);
    const box = (await banner.boundingBox())!;
    const text = (await banner.locator('.text').boundingBox())!;
    const buttons = (await banner.locator('.buttons').boundingBox())!;
    // One row: the buttons start above the text's bottom, and the banner is no taller than two
    // lines of text (it was 96 px with the buttons on a row of their own).
    expect(buttons.y).toBeLessThan(text.y + text.height);
    expect(box.height).toBeLessThan(80);
  });
}

test('D-05: the no-update-feed note keeps a gap to Software update (1440 × 900)', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, ready);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Settings' });
  await dialog.getByRole('tab', { name: 'Privacy & updates' }).click();
  const note = dialog.locator('#settings-no-feed');
  await expect(note).toBeVisible();
  await shot(page, 'D05-privacy-1440-en');
  const noteBox = (await note.boundingBox())!;
  const label = (await dialog.locator('#settings-software-update-label').boundingBox())!;
  expect(label.y - (noteBox.y + noteBox.height)).toBeGreaterThanOrEqual(8);
});

test('A-16: the Plan sheet keeps W × H px together and the label clear of the model', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, withSettings({ target_size: { kind: 'long_edge', pixels: 6400 } }));
  await showPane(page, 'enhance');
  await page.locator('.foot-plan').click();
  const sheet = page.getByRole('group', { name: 'Advanced settings' });
  await expect(sheet).toBeVisible();
  const row = sheet.locator('.plan-row').first();
  await shot(page, 'A16-plan-1440-en');
  const stage = row.locator('.stage');
  await expect(stage).toContainText(/6400\u00a0×\u00a0\d+\u00a0px/);
  const stageBox = (await stage.boundingBox())!;
  const nameBox = (await row.locator('.name').boundingBox())!;
  expect(stageBox.x + stageBox.width).toBeLessThanOrEqual(nameBox.x + 0.5);
});

test('A-16: the German Upscale label does not run into the model name at 1024 × 700', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 700 });
  await openApp(page, withSettings({ language: 'de' }));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Nicht jetzt' }).click();
  await page.locator('.foot-plan').click();
  const row = page.locator('.plan .plan-row').first();
  await expect(row).toBeVisible();
  await shot(page, 'A16-plan-1024-de');
  const stage = row.locator('.stage');
  const width = await stage.evaluate((el) => ({ scroll: el.scrollWidth, client: el.clientWidth }));
  expect(width.scroll).toBeLessThanOrEqual(width.client + 0.5);
  const stageBox = (await stage.boundingBox())!;
  const nameBox = (await row.locator('.name').boundingBox())!;
  expect(stageBox.x + stageBox.width).toBeLessThanOrEqual(nameBox.x + 0.5);
});

test('A-03: the model source line keeps the space before its dot', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await openUpscalerLibrary(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  await library.getByRole('button', { name: /^LocalSR Photo S/ }).first().click();
  const link = library.locator('.kv dd.source-value .source-link').first();
  await link.scrollIntoViewIfNeeded();
  await shot(page, 'A03-source-1440-en');
  // The suffix's leading space before the dot has a width: collapsed, it measured 0.
  const gap = await link.evaluate((el) => {
    const text = el.firstChild as Text;
    const at = (text.textContent ?? '').indexOf('·');
    const space = document.createRange();
    space.setStart(text, 0);
    space.setEnd(text, at);
    return space.getBoundingClientRect().width;
  });
  expect(gap).toBeGreaterThan(2);
});

test('A-13: a control section with no rows takes no room', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  const height = await page.evaluate(() => {
    const host = document.querySelector('.control-section')?.parentElement;
    const empty = document.createElement('section');
    empty.className = 'control-section';
    host?.appendChild(empty);
    const box = empty.getBoundingClientRect().height;
    empty.remove();
    return box;
  });
  expect(height).toBe(0);
});

test('C11: an Edit example shows two lines of its instruction, not one', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, qwenMac16);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Examples' }).click();
  const examples = page.getByRole('group', { name: 'Prompt examples' });
  const text = examples.locator('.prompt-example-text').first();
  await expect(text).toBeVisible();
  await shot(page, 'C11-examples-1440-en');
  // A long instruction fills two lines (one line is about 1.3 font sizes high).
  const ems = await text.evaluate(
    (el) => el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).fontSize),
  );
  expect(ems).toBeGreaterThan(2.2);
});

test('E4: the Inputs size line is whole at 1024 × 700 until the ✕ shows (zh, scrolling list)', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 700 });
  await classicScrollbars(page);
  await openApp(page, { ...withSettings({ language: 'zh-CN' }), photos: 12 });
  await showPane(page, 'media');
  const row = page.locator('.media-row').nth(1);
  const line = row.locator('.media-select span').filter({ hasText: /MP/ }).first();
  await expect(line).toBeVisible();
  await page.mouse.move(0, 0);
  await shot(page, 'E4-inputs-1024-zh');
  const cut = await line.evaluate((el) => el.scrollWidth > el.clientWidth + 0.5);
  expect(cut).toBe(false);
  const remove = row.locator('.remove');
  await row.hover();
  const lineBox = (await line.boundingBox())!;
  const removeBox = (await remove.boundingBox())!;
  expect(lineBox.x + lineBox.width).toBeLessThanOrEqual(removeBox.x + 0.5);
});
