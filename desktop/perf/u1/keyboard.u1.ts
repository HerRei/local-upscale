// Keyboard reachability: Tab order over the whole window, focus indicators, focus return after
// Escape on popovers, sheets and dialogs. WebKit, 1280x800, both themes for the ring shots.
import { expect, test, type Page } from '@playwright/test';
import { emit, hostCalls } from '../../e2e/fake-host';
import { withOutputs } from '../../e2e/fixtures';
import { dismissNotice, open, saveJson, shot, themed, SHOTS } from './lib';
import { join } from 'node:path';

const QUEUE = { ...withOutputs, worker: 'ready' as const, photos: 4 };

async function focusInfo(page: Page) {
  return page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el || el === document.body) return null;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    const region =
      (el.closest('[role="dialog"]') && 'dialog') ||
      (el.closest('.media-pane') && 'media') ||
      (el.closest('.main-area') && 'viewer') ||
      (el.closest('.enhance-pane, .inspector, .enhance-panel, aside') && 'enhance') ||
      (el.closest('.status-bar') && 'status') ||
      (el.closest('.top-notices') && 'notice') ||
      (el.closest('header') && 'header') ||
      'other';
    const label =
      el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 50) ||
      (el as HTMLInputElement).value ||
      '';
    return {
      tag: el.tagName.toLowerCase(),
      role: el.getAttribute('role') ?? '',
      cls: typeof el.className === 'string' ? el.className.split(/\s+/).slice(0, 3).join('.') : '',
      label,
      region,
      rect: {
        x: Math.round(r.x),
        y: Math.round(r.y),
        w: Math.round(r.width),
        h: Math.round(r.height),
      },
      inViewport:
        r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth && r.width > 0,
      outline: `${s.outlineStyle} ${s.outlineWidth} ${s.outlineColor}`,
      boxShadow: s.boxShadow,
      focusVisible: el.matches(':focus-visible'),
    };
  });
}

for (const theme of ['dark', 'light'] as const) {
  test(`tab order over the queue state, ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' });
    const errors = await open(page, themed(QUEUE, theme));
    await dismissNotice(page);
    await page
      .locator('body')
      .click({ position: { x: 640, y: 790 } })
      .catch(() => {});
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    const order: unknown[] = [];
    const seen = new Map<string, number>();
    for (let i = 1; i <= 200; i++) {
      await page.keyboard.press('Tab');
      const info = await focusInfo(page);
      order.push({ step: i, ...(info ?? { none: true }) });
      const key = JSON.stringify(info);
      if (seen.has(key) && i > 5) {
        order.push({ cycleBackTo: seen.get(key) });
        break;
      }
      seen.set(key, i);
      if (theme === 'dark' && [1, 2, 4, 6, 8, 12, 16, 20, 26, 32].includes(i))
        await page.screenshot({
          path: join(
            SHOTS,
            `kb-tab-${String(i).padStart(2, '0')}__${theme}${process.env.U1_BROWSER ? '__' + process.env.U1_BROWSER : ''}.png`,
          ),
        });
    }
    saveJson(
      `keyboard-tab-order__${theme}${process.env.U1_BROWSER ? '__' + process.env.U1_BROWSER : ''}`,
      order,
    );
    expect(errors, 'page errors').toEqual([]);
    expect(order.length, 'tab stops recorded').toBeGreaterThan(5);
  });
}

test('Escape and focus return on popovers, sheets and dialogs', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = await open(page, themed(QUEUE, 'dark'));
  await dismissNotice(page);
  const results: Record<string, unknown>[] = [];
  const check = async (name: string, openIt: () => Promise<void>, opener: string) => {
    try {
      await openIt();
      await page.waitForTimeout(250);
      const before = await focusInfo(page);
      await page.keyboard.press('Escape');
      await page.waitForTimeout(250);
      const after = await focusInfo(page);
      const stillOpen = await page.evaluate(
        () => document.querySelectorAll('[role="dialog"], .popover, .sheet, [role="menu"]').length,
      );
      results.push({
        name,
        focusWhileOpen: before,
        focusAfterEscape: after,
        openerExpected: opener,
        overlaysLeft: stillOpen,
      });
    } catch (error) {
      results.push({ name, error: String(error).slice(0, 300) });
    }
  };
  await check(
    'Output sheet (Enter on the foot row)',
    async () => {
      await page.locator('.foot-output').focus();
      await page.keyboard.press('Enter');
    },
    '.foot-output',
  );
  await check(
    'Advanced settings sheet',
    async () => {
      await page.locator('.foot-plan').focus();
      await page.keyboard.press('Enter');
    },
    '.foot-plan',
  );
  await check(
    'Recipes menu',
    async () => {
      await page.getByRole('button', { name: 'Recipes', exact: true }).focus();
      await page.keyboard.press('Enter');
    },
    'Recipes button',
  );
  await check(
    'Noise popover',
    async () => {
      const noise = page.getByRole('checkbox', { name: 'Noise', exact: true });
      await noise.focus();
      await page.keyboard.press('Space');
      const btn = noise.locator('../..').locator('button.fix-value');
      await btn.focus();
      await page.keyboard.press('Enter');
    },
    'Noise value button',
  );
  await check(
    'Settings dialog (menu event)',
    async () => {
      await page.getByRole('button', { name: 'Settings' }).first().focus();
      await page.keyboard.press('Enter');
    },
    'Settings gear',
  );
  await check(
    'Model library (Upscale model picker)',
    async () => {
      await page
        .getByRole('region', { name: 'Upscale' })
        .getByRole('button', { name: /^Upscale model,/ })
        .focus();
      await page.keyboard.press('Enter');
      const all = page
        .getByRole('group', { name: 'Upscale model options' })
        .getByRole('button', { name: /^All \d+ models/ });
      await all.waitFor({ state: 'visible' });
      await all.focus();
      await page.keyboard.press('Enter');
    },
    'Upscale model trigger',
  );
  saveJson('keyboard-escape', results);
  expect(errors, 'page errors').toEqual([]);
  expect(results, 'every overlay case ran').toHaveLength(6);
  expect(
    results.filter((r) => 'error' in r),
    'overlay cases that could not run',
  ).toEqual([]);
});

test('keyboard list navigation and start without the pointer', async ({ page, browserName }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const errors = await open(page, themed({ ...QUEUE, startRuns: true }, 'dark'));
  await dismissNotice(page);
  const log: Record<string, unknown>[] = [];
  const firstRow = page.locator('.media-row .media-select[tabindex="0"]').first();
  await firstRow.focus();
  log.push({ step: 'focus first row', focus: await focusInfo(page) });
  await page.keyboard.press('ArrowDown');
  await page.waitForTimeout(200);
  const afterDown = await focusInfo(page);
  log.push({
    step: 'ArrowDown',
    focus: afterDown,
    header: await page
      .locator('.main-area')
      .first()
      .innerText()
      .then((t) => t.slice(0, 80))
      .catch(() => ''),
  });
  await expect(page.locator('.media-row').nth(1)).toHaveClass(/selected/);
  await page.keyboard.press('End');
  await page.waitForTimeout(200);
  const afterEnd = await focusInfo(page);
  log.push({ step: 'End', focus: afterEnd });
  await expect(page.locator('.media-row').nth(3)).toHaveClass(/selected/);
  await shot(page, 'kb-list-end__dark__1280x800');
  // Full keyboard navigation key per engine: Chromium and non-macOS WebKit use Tab;
  // macOS WebKit skips buttons on plain Tab unless Full Keyboard Access is on, so Option+Tab
  // exercises full keyboard navigation (FINAL U26 / B-7).
  const fullNavKey = browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';
  const startLabel = /^(Upscale|Restore|Edit|Download)/;
  const selectedRow = page.locator('.media-list .media-row.selected .media-select');
  const primaryStart = page.locator('.status-bar button.primary.start');
  await expect(primaryStart).toBeVisible();

  // U26 intended paths from the selected Media row to primary Start (budget <= 3 presses):
  // 1) Skip link: Tab then Enter (2 presses), without starting a job.
  await selectedRow.focus();
  await page.keyboard.press(fullNavKey);
  const skipInfo = await focusInfo(page);
  await page.keyboard.press('Enter');
  const afterSkip = await focusInfo(page);
  const skipPresses = 2;
  const startedBySkip = (await hostCalls(page, 'start_jobs')).length;

  // 2) Shift+F6 (1 press): directly to primary Start.
  await selectedRow.focus();
  await page.keyboard.press('Shift+F6');
  const afterShiftF6 = await focusInfo(page);
  const shiftF6Presses = 1;

  // 3) F6 x3 (3 presses): Viewer (first Viewer control) -> Enhance (checked Task radio) -> Actions (Start),
  //    then 4th F6 wraps back to the selected Media row.
  await selectedRow.focus();
  await page.keyboard.press('F6');
  const f6Viewer = await focusInfo(page);
  await page.keyboard.press('F6');
  const f6Enhance = await focusInfo(page);
  await page.keyboard.press('F6');
  const f6Actions = await focusInfo(page);
  const f6Presses = 3;
  await page.keyboard.press('F6');
  const f6Wrap = await focusInfo(page);

  log.push({
    step: 'U26 intended paths from row to Start',
    skipLink: { presses: skipPresses, skipInfo, afterSkip, startedBySkip },
    shiftF6: { presses: shiftF6Presses, afterShiftF6 },
    f6Cycle: { presses: f6Presses, f6Viewer, f6Enhance, f6Actions, f6Wrap },
  });

  // Plain Tab regression guard: <= 27 stops, no positive tabindex, focus order = DOM order.
  await selectedRow.focus();
  const positiveTabindex = await page.evaluate(
    () =>
      Array.from(document.querySelectorAll<HTMLElement>('[tabindex]')).filter(
        (el) => el.tabIndex > 0,
      ).length,
  );
  await page.evaluate(() => {
    (window as unknown as { __u26Walk?: Element[] }).__u26Walk = document.activeElement
      ? [document.activeElement]
      : [];
  });
  let presses = 0;
  let reachedStart = false;
  let listStops = 1;
  for (; presses < 120; presses++) {
    const info = await focusInfo(page);
    if (info && info.region === 'status' && startLabel.test(info.label)) {
      reachedStart = true;
      break;
    }
    await page.keyboard.press(fullNavKey);
    const next = await focusInfo(page);
    if (next && next.cls.includes('media-select')) listStops++;
    await page.evaluate(() => {
      if (document.activeElement) {
        (window as unknown as { __u26Walk: Element[] }).__u26Walk.push(document.activeElement);
      }
    });
  }
  const domOrderViolations = await page.evaluate(() => {
    const walk = (window as unknown as { __u26Walk: Element[] }).__u26Walk;
    const out: string[] = [];
    for (let i = 1; i < walk.length; i++) {
      if ((walk[i - 1].compareDocumentPosition(walk[i]) & Node.DOCUMENT_POSITION_FOLLOWING) === 0) {
        out.push(`${i}: ${walk[i - 1].tagName} -> ${walk[i].tagName}`);
      }
    }
    return out;
  });
  log.push({
    step: 'Tabs from list to a start button',
    engine: browserName,
    key: fullNavKey,
    presses,
    listStops,
    reachedStart,
    positiveTabindex,
    domOrderViolations,
    focus: await focusInfo(page),
  });
  await shot(page, 'kb-start-focused__dark__1280x800');
  await emit(page, 'native-menu-action', 'file.start');
  saveJson('keyboard-list-start', log);
  expect(errors, 'page errors').toEqual([]);
  expect(log, 'steps recorded').toHaveLength(5);

  // U26 intended paths (budget <= 3 presses).
  expect(skipInfo?.tag, 'Skip link is an <a>').toBe('a');
  expect(skipInfo?.label, 'Skip link label').toBe('Skip to Start');
  expect(skipInfo?.inViewport, 'Skip link visible on focus').toBe(true);
  expect(afterSkip?.region, 'Skip link lands in Actions region').toBe('status');
  expect(afterSkip?.label, 'Skip link lands on primary Start').toMatch(startLabel);
  expect(startedBySkip, 'Skip link Enter does not start a job').toBe(0);
  expect(skipPresses, 'Skip link path budget <= 3').toBeLessThanOrEqual(3);

  expect(afterShiftF6?.region, 'Shift+F6 lands in Actions region').toBe('status');
  expect(afterShiftF6?.label, 'Shift+F6 lands on primary Start').toMatch(startLabel);
  expect(shiftF6Presses, 'Shift+F6 path budget <= 3').toBeLessThanOrEqual(3);

  expect(f6Viewer?.region, 'F6 1 lands in Viewer').toBe('viewer');
  expect(f6Viewer?.label, 'F6 1 lands on Viewer control').toBe('Fit');
  expect(f6Enhance?.region, 'F6 2 lands in Enhance').toBe('enhance');
  expect(f6Enhance?.role, 'F6 2 lands on checked Task radio').toBe('radio');
  expect(f6Actions?.region, 'F6 3 lands in Actions').toBe('status');
  expect(f6Actions?.label, 'F6 3 lands on primary Start').toMatch(startLabel);
  expect(f6Presses, 'F6 x3 path budget <= 3').toBeLessThanOrEqual(3);
  expect(f6Wrap?.cls, 'F6 4 wraps to selected Media row').toContain('media-select');

  // Plain Tab regression guard: list stays 1 Tab stop, <= 27 stops, no positive tabindex, DOM order.
  expect(listStops, 'MediaQueue contributes exactly 1 Tab stop').toBe(1);
  expect(reachedStart, `${browserName} (${fullNavKey}) reached Start in status bar`).toBe(true);
  expect(
    presses,
    `${browserName} (${fullNavKey}) plain Tab stops from list to Start (regression guard <= 27)`,
  ).toBeLessThanOrEqual(27);
  expect(positiveTabindex, 'no positive tabindex in document').toBe(0);
  expect(domOrderViolations, 'plain Tab order matches DOM order').toEqual([]);
  await expect
    .poll(async () => (await hostCalls(page, 'start_jobs')).length, {
      message: 'Cmd+R / file.start menu action starts jobs',
    })
    .toBeGreaterThanOrEqual(1);
});
