import { expect, test, type Page } from '@playwright/test';
import { openApp, waitForLayout } from './app';
import { withOutputs } from './fixtures';

const outputsTab = (page: Page) => page.getByRole('tab', { name: /^Outputs/ });
const inputsTab = (page: Page) => page.getByRole('tab', { name: /^Inputs/ });
const pick = (page: Page, label: string) =>
  page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();

async function barMetrics(page: Page) {
  return page.evaluate(() => {
    const bar = document.querySelector<HTMLElement>('.compare-bar')!;
    const moreTrigger = bar.querySelector<HTMLElement>('.more-trigger')!;
    const moreMenu = bar.querySelector<HTMLElement>('.more-menu')!;
    const hint = bar.querySelector<HTMLElement>('span.compare-hint');
    const span = bar.querySelector<HTMLElement>('span:not(.more-menu):not(.compare-hint)');
    const compareBtn = bar.querySelector<HTMLButtonElement>(':scope > .button');
    const barRect = bar.getBoundingClientRect();
    const moreRect = moreTrigger.getBoundingClientRect();
    const moreMenuRect = moreMenu.getBoundingClientRect();
    const hintRect = hint?.getBoundingClientRect() ?? null;
    const spanRect = span?.getBoundingClientRect() ?? null;
    const btnRect = compareBtn?.getBoundingClientRect() ?? null;
    const style = getComputedStyle(bar);
    const padTop = parseFloat(style.paddingTop) || 0;
    const padBottom = parseFloat(style.paddingBottom) || 0;
    const contentHeight = barRect.height - padTop - padBottom;
    const boxOf = (el: HTMLElement | null, rect: DOMRect | null) =>
      rect
        ? {
            top: rect.top,
            bottom: rect.bottom,
            left: rect.left,
            right: rect.right,
            width: rect.width,
            height: rect.height,
            centerY: rect.top + rect.height / 2,
            text: el?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
          }
        : null;
    return {
      bar: {
        top: barRect.top,
        bottom: barRect.bottom,
        left: barRect.left,
        right: barRect.right,
        height: barRect.height,
        contentHeight,
        scrollWidth: bar.scrollWidth,
        clientWidth: bar.clientWidth,
      },
      more: {
        top: moreRect.top,
        bottom: moreRect.bottom,
        left: moreRect.left,
        right: moreRect.right,
        width: moreRect.width,
        height: moreRect.height,
        centerY: moreRect.top + moreRect.height / 2,
      },
      moreMenu: {
        top: moreMenuRect.top,
        bottom: moreMenuRect.bottom,
        left: moreMenuRect.left,
        right: moreMenuRect.right,
      },
      hint: boxOf(hint, hintRect),
      span: boxOf(span, spanRect),
      btn: btnRect
        ? {
            top: btnRect.top,
            bottom: btnRect.bottom,
            left: btnRect.left,
            right: btnRect.right,
            width: btnRect.width,
            height: btnRect.height,
            centerY: btnRect.top + btnRect.height / 2,
          }
        : null,
    };
  });
}

async function moreTriggerBox(page: Page) {
  return page.locator('.media-pane .media-actions .more-trigger').evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { right: r.right, width: r.width, height: r.height };
  });
}

test.describe('Outputs bottom bar layout', () => {
  test('0 picks: single row with hint beside More matching the Inputs tab More trigger edge and size', async ({
    page,
  }) => {
    await openApp(page, withOutputs);
    const inputsMore = await moreTriggerBox(page);

    await outputsTab(page).click();
    await expect(page.locator('.compare-bar')).toBeVisible();
    const m = await barMetrics(page);

    expect(m.span).toBeNull();
    expect(m.btn).toBeNull();
    expect(m.hint).not.toBeNull();
    expect(Math.abs(m.hint!.centerY - m.more.centerY)).toBeLessThanOrEqual(2);
    expect(m.hint!.right).toBeLessThanOrEqual(m.more.left - 1);
    // Single row: content height equals the More trigger height (no extra empty row).
    expect(Math.abs(m.bar.contentHeight - m.more.height)).toBeLessThanOrEqual(2);
    // Right edge and size match the Inputs tab's More trigger.
    expect(Math.abs(m.more.right - inputsMore.right)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(m.more.width - inputsMore.width)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(m.more.height - inputsMore.height)).toBeLessThanOrEqual(0.5);
    expect(m.bar.scrollWidth).toBeLessThanOrEqual(m.bar.clientWidth + 1);
  });

  test('1 pick: hint and More share row 1, chosen line sits cleanly on row 2 with no overlap', async ({
    page,
  }) => {
    await openApp(page, withOutputs);
    await outputsTab(page).click();
    await pick(page, 'Original');
    await expect(page.getByText('1 of 4 chosen')).toBeVisible();

    const m = await barMetrics(page);
    expect(m.btn).toBeNull();
    expect(m.hint).not.toBeNull();
    expect(m.span).not.toBeNull();
    // Row 1: hint and More share one row with no overlap.
    expect(Math.abs(m.hint!.centerY - m.more.centerY)).toBeLessThanOrEqual(2);
    expect(m.hint!.right).toBeLessThanOrEqual(m.more.left - 1);
    // Row 2: chosen line sits below row 1 without colliding with hint or More.
    expect(m.span!.top).toBeGreaterThanOrEqual(m.more.bottom - 1);
    expect(m.span!.top).toBeGreaterThanOrEqual(m.hint!.bottom - 1);
    expect(m.bar.scrollWidth).toBeLessThanOrEqual(m.bar.clientWidth + 1);
  });

  test('2 picks: Compare button and More on row 1, chosen line on row 2', async ({ page }) => {
    await openApp(page, withOutputs);
    await outputsTab(page).click();
    await pick(page, 'Original');
    await pick(page, 'HAT-S ×4');
    await expect(page.getByText('2 of 4 chosen')).toBeVisible();

    const m = await barMetrics(page);
    expect(m.btn).not.toBeNull();
    expect(m.hint).toBeNull();
    expect(m.span).not.toBeNull();
    expect(Math.abs(m.btn!.centerY - m.more.centerY)).toBeLessThanOrEqual(2);
    expect(m.btn!.right).toBeLessThanOrEqual(m.more.left - 1);
    expect(m.span!.top).toBeGreaterThanOrEqual(m.more.bottom - 1);
    expect(m.bar.scrollWidth).toBeLessThanOrEqual(m.bar.clientWidth + 1);
  });

  test('2 picks with compare active: chosen line and More share one row', async ({ page }) => {
    await openApp(page, withOutputs);
    await outputsTab(page).click();
    await pick(page, 'Original');
    await pick(page, 'HAT-S ×4');
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(page.getByRole('slider')).toBeVisible();

    const m = await barMetrics(page);
    expect(m.btn).toBeNull();
    expect(m.hint).toBeNull();
    expect(m.span).not.toBeNull();
    expect(Math.abs(m.span!.centerY - m.more.centerY)).toBeLessThanOrEqual(2);
    expect(m.span!.right).toBeLessThanOrEqual(m.more.left - 1);
    expect(m.bar.scrollWidth).toBeLessThanOrEqual(m.bar.clientWidth + 1);
  });

  test('single layout: 0 picks stays on one row and 1 pick keeps More aligned with Inputs tab', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 800, height: 700 });
    await openApp(page, withOutputs);
    await waitForLayout(page);
    await page
      .getByRole('navigation', { name: 'Workspace' })
      .getByRole('button', { name: /^Media\b/ })
      .click();
    await expect(inputsTab(page)).toBeVisible();
    const inputsMore = await moreTriggerBox(page);

    await outputsTab(page).click();
    const m0 = await barMetrics(page);
    expect(m0.hint).not.toBeNull();
    expect(Math.abs(m0.bar.contentHeight - m0.more.height)).toBeLessThanOrEqual(2);
    expect(Math.abs(m0.more.right - inputsMore.right)).toBeLessThanOrEqual(0.5);

    await pick(page, 'Original');
    await expect(page.getByText('1 of 4 chosen')).toBeVisible();
    const m1 = await barMetrics(page);
    expect(Math.abs(m1.hint!.centerY - m1.more.centerY)).toBeLessThanOrEqual(2);
    expect(m1.hint!.right).toBeLessThanOrEqual(m1.more.left - 1);
    expect(m1.span!.top).toBeGreaterThanOrEqual(m1.more.bottom - 1);
    expect(Math.abs(m1.more.right - inputsMore.right)).toBeLessThanOrEqual(0.5);
  });

  test('German text with 1 pick keeps hint beside More and chosen line below with no overlap', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      settings: { ...withOutputs.settings, language: 'de' },
    });
    await page.getByRole('tab', { name: /^Ausgaben/ }).click();
    await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
    await expect(page.getByText('1 von 4 gewählt')).toBeVisible();

    const m = await barMetrics(page);
    expect(m.btn).toBeNull();
    expect(m.hint).not.toBeNull();
    expect(m.span).not.toBeNull();
    expect(Math.abs(m.hint!.centerY - m.more.centerY)).toBeLessThanOrEqual(2);
    expect(m.hint!.right).toBeLessThanOrEqual(m.more.left - 1);
    expect(m.span!.top).toBeGreaterThanOrEqual(m.hint!.bottom - 1);
    expect(m.span!.top).toBeGreaterThanOrEqual(m.bar.top - 1);
    expect(m.span!.bottom).toBeLessThanOrEqual(m.bar.bottom + 1);
    expect(m.bar.scrollWidth).toBeLessThanOrEqual(m.bar.clientWidth + 1);
  });

  test('312 px narrow column: English and German 1 pick lay out without overlap or overflow', async ({
    page,
  }) => {
    for (const [lang, tabRe, text] of [
      ['en', /^Outputs/, '1 of 4 chosen'],
      ['de', /^Ausgaben/, '1 von 4 gewählt'],
    ] as const) {
      await openApp(page, {
        ...withOutputs,
        settings: { ...withOutputs.settings, language: lang },
      });
      await page.evaluate(() => {
        document.documentElement.style.setProperty('--col-media', '312px');
        const ws = document.querySelector<HTMLElement>('.workspace');
        if (ws) ws.style.gridTemplateColumns = '312px minmax(380px, 1fr) var(--inspector-width)';
      });
      await page.getByRole('tab', { name: tabRe }).click();
      await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
      await expect(page.getByText(text)).toBeVisible();

      const m = await barMetrics(page);
      expect(m.btn).toBeNull();
      expect(m.hint).not.toBeNull();
      expect(m.span).not.toBeNull();
      expect(Math.abs(m.hint!.centerY - m.more.centerY)).toBeLessThanOrEqual(2);
      expect(m.hint!.right).toBeLessThanOrEqual(m.more.left - 1);
      expect(m.span!.top).toBeGreaterThanOrEqual(m.hint!.bottom - 1);
      expect(m.bar.scrollWidth).toBeLessThanOrEqual(m.bar.clientWidth + 1);
    }
  });
});
