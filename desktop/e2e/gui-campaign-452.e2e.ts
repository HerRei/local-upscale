import { expect, test, type Page } from '@playwright/test';
import { openApp, openUpscalerLibrary, showPane } from './app';
import { ready } from './fixtures';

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
