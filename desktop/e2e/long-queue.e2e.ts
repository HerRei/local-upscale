import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { ready } from './fixtures';

// A queue of 500 photos draws only the rows around the visible part of the Inputs list; the
// list scrolls, selects, takes the keyboard and reads to a screen reader as one of 500.

const rows = (page: Page) => page.locator('.media-list .media-row');
const list = (page: Page) => page.locator('.media-list');
const row = (page: Page, n: number) => rows(page).filter({ hasText: `Alpine lake ${n}.jpg` });
// WebKit on macOS moves focus to buttons with Option-Tab (`keyboard.e2e.ts`).
const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

test.beforeEach(async ({ page }) => {
  await openApp(page, { ...ready, photos: 500 });
  await showPane(page, 'media');
});

test('draws a part of a long list and tells its place in all of it', async ({ page }) => {
  await expect(row(page, 1)).toBeVisible();
  const drawn = await rows(page).count();
  expect(drawn).toBeGreaterThan(5);
  expect(drawn).toBeLessThan(120);
  await expect(list(page)).toHaveAttribute('role', 'list');
  await expect(row(page, 1)).toHaveAttribute('aria-setsize', '500');
  await expect(row(page, 1)).toHaveAttribute('aria-posinset', '1');
  // The scroll height is that of all 500 rows.
  const height = await rows(page)
    .first()
    .evaluate((element) => element.getBoundingClientRect().height);
  const scrollHeight = await list(page).evaluate((element) => element.scrollHeight);
  expect(Math.abs(scrollHeight - 500 * height)).toBeLessThan(height);
});

test('scrolls to the end and selects the last photo there', async ({ page }) => {
  await list(page).evaluate((element) => (element.scrollTop = element.scrollHeight));
  const last = row(page, 500);
  await expect(last).toBeVisible();
  await expect(last).toHaveAttribute('aria-posinset', '500');
  await last.locator('.media-select').click();
  await expect(last.locator('.media-select')).toHaveAttribute('aria-current', 'true');
  await expect(rows(page).filter({ has: page.locator('[aria-current="true"]') })).toHaveCount(1);
  // Scrolling back draws the first rows again, in place.
  await list(page).evaluate((element) => (element.scrollTop = 0));
  await expect(row(page, 1)).toBeVisible();
  const top = await row(page, 1).evaluate(
    (element) =>
      element.getBoundingClientRect().top -
      (element.parentElement as HTMLElement).getBoundingClientRect().top,
  );
  expect(Math.abs(top)).toBeLessThan(2);
});

test('Tab walks on past the rows drawn at first', async ({ page, browserName }) => {
  const drawn = await rows(page).count();
  await row(page, 1).locator('.media-select').focus();
  // Each row has two stops: the photo and its Remove button.
  for (let step = 0; step < drawn * 2 + 4; step++) await page.keyboard.press(tabKey(browserName));
  const focused = await page.evaluate(() => {
    const element = document.activeElement as HTMLElement;
    const owner = element.closest('.media-row');
    return {
      posinset: Number(owner?.getAttribute('aria-posinset') ?? 0),
      inView: (() => {
        const box = element.getBoundingClientRect();
        const view = (element.closest('.media-list') as HTMLElement).getBoundingClientRect();
        return box.top >= view.top - 1 && box.bottom <= view.bottom + 1;
      })(),
    };
  });
  expect(focused.posinset).toBeGreaterThan(drawn);
  expect(focused.inView).toBe(true);
});
