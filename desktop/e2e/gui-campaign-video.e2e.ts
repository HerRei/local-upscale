import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { refuse, type Scenario } from './fake-host';
import { sectionClip, sequence, shaky } from './fixtures';

// Layout findings of the ddp GUI campaign (lane 452, video part), each checked at the window size
// and language it was reported at. A screenshot goes to SHOTS_DIR when that is set, for the lane's
// before/after record.

const box = async (locator: Locator) => (await locator.boundingBox())!;

/** Each check runs once, in the WebKit project the campaign tested in (Chromium where noted). */
function only(engine: 'webkit' | 'chromium') {
  test.beforeEach(({ browserName }, info) => {
    test.skip(browserName !== engine || !info.project.name.endsWith('1440'), 'one run per check');
  });
}

async function shot(page: Page, name: string): Promise<void> {
  const dir = process.env.SHOTS_DIR;
  if (dir) await page.screenshot({ path: `${dir}/${name}.png` });
}

const overlap = (a: { x: number; y: number; width: number; height: number }, b: typeof a) =>
  a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

const cuda: Scenario = {
  ...shaky,
  devices: 'cuda',
  memoryGb: 16,
  installed: ['localsr_quick_x4_v1', 'localsr_best_x4_v1'],
  settings: { ...shaky.settings, output_directory: '/Users/test/Desktop' },
};

test.describe('GUI campaign, video', () => {
  only('webkit');

  test('B14 a long refusal in the status bar keeps the window width', async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 700 });
    await openApp(page, cuda);
    await showPane(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    await refuse(
      page,
      'start_jobs',
      'The output folder is not writable: /Users/test/Desktop/a-very-long-folder-name-that-goes-on-and-on/and-another-level/Alpine lake_localsr_x4.mp4',
    );
    await page.locator('#action-start').click();
    await expect(page.locator('.status-bar').getByRole('alert')).toBeVisible();
    await shot(page, 'B14-1024');
    const width = await page.evaluate(() => window.innerWidth);
    const bar = await box(page.locator('.status-bar'));
    expect(bar.x + bar.width).toBeLessThanOrEqual(width + 0.5);
    const start = await box(page.locator('#action-start'));
    expect(start.x + start.width).toBeLessThanOrEqual(width + 0.5);
    const panel = await box(page.locator('.enhance-pane').first());
    expect(panel.x + panel.width).toBeLessThanOrEqual(width + 0.5);
  });

  test('B06 / A-14 the Save to path keeps the padding of the fields around it', async ({
    page,
  }) => {
    await openApp(page, cuda);
    await showPane(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    await page.locator('.foot-output').click();
    const field = page.locator('.save-to-field');
    await expect(field).toBeVisible();
    await field.scrollIntoViewIfNeeded();
    await shot(page, 'B06-1440');
    const card = await box(field);
    const label = await box(field.locator('.field-row').first());
    const path = await box(field.locator('.directory-path'));
    // The path starts where the "Save to" label starts, inside the card's padding.
    expect(path.x - card.x).toBeGreaterThanOrEqual(8);
    expect(Math.abs(path.x - label.x)).toBeLessThanOrEqual(1);
    const directory = field.locator('.directory-field');
    expect(await directory.evaluate((el) => getComputedStyle(el).borderLeftWidth)).toBe('0px');
    // The Name row starts at the same x as Save to.
    const name = await box(page.locator('.destination > .directory-field small').first());
    expect(Math.abs(name.x - label.x)).toBeLessThanOrEqual(1);
    // The Bit depth label is centred on its switch, as Format is on its menu.
    const depthLabel = await box(page.locator('#bit-depth-label'));
    const depthSwitch = await box(page.getByRole('radiogroup', { name: 'Bit depth' }));
    expect(
      Math.abs(depthLabel.y + depthLabel.height / 2 - (depthSwitch.y + depthSwitch.height / 2)),
    ).toBeLessThanOrEqual(1.5);
  });

  test('B21 the Output sheet spans the Enhance pane in the one-pane layout (zh, 880 px)', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, { ...cuda, settings: { ...cuda.settings, language: 'zh-CN' } });
    // The Workspace tabs are in Chinese here: Media, Viewer, Enhance in that order.
    await page.locator('.compact-nav.pane-tabs button').nth(2).click();
    const notNow = page.locator('.engine-recommendation-card .button').last();
    if (await notNow.isVisible()) await notNow.click();
    await page.locator('.foot-output').click();
    const sheet = page.locator('.enhance-pane .sheet');
    await expect(sheet).toBeVisible();
    await shot(page, 'B21-zh-880');
    const pane = await box(page.locator('.enhance-pane').first());
    const sheetBox = await box(sheet);
    expect(Math.abs(sheetBox.x - pane.x)).toBeLessThanOrEqual(1);
    expect(Math.abs(sheetBox.x + sheetBox.width - (pane.x + pane.width))).toBeLessThanOrEqual(1);
  });

  test('B15 the first-frame banner of an image sequence sits above the view switch', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await openApp(page, sequence);
    await showPane(page, 'preview');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    const banner = page.locator('.viewer-banner').first();
    const pill = page.locator('.comparison-view-pill');
    await expect(banner).toBeVisible();
    await expect(pill).toBeVisible();
    await shot(page, 'B15-1280');
    expect(overlap(await box(banner), await box(pill))).toBe(false);
  });

  test('R2-08 the playback-copy note of a finished video sits above the view switch', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await openApp(page, {
      photos: 0,
      video: true,
      videoCompare: true,
      videoResultSeconds: 4,
      task: 'video',
      playbackNote:
        'Compatible playback copy (up to 1280 px per side), made 10 seconds at a time · Move the playhead to preview another part.',
    });
    await showPane(page, 'preview');
    const note = page.locator('.canvas-well .playback-note').first();
    const pill = page.locator('.comparison-view-pill');
    await expect(note).toBeVisible();
    await expect(pill).toBeVisible();
    await shot(page, 'R2-08-1440');
    expect(overlap(await box(note), await box(pill))).toBe(false);
    const hud = page.locator('.canvas-well .video-hud').first();
    if (await hud.isVisible()) expect(overlap(await box(note), await box(hud))).toBe(false);
  });

  test('B20 at 150 % the Model help stays clear of the model picker', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await openApp(page, { ...cuda, settings: { ...cuda.settings, interface_scale: 150 } });
    await showPane(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    const row = page.locator('.upscale-model-row');
    await row.scrollIntoViewIfNeeded();
    await shot(page, 'B20-1280-150');
    const help = await box(row.locator('.help-tip').first());
    const trigger = await box(row.locator('.upscale-model-trigger'));
    expect(help.x + help.width).toBeLessThanOrEqual(trigger.x + 0.5);
  });

  test('B05 the corner labels of a finished section preview sit below the Section bar', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1024, height: 700 });
    await openApp(page, sectionClip);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
    await showPane(page, 'preview');
    const button = page.locator('.status-bar .foot-preview-btn');
    await expect(page.locator('.video-loading')).toHaveCount(0);
    await button.click();
    await expect(page.getByRole('group', { name: 'Preview section' })).toBeVisible();
    await button.click();
    const split = page
      .getByRole('radiogroup', { name: 'Comparison view' })
      .getByRole('radio', { name: 'Split' });
    await expect(split).toHaveAttribute('aria-checked', 'true');
    const labels = page.locator('.video-comparison .divider-labels');
    await expect(labels).toBeVisible();
    await shot(page, 'B05-1024');
    const bar = await box(page.locator('.patch-bar'));
    for (const side of await labels.locator('> span').all()) {
      expect(overlap(await box(side), bar)).toBe(false);
    }
  });
});
