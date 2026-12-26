import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { emit } from './fake-host';
import { ready, withEdit, withOutputs } from './fixtures';

const CJK_FALLBACKS = [
  'PingFang SC',
  'Hiragino Sans GB',
  'Microsoft YaHei',
  'Noto Sans CJK SC',
  'Source Han Sans SC',
  'sans-serif',
];

async function expectNoHorizontalOverflow(loc: Locator, label: string): Promise<void> {
  await expect(loc).toBeVisible();
  const metrics = await loc.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
  }));
  expect(
    metrics.scrollWidth,
    `${label} horizontal overflow (${metrics.scrollWidth} > ${metrics.clientWidth})`,
  ).toBeLessThanOrEqual(metrics.clientWidth + 1);
}

async function expectNoStageOverlayOverlap(page: Page): Promise<string[]> {
  const parts: [string, Locator][] = [
    ['zoom HUD', page.locator('.zoom-hud')],
    [
      'original label',
      page.locator('.preview-pane:not(.compare-pane) .divider-labels > span').first(),
    ],
    [
      'result label',
      page.locator('.preview-pane:not(.compare-pane) .divider-labels > span').last(),
    ],
    ['note chip', page.locator('.comparison-note')],
    ['update notice', page.locator('.update-notice')],
  ];
  const found: { name: string; box: { x: number; y: number; width: number; height: number } }[] =
    [];
  for (const [name, locator] of parts) {
    if ((await locator.count()) === 0 || !(await locator.first().isVisible())) continue;
    const box = await locator.first().boundingBox();
    if (box) found.push({ name, box });
  }
  for (let i = 0; i < found.length; i++) {
    for (let j = i + 1; j < found.length; j++) {
      const a = found[i].box;
      const b = found[j].box;
      const apart =
        a.x + a.width <= b.x ||
        b.x + b.width <= a.x ||
        a.y + a.height <= b.y ||
        b.y + b.height <= a.y;
      expect(apart, `${found[i].name} and ${found[j].name} overlap`).toBe(true);
    }
  }
  return found.map((entry) => entry.name);
}

test('Accessibility tab persists Lexend (Labs) across reload with HelpTip and Labs note', async ({
  page,
}) => {
  await openApp(page, withOutputs);
  await emit(page, 'native-menu-action', 'app.settings');
  const dialog = page.getByRole('dialog', { name: 'Settings' });

  await dialog.getByRole('tab', { name: 'Accessibility' }).click();
  const fontSelect = dialog.getByLabel('Font', { exact: true });
  await expect(fontSelect).toHaveValue('plex');
  await expect(dialog.locator('#settings-interface-font-labs-desc')).toHaveCount(0);

  await fontSelect.selectOption('lexend');
  await expect(page.locator('html')).toHaveAttribute('data-font', 'lexend');
  await expect(dialog.locator('#settings-interface-font-labs-desc')).toContainText(
    'Not fully tested yet',
  );

  await dialog.getByRole('button', { name: 'About Font' }).click();
  await expect(dialog.getByRole('tooltip')).toContainText('Lexend');
  await page.keyboard.press('Escape');

  await page.evaluate(() => document.fonts.ready);
  const family = await page.evaluate(() => getComputedStyle(document.documentElement).fontFamily);
  expect(family).toContain('Lexend Var');
  let cursor = -1;
  for (const fallback of CJK_FALLBACKS) {
    const idx = family.indexOf(fallback);
    expect(idx, `missing ${fallback} in ${family}`).toBeGreaterThan(cursor);
    cursor = idx;
  }

  await page.reload();
  await expect(page.locator('.app-shell')).not.toHaveClass(/booting/);
  await expect(page.locator('html')).toHaveAttribute('data-font', 'lexend');
});

test('Lexend layout guard: no overlaps or overflow in main window and Settings at 1024x700 and 1280x800', async ({
  page,
}) => {
  for (const [width, height] of [
    [1024, 700],
    [1280, 800],
  ] as const) {
    await page.setViewportSize({ width, height });
    await openApp(page, {
      ...withEdit,
      photos: 3,
      update: '0.3.9',
      settings: { ...withEdit.settings, interface_font: 'lexend' },
    });
    await expect(page.locator('html')).toHaveAttribute('data-font', 'lexend');
    await page.evaluate(() => document.fonts.ready);

    // Stage overlays stay clear of one another.
    await showPane(page, 'preview');
    await expect(page.locator('.divider-labels')).toBeVisible();
    await page.getByRole('application', { name: 'Media comparison canvas' }).hover();
    await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
    const names = await expectNoStageOverlayOverlap(page);
    expect(names).toContain('zoom HUD');
    expect(names).toContain('result label');

    // Preview header has no overflow or overlapping children.
    const headerOverflow = await page.locator('.preview-header').evaluate((el) => {
      const hr = el.getBoundingClientRect();
      const kids = [...el.children]
        .filter((child) => {
          const cs = getComputedStyle(child);
          const r = child.getBoundingClientRect();
          return cs.display !== 'none' && r.width > 0.5 && r.height > 0.5;
        })
        .map((child) => child.getBoundingClientRect());
      const rightOverflow = kids.some((r) => r.right > hr.right + 1);
      let overlaps = false;
      for (let i = 0; i < kids.length; i++) {
        for (let j = i + 1; j < kids.length; j++) {
          const ix = Math.min(kids[i].right, kids[j].right) - Math.max(kids[i].left, kids[j].left);
          const iy = Math.min(kids[i].bottom, kids[j].bottom) - Math.max(kids[i].top, kids[j].top);
          if (ix > 1 && iy > 1) overlaps = true;
        }
      }
      return el.scrollWidth > el.clientWidth + 1 || rightOverflow || overlaps;
    });
    expect(headerOverflow, `preview header overflow at ${width}x${height}`).toBe(false);

    // Enhance panel controls do not clip.
    await showPane(page, 'enhance');
    const clippedControls = await page
      .locator('.enhance-pane')
      .locator('.upscale-model-name-text, .panel-label, .seg-inline button, .fix-name')
      .evaluateAll((els) =>
        els
          .filter((el) => (el as HTMLElement).offsetParent && el.scrollWidth > el.clientWidth + 1)
          .map((el) => ({
            text: el.textContent?.trim(),
            scrollWidth: el.scrollWidth,
            clientWidth: el.clientWidth,
          })),
      );
    expect(clippedControls, `clipped Enhance controls at ${width}x${height}`).toEqual([]);

    // Settings Accessibility and Appearance panels have no horizontal overflow.
    await emit(page, 'native-menu-action', 'app.settings');
    const dialog = page.getByRole('dialog', { name: 'Settings' });
    await expectNoHorizontalOverflow(dialog.locator('.settings-rail'), `settings rail ${width}`);
    await dialog.getByRole('tab', { name: 'Appearance' }).click();
    await expectNoHorizontalOverflow(
      dialog.locator('#settings-panel-appearance'),
      `appearance panel ${width}`,
    );
    await dialog.getByRole('tab', { name: 'Accessibility' }).click();
    await expectNoHorizontalOverflow(
      dialog.locator('#settings-panel-accessibility'),
      `accessibility panel ${width}`,
    );
    await page.keyboard.press('Escape');
  }
});

test('Lexend at 150% keeps Applies to and its help target clear of the scope control', async ({
  page,
}) => {
  await openApp(page, {
    ...ready,
    photos: 2,
    settings: { ...ready.settings, interface_font: 'lexend', interface_scale: 150 },
  });
  await page.evaluate(() => document.fonts.ready);
  await showPane(page, 'enhance');
  const scopeRow = page.locator('.panel-row.scope-row');
  await expect(scopeRow).toBeVisible();
  const bounds = await scopeRow.evaluate((row) => {
    const label = row.querySelector('.panel-label')!.getBoundingClientRect();
    const tip = row.querySelector('.help-tip')!.getBoundingClientRect();
    const sw = row.querySelector('.scope-switch')!.getBoundingClientRect();
    return { labelRight: label.right, tipLeft: tip.left, tipRight: tip.right, switchLeft: sw.left };
  });
  expect(bounds.labelRight).toBeLessThanOrEqual(bounds.tipLeft + 1);
  expect(bounds.tipRight).toBeLessThanOrEqual(bounds.switchLeft);
});

test('Settings in zh-CN sets html lang="zh-Hans", CJK font fallbacks, and renders cleanly', async ({
  page,
}, testInfo) => {
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, language: 'zh-CN', interface_font: 'lexend' },
  });
  await expect(page.locator('html')).toHaveAttribute('lang', 'zh-Hans');
  await page.evaluate(() => document.fonts.ready);

  const family = await page.evaluate(() => getComputedStyle(document.documentElement).fontFamily);
  let cursor = -1;
  for (const fallback of CJK_FALLBACKS) {
    const idx = family.indexOf(fallback);
    expect(idx, `missing ${fallback} in ${family}`).toBeGreaterThan(cursor);
    cursor = idx;
  }

  await emit(page, 'native-menu-action', 'app.settings');
  const dialog = page.getByRole('dialog');
  await dialog.locator('#settings-tab-accessibility').click();
  await expect(dialog.locator('#settings-panel-accessibility')).toContainText('辅助功能');
  await expect(dialog.locator('#settings-panel-accessibility')).toContainText('色盲友好配色');
  await expect(dialog.locator('#settings-panel-accessibility')).toContainText(
    '尚未完全测试：部分界面排版可能出现偏移。',
  );
  await expectNoHorizontalOverflow(
    dialog.locator('#settings-panel-accessibility'),
    'zh-CN accessibility panel',
  );

  const shotPath =
    process.env.ZH_SETTINGS_SHOT || testInfo.outputPath('settings-accessibility-zh-cn.png');
  await page.screenshot({ path: shotPath });
});
