import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane, startAll, startNote, startOne } from './app';
import { hostCalls, refuse } from './fake-host';
import { editBatch, editBatchRunning, ready, withOutputs } from './fixtures';

// The start buttons keep their names and stand by what they start. These are the states where
// that place is hidden, crowded or changes under the keyboard focus.

const WIDE = { width: 1440, height: 900 };
const NARROW = { width: 880, height: 640 };
const bar = (page: Page) => page.locator('.status-bar');
const many = { ...withOutputs, worker: 'ready' as const, photos: 7 };

async function openEdit(page: Page, scenario: typeof editBatch): Promise<void> {
  await page.setViewportSize(WIDE);
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();
  await page.getByLabel('What to change', { exact: true }).fill('Add natural colour');
}

test('the button for all stays in its place while the outputs are shown', async ({ page }) => {
  await page.setViewportSize(WIDE);
  await openApp(page, many);
  const before = await startAll(page).boundingBox();
  await page.getByRole('tab', { name: /^Outputs/ }).click();
  await expect(page.locator('.media-pane').locator(startAll(page))).toBeVisible();
  const after = await startAll(page).boundingBox();
  expect(after!.x).toBe(before!.x);
  expect(after!.width).toBe(before!.width);
});

test('photo focus hides the list, so the button for all is in the bar until it ends', async ({
  page,
}) => {
  await page.setViewportSize(WIDE);
  await openApp(page, many);
  await expect(bar(page).locator('.start')).toHaveCount(0);
  await page.locator('.media-row.selected .media-select').focus();
  await page.keyboard.press('f');
  await expect(page.locator('.media-pane')).toBeHidden();
  await expect(bar(page).locator(startAll(page))).toBeVisible();
  await expect(startAll(page)).toHaveCount(1);
  await expect(startOne(page)).toBeVisible();
  await page.keyboard.press('f');
  await expect(page.locator('.media-pane').locator(startAll(page))).toBeVisible();
  await expect(bar(page).locator('.start')).toHaveCount(0);
});

test('folding the list in Compare moves the button for all to the bar', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 700 });
  await openApp(page, many);
  await showPane(page, 'media');
  await page.getByRole('tab', { name: /^Outputs/ }).click();
  for (const label of ['Original', 'SPAN ×4', 'HAT-S ×4'])
    await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
  await page.getByRole('button', { name: 'Compare these 3' }).click();
  const media = page.locator('.compare-pane').getByRole('button', { name: 'Media' });
  if ((await media.getAttribute('aria-pressed')) === 'false') await media.click();
  await expect(page.locator('.media-pane').locator(startAll(page))).toBeVisible();
  await media.click();
  await expect(page.locator('.media-pane')).toBeHidden();
  await expect(bar(page).locator(startAll(page))).toBeVisible();
  await expect(bar(page).locator(startOne(page))).toBeVisible();
});

test('in the narrow bar each start button names its own download', async ({ page }) => {
  await page.setViewportSize(WIDE);
  await openApp(page, {
    ...ready,
    photos: 2,
    installed: ['localsr_quick_x4_v1'],
    settings: {
      ...ready.settings,
      task: 'upscale',
      quality: 'quick',
      fixes: [],
      fix_stages: [],
      selected_model_id: 'localsr_quick_x4_v1',
    },
  });
  // Photo 2 gets settings of its own, with a model that is missing; photo 1 needs none.
  await page.getByRole('button', { name: /^Alpine lake 2\.jpg/ }).click();
  await page
    .getByRole('radiogroup', { name: 'Applies to' })
    .getByRole('radio', { name: 'This photo' })
    .click();
  await page.getByRole('checkbox', { name: 'Noise', exact: true }).check();
  await page.getByRole('button', { name: /^Alpine lake 1\.jpg/ }).click();
  await expect(startNote(page, 'all')).toHaveText('Downloads 30 MB first.');
  await expect(startNote(page)).toHaveCount(0);

  await page.setViewportSize(NARROW);
  await expect(bar(page).locator(startNote(page, 'all'))).toBeVisible();
  await expect(startNote(page, 'all')).toHaveText('↓ 30 MB');
  await expect(startNote(page)).toHaveCount(0);
  await expect(startAll(page)).toHaveAccessibleDescription(/Downloads 30 MB first\./);
  await expect(startAll(page)).toHaveAccessibleDescription(/1 of 2 have their own settings\./);
});

test('the download that comes first is read out with the button', async ({ page }) => {
  await page.setViewportSize(WIDE);
  await openApp(page, { ...ready, photos: 1, installed: [] });
  await expect(startOne(page)).toHaveAccessibleName('Process this image');
  await expect(startOne(page)).toHaveAccessibleDescription(/^Downloads .+ first\.$/);
});

for (const language of ['en', 'de', 'ja'] as const) {
  for (const interface_scale of [100, 150]) {
    test(`the narrow bar holds its buttons and some status text (${language}, ${interface_scale} %)`, async ({
      page,
    }) => {
      const settings = { ...withOutputs.settings, language, interface_scale };
      const fits = async (state: string) => {
        const found = await bar(page).evaluate((node) => {
          const edge = node.getBoundingClientRect().right;
          return {
            overflow: node.scrollWidth - node.clientWidth,
            copy: node.querySelector('.status-copy')!.getBoundingClientRect().width,
            outside: [...node.querySelectorAll('button')]
              .filter((button) => button.getBoundingClientRect().right > edge)
              .map((button) => button.textContent!.trim()),
          };
        });
        expect(found.overflow, state).toBe(0);
        expect(found.outside, state).toEqual([]);
        expect(found.copy, state).toBeGreaterThanOrEqual(90);
      };
      await page.setViewportSize(NARROW);
      await openApp(page, { ...many, finished: true, installed: [], settings });
      await fits('idle, with a result and a download to come');

      // The host never answers the download, so the bar stays in the state in between.
      await page.evaluate(() => {
        const host = (
          window as unknown as {
            __TAURI_INTERNALS__: { invoke: (name: string, args?: unknown) => Promise<unknown> };
          }
        ).__TAURI_INTERNALS__;
        const invoke = host.invoke.bind(host);
        host.invoke = (name, args) =>
          name === 'download_model' ? new Promise(() => {}) : invoke(name, args);
      });
      await startOne(page).click();
      await expect(bar(page).locator('button.danger')).toBeVisible();
      await expect(startOne(page)).toBeDisabled();
      await fits('while the download of a start runs');

      await openApp(page, { ...ready, photos: 7, running: true, selected: 3, settings });
      await expect(bar(page).locator('button.danger')).toBeVisible();
      await fits('while a queue runs');
    });
  }
}

test('pressing Edit the other 3 with the keyboard moves the focus to Cancel', async ({ page }) => {
  await openEdit(page, {
    ...editBatchRunning,
    photos: 5,
    rows: {
      1: { status: 'completed', progress: 100, elapsed_seconds: 125 },
      2: { status: 'completed', progress: 100, elapsed_seconds: 131 },
      3: { status: 'running', progress: 12 },
    },
  });
  await startAll(page).click();
  await bar(page).getByRole('button', { name: 'Cancel all' }).click();
  await page.getByRole('button', { name: 'Edit the other 3' }).focus();
  await page.keyboard.press('Enter');
  await expect.poll(async () => (await hostCalls(page, 'start_edit')).length).toBe(2);
  await expect(bar(page).locator('button.danger')).toBeFocused();
});

for (const scope of ['one', 'all'] as const) {
  test(`a refused edit gives the focus back to the button pressed (${scope})`, async ({ page }) => {
    await openEdit(page, { ...editBatch, photos: 5 });
    await refuse(page, 'start_edit', 'the queue just became busy');
    const button = scope === 'all' ? startAll(page) : startOne(page);
    await button.focus();
    await page.keyboard.press('Enter');
    await expect(bar(page).getByRole('alert')).toContainText('the queue just became busy');
    await expect(button).toBeFocused();
  });
}
