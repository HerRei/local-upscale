import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { emit } from './fake-host';
import { ready, withEdit, withOutputs } from './fixtures';

// At the bottom of the stage live the zoom HUD, the result's label chip, the Original's label
// chip, the preview note chip and the docked update notice. None of them may cover another.

const SIZES = [
  [880, 640],
  [1380, 860],
] as const;

async function boxes(page: Page) {
  const found: { name: string; box: { x: number; y: number; width: number; height: number } }[] =
    [];
  const parts: [string, Locator][] = [
    ['zoom HUD', page.locator('.zoom-hud')],
    ['compare label 1', page.locator('.compare-pane .divider-labels > span').first()],
    ['compare label 2', page.locator('.compare-pane .divider-labels > span').last()],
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
  for (const [name, locator] of parts) {
    if ((await locator.count()) === 0 || !(await locator.first().isVisible())) continue;
    const box = await locator.first().boundingBox();
    if (box) found.push({ name, box });
  }
  return found;
}

async function expectNoOverlap(page: Page) {
  const found = await boxes(page);
  for (let i = 0; i < found.length; i++)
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
  return found.map((entry) => entry.name);
}

for (const [width, height] of SIZES)
  for (const [name, scenario] of [
    ['a result', { ...withEdit, outputs: { 1: [{ id: 'span', label: 'SPAN ×4' }] } }],
    ['an edit result', withEdit],
    ['a result with the update notice', { ...withEdit, update: '0.3.9' }],
  ] as const)
    test(`stage overlays do not overlap: ${name} at ${width} px`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await openApp(page, scenario);
      await showPane(page, 'preview');
      await expect(page.locator('.divider-labels')).toBeVisible();
      const canvas = page.getByRole('application', { name: 'Media comparison canvas' });
      await canvas.hover();
      await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
      const names = await expectNoOverlap(page);
      expect(names).toContain('zoom HUD');
      expect(names).toContain('result label');
    });

const SHOTS = process.env.OVERLAP_SHOTS ?? '';

for (const [width, height] of SIZES)
  test(`a differently framed edit keeps its note chip clear of the zoom HUD at ${width} px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    await openApp(page, {
      ...withEdit,
      outputs: { 1: [{ id: 'edit', label: 'Qwen Edit', edit: { width: 512, height: 512 } }] },
    });
    await showPane(page, 'preview');
    await expect(page.locator('.comparison-note')).toBeVisible();
    await page.getByRole('application', { name: 'Media comparison canvas' }).hover();
    await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
    expect(await expectNoOverlap(page)).toContain('note chip');
  });

for (const [width, height] of SIZES)
  test(`Compare keeps its labels clear of the zoom HUD at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openApp(page, withOutputs);
    const toMedia = page
      .getByRole('navigation', { name: 'Workspace' })
      .getByRole('button', { name: /^Media/ });
    if (await toMedia.isVisible()) await toMedia.click();
    await page.getByRole('tab', { name: /^Outputs/ }).click();
    await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
    await page.getByRole('checkbox', { name: 'HAT-S ×4, Alpine lake 1.jpg' }).check();
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await page.getByRole('slider', { name: /Divider between slot 1 and slot 2/ }).waitFor();
    await page.locator('.compare-pane').hover();
    await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
    const names = await expectNoOverlap(page);
    expect(names).toContain('zoom HUD');
    expect(names).toContain('compare label 1');
  });

test('screenshot of an edit result at 1380 with the zoom control visible', async ({ page }) => {
  test.skip(!SHOTS, 'only when looking at it');
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, withEdit);
  await page.getByRole('application', { name: 'Media comparison canvas' }).hover();
  await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
  await page.screenshot({ path: `${SHOTS}/edit-1380-zoom-hud.png` });
});

// The comparison preview's pill sits over the photo square. It must stay inside the canvas and
// clear of the zoom bar at the bottom and any step label.
const compareScenario = {
  ...ready,
  features: [...(ready.features ?? []), 'patch_preview'],
  installed: ['localsr_quick_x4_v1', 'denoise_realplksr_1x', 'scunet_color_real_psnr'],
  settings: {
    ...ready.settings,
    output_scale: 4,
    fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    fixes: ['noise'],
  },
};

async function openNoiseComparePill(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  const later = page.getByRole('button', { name: 'Not now' });
  if (await later.isVisible()) await later.click();
  const noise = page
    .getByRole('group', { name: 'Clean up' })
    .getByRole('checkbox', { name: 'Noise', exact: true });
  const trigger = noise.locator('../..').locator('.fix-value');
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') await trigger.click();
  await page
    .getByRole('group', { name: 'Noise options' })
    .getByRole('button', { name: /^(All \d+ models|Open in library)…$/ })
    .click();
  const library = page.getByRole('dialog', { name: 'Model library' });
  await library.getByRole('button', { name: /^SCUNet Color/ }).click();
  await library.getByRole('button', { name: 'Try on this photo' }).click();
  await expect(library).toHaveCount(0);
  await showPane(page, 'preview');
}

for (const [width, height] of SIZES)
  test(`the comparison preview pill stays inside the canvas and clear of the zoom bar at ${width} px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    await openApp(page, compareScenario);
    await openNoiseComparePill(page);
    const pill = page.getByRole('group', { name: 'Preview square controls' });
    await expect(pill).toBeVisible();
    await expect(pill.getByRole('radiogroup', { name: 'Compare models' })).toBeVisible();
    const canvas = page.getByRole('application', { name: 'Media comparison canvas' });
    await canvas.hover();
    await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
    const pillBox = await pill.boundingBox();
    const well = await page.locator('.canvas-well').boundingBox();
    expect(pillBox && well).toBeTruthy();
    // Inside the canvas, and compact so the photo stays in view.
    expect(pillBox!.x).toBeGreaterThanOrEqual(well!.x - 1);
    expect(pillBox!.x + pillBox!.width).toBeLessThanOrEqual(well!.x + well!.width + 1);
    expect(pillBox!.y).toBeGreaterThanOrEqual(well!.y - 1);
    expect(pillBox!.height).toBeLessThan(well!.height / 3);
    for (const [label, locator] of [
      ['zoom HUD', page.locator('.zoom-hud')],
      ['step label', page.locator('.step-label')],
    ] as const) {
      if ((await locator.count()) === 0 || !(await locator.first().isVisible())) continue;
      const other = (await locator.first().boundingBox())!;
      const apart =
        pillBox!.y + pillBox!.height <= other.y ||
        other.y + other.height <= pillBox!.y ||
        pillBox!.x + pillBox!.width <= other.x ||
        other.x + other.width <= pillBox!.x;
      expect(apart, `the preview pill and the ${label} overlap`).toBe(true);
    }
  });

test('an open tip in the Clean up list does not cover the row below its ?', async ({ page }) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, ready);
  await showPane(page, 'enhance');
  const later = page.getByRole('button', { name: 'Not now' });
  if (await later.isVisible()) await later.click();
  const rows = page.locator('.fix-list .fix-row');
  await expect(rows.nth(1)).toBeVisible();
  const trigger = rows.nth(0).locator('.help-tip');
  await trigger.hover();
  const tip = rows.nth(0).locator('.help-tip-text');
  await expect(tip).toBeVisible();
  const tipBox = (await tip.boundingBox())!;
  const belowBox = (await rows.nth(1).boundingBox())!;
  expect(tipBox.y + tipBox.height).toBeLessThanOrEqual(belowBox.y + 1);
});

test('moving straight down a column of ? triggers switches from A to B without entering A’s tip', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1380, height: 860 });
  await openApp(page, ready);
  await showPane(page, 'enhance');
  const later = page.getByRole('button', { name: 'Not now' });
  if (await later.isVisible()) await later.click();

  // Left "?" column in Enhance top rows: Task tip opens below, right beside Applies to's "?".
  const panelRows = page.locator('.top-section .panel-row');
  await expect(panelRows.nth(1)).toBeVisible();
  const trigA = panelRows.nth(0).locator('.help-tip');
  const trigB = panelRows.nth(1).locator('.help-tip');
  const tipA = panelRows.nth(0).locator('.help-tip-text');
  const tipB = panelRows.nth(1).locator('.help-tip-text');

  await trigA.hover();
  await expect(tipA).toBeVisible();
  const boxA = (await trigA.boundingBox())!;
  const boxB = (await trigB.boundingBox())!;
  const tipABox = (await tipA.boundingBox())!;
  expect(tipABox.x).toBeGreaterThanOrEqual(boxA.x + boxA.width);

  await page.mouse.move(boxB.x + boxB.width / 2, boxB.y + boxB.height / 2, { steps: 10 });
  await expect(tipB).toBeVisible();
  await expect(tipA).toBeHidden();

  // Right "?" column in Clean up rows: moving straight down from first fix "?" to second switches.
  const fixRows = page.locator('.fix-list .fix-row');
  await expect(fixRows.nth(1)).toBeVisible();
  const fixTrigA = fixRows.nth(0).locator('.help-tip');
  const fixTrigB = fixRows.nth(1).locator('.help-tip');
  const fixTipA = fixRows.nth(0).locator('.help-tip-text');
  const fixTipB = fixRows.nth(1).locator('.help-tip-text');

  await fixTrigA.hover();
  await expect(fixTipA).toBeVisible();
  const fixBoxA = (await fixTrigA.boundingBox())!;
  const fixBoxB = (await fixTrigB.boundingBox())!;
  const fixTipABox = (await fixTipA.boundingBox())!;
  expect(fixTipABox.x + fixTipABox.width).toBeLessThanOrEqual(fixBoxA.x);

  await page.mouse.move(fixBoxB.x + fixBoxB.width / 2, fixBoxB.y + fixBoxB.height / 2, {
    steps: 10,
  });
  await expect(fixTipB).toBeVisible();
  await expect(fixTipA).toBeHidden();
});

test('no overlaps at 1024 × 700 and 1280 × 800 with the legible font', async ({ page }) => {
  for (const [width, height] of [
    [1024, 700],
    [1280, 800],
  ] as const) {
    await page.setViewportSize({ width, height });
    await openApp(page, {
      ...withEdit,
      update: '0.3.9',
      settings: { ...withEdit.settings, interface_font: 'legible' },
    });
    await expect(page.locator('html')).toHaveAttribute('data-font', 'legible');
    await page.evaluate(() => document.fonts.ready);
    const family = await page.evaluate(() => getComputedStyle(document.documentElement).fontFamily);
    expect(family).toContain('Atkinson Hyperlegible Next');
    await showPane(page, 'preview');
    await expect(page.locator('.divider-labels')).toBeVisible();
    await page.getByRole('application', { name: 'Media comparison canvas' }).hover();
    await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
    const names = await expectNoOverlap(page);
    expect(names).toContain('zoom HUD');
    expect(names).toContain('result label');
  }
});

test('no overlaps at 1024 × 700 and 1280 × 800 at 150% interface text scale', async ({ page }) => {
  for (const [width, height] of [
    [1024, 700],
    [1280, 800],
  ] as const) {
    await page.setViewportSize({ width, height });
    await openApp(page, {
      ...withEdit,
      update: '0.3.9',
      settings: { ...withEdit.settings, interface_scale: 150 },
    });
    await page.evaluate(() => document.fonts.ready);
    await showPane(page, 'preview');
    await expect(page.locator('.divider-labels')).toBeVisible();
    await page.getByRole('application', { name: 'Media comparison canvas' }).hover();
    await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
    const names = await expectNoOverlap(page);
    expect(names).toContain('zoom HUD');
    expect(names).toContain('result label');
  }
});

test.describe('H-3b width x scale matrix (1000/1024/1100 x 100/110/125)', () => {
  const cells = [
    { width: 1000, height: 700, scale: 100 as const, expectedLayout: 'wide' },
    { width: 1000, height: 700, scale: 110 as const, expectedLayout: 'drawer' },
    { width: 1000, height: 700, scale: 125 as const, expectedLayout: 'drawer' },
    { width: 1024, height: 700, scale: 100 as const, expectedLayout: 'wide' },
    { width: 1024, height: 700, scale: 110 as const, expectedLayout: 'wide' },
    { width: 1024, height: 700, scale: 125 as const, expectedLayout: 'drawer' },
    { width: 1100, height: 700, scale: 100 as const, expectedLayout: 'wide' },
    { width: 1100, height: 700, scale: 110 as const, expectedLayout: 'wide' },
    { width: 1100, height: 700, scale: 125 as const, expectedLayout: 'drawer' },
  ];

  for (const cell of cells) {
    test(`${cell.width}x${cell.height} @ ${cell.scale}%: ${cell.expectedLayout} with zero overlaps or clipped controls`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: cell.width, height: cell.height });
      await openApp(page, {
        ...withEdit,
        settings: { ...withEdit.settings, interface_scale: cell.scale },
      });
      await expect(page.locator('html')).toHaveAttribute('data-layout', cell.expectedLayout);

      // Viewer stage overlays and header never overlap or overflow.
      await showPane(page, 'preview');
      await expect(page.locator('.divider-labels')).toBeVisible();
      await page.getByRole('application', { name: 'Media comparison canvas' }).hover();
      await expect(page.locator('.zoom-hud')).toHaveCSS('opacity', '1');
      const names = await expectNoOverlap(page);
      expect(names).toContain('zoom HUD');
      expect(names).toContain('result label');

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
            const ix =
              Math.min(kids[i].right, kids[j].right) - Math.max(kids[i].left, kids[j].left);
            const iy =
              Math.min(kids[i].bottom, kids[j].bottom) - Math.max(kids[i].top, kids[j].top);
            if (ix > 1 && iy > 1) overlaps = true;
          }
        }
        return el.scrollWidth > el.clientWidth + 1 || rightOverflow || overlaps;
      });
      expect(headerOverflow, 'preview header overflow or item overlap').toBe(false);

      // Enhance panel controls (including Size segment Custom button) never clip.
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
      expect(clippedControls).toEqual([]);
    });
  }
});

test('Atkinson at 150% keeps Applies to and its help target clear of the scope control (R5-05)', async ({
  page,
}) => {
  await openApp(page, {
    ...ready,
    photos: 2,
    settings: { ...ready.settings, interface_font: 'legible', interface_scale: 150 },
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

test('pseudo-locale at 1024 keeps Media footer, tab counts, Settings, About, Update, and FFmpeg free of horizontal overflow (R5-08, R5-09)', async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem('localsr.i18n.pseudo', '1');
  });
  await openApp(page, {
    ...withEdit,
    photos: 3,
    update: '0.9.0',
    settings: { ...withEdit.settings, language: 'pseudo', interface_scale: 125 },
  });
  await showPane(page, 'media');

  // R5-08: Add folder stays clear of More and tab counts stay on the same line as their tab labels.
  const mediaMetrics = await page.locator('.media-pane').evaluate((pane) => {
    const tabs = [...pane.querySelectorAll('.pane-tabs [role="tab"]')].map((tab) => {
      const count = tab.querySelector('.tab-count')?.getBoundingClientRect();
      const firstText = [...tab.childNodes].find(
        (n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim(),
      );
      let labelRect: DOMRect | undefined;
      if (firstText) {
        const range = document.createRange();
        range.selectNodeContents(firstText);
        labelRect = range.getBoundingClientRect();
      }
      return {
        labelBottom: labelRect?.bottom ?? 0,
        countTop: count?.top ?? 0,
        countSameLine: !labelRect || !count || count.top < labelRect.bottom - 1,
      };
    });
    const actions = pane.querySelector('.media-actions')!;
    const buttons = [...actions.querySelectorAll<HTMLElement>('button')];
    const rects = buttons.map((b) => b.getBoundingClientRect());
    let overlap = false;
    for (let i = 0; i < rects.length; i++) {
      for (let j = i + 1; j < rects.length; j++) {
        const ix =
          Math.min(rects[i].right, rects[j].right) - Math.max(rects[i].left, rects[j].left);
        const iy =
          Math.min(rects[i].bottom, rects[j].bottom) - Math.max(rects[i].top, rects[j].top);
        if (ix > 1 && iy > 1) overlap = true;
      }
    }
    const overflow = buttons.some((b) => b.scrollWidth > b.clientWidth + 1);
    return {
      tabs,
      overlap,
      overflow,
      actionsOverflow: actions.scrollWidth > actions.clientWidth + 1,
    };
  });
  expect(mediaMetrics.tabs.every((t) => t.countSameLine)).toBe(true);
  expect(mediaMetrics.overlap).toBe(false);
  expect(mediaMetrics.overflow).toBe(false);
  expect(mediaMetrics.actionsOverflow).toBe(false);

  // R5-09: Settings General, About, Software update, FFmpeg notice, and Benchmark share have no horizontal overflow.
  const noOverflow = async (loc: Locator) => {
    await expect(loc).toBeVisible();
    const metrics = await loc.evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }));
    expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.clientWidth + 1);
  };

  await page.locator('.top-settings-btn').click();
  await noOverflow(page.locator('#settings-panel-general'));
  await page.keyboard.press('Escape');

  await emit(page, 'native-menu-action', 'open_about');
  await noOverflow(page.locator('.modal.about-modal'));
  await page.keyboard.press('Escape');

  await emit(page, 'native-menu-action', 'app.updates');
  await noOverflow(page.locator('.modal.update-dialog'));
  await noOverflow(page.locator('.modal.update-dialog p.detail').last());
  await page.keyboard.press('Escape');

  await emit(page, 'worker-message', {
    type: 'media_probe_failed',
    data: {
      reason: 'external_ffmpeg_required',
      media_path: '/Users/demo/Pictures/clip.mov',
    },
  });
  await noOverflow(page.locator('.modal.ffmpeg-notice'));
  await page.keyboard.press('Escape');
});

test('pseudo-locale at 1024 keeps Benchmark share confirmation free of horizontal overflow (R5-09)', async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem('localsr.i18n.pseudo', '1');
  });
  await openApp(page, {
    ...withOutputs,
    worker: 'ready',
    benchmark: 'finished',
    leaderboard: { entries: [] },
    settings: { ...withOutputs.settings, language: 'pseudo' },
  });
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.locator('.settings-sheet');
  await expect(settings).toBeVisible();
  await settings.locator('#settings-tab-benchmark').click();
  await settings
    .locator('.benchmark-share-btn, button')
    .filter({ hasText: /~.*…|Šĥåŕë/ })
    .first()
    .click();
  const dialog = page.locator('.modal.benchmark-upload-dialog');
  await expect(dialog).toBeVisible();
  const metrics = await dialog.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
  }));
  expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.clientWidth + 1);
});
