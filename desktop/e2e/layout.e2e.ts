import { expect, test, type Locator, type Page } from '@playwright/test';
import { classicScrollbars, contrastOnPage, isCompactLayout, openApp, showPane } from './app';
import { emit, hostCalls, refuse, type Scenario } from './fake-host';
import {
  grainy,
  photoTimes,
  qwenMac16,
  ready,
  sectionClip,
  upscale,
  video,
  windows,
  withEdit,
  withOutputs,
} from './fixtures';

// Geometry the pixel baselines only show indirectly: the pane headers form one line, and the
// centre header keeps its tabs, file name and view options in a single row.

/** Bottom of the rendered text of an element: equal bottoms mean one text line. */
const textBottom = (locator: Locator) =>
  locator.evaluate((element) => {
    const range = document.createRange();
    range.selectNodeContents(element);
    return range.getBoundingClientRect().bottom;
  });

/** Left and right edges of the rendered text inside an element. */
const textEdges = (locator: Locator) =>
  locator.evaluate((element) => {
    const range = document.createRange();
    range.selectNodeContents(element);
    const rect = range.getBoundingClientRect();
    return { left: rect.left, right: rect.right, bottom: rect.bottom };
  });

const box = async (locator: Locator) => (await locator.boundingBox())!;

async function centreHeader(page: Page) {
  const header = page.locator('.preview-header');
  return { header, name: header.locator('.header-file') };
}

test.describe('pane headers', () => {
  test('share one height and one text line in the wide layout', async ({ page }) => {
    await openApp(page, ready);
    test.skip(await isCompactLayout(page), 'only the wide layout shows all three');
    const { header, name } = await centreHeader(page);
    const enhance = page.getByRole('heading', { name: 'Enhance' });
    const enhanceRow = page.locator('.enhance-pane > .pane-heading');
    expect((await box(header)).height).toBe((await box(enhanceRow)).height);
    expect(Math.abs((await textBottom(name)) - (await textBottom(enhance)))).toBeLessThan(1);
    const isMac = await page.evaluate(() => /Mac/.test(navigator.platform));
    const mediaTabs = await page.locator('html').getAttribute('data-media-tabs');
    // On a Mac with stacked tabs (Media < 264 px or >= 125%), tabs sit below the clear strip.
    if (isMac && mediaTabs !== 'inline') return;
    const inputs = page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Inputs/ });
    const mediaRow = page.locator('.media-pane > .pane-heading');
    expect((await box(mediaRow)).height).toBe((await box(enhanceRow)).height);
    expect(Math.abs((await textBottom(inputs)) - (await textBottom(enhance)))).toBeLessThan(1.5);
  });

  test('start the Media tabs where its title was, or clear of traffic lights when inline on Mac', async ({
    page,
  }) => {
    await openApp(page, ready);
    const inputs = page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Inputs/ });
    const left = await inputs.evaluate((element) => {
      const range = document.createRange();
      range.selectNodeContents(element);
      return range.getBoundingClientRect().left;
    });
    const isMac = await page.evaluate(() => /Mac/.test(navigator.platform));
    const mediaTabs = await page.locator('html').getAttribute('data-media-tabs');
    if (isMac && !(await isCompactLayout(page)) && mediaTabs === 'inline') {
      expect(left).toBeGreaterThan(70);
    } else {
      expect(Math.round(left)).toBe(16);
    }
  });

  test('on a Mac in the wide layout the tabs align inline when wide enough and stack below the clear strip at 125%', async ({
    page,
  }, info) => {
    test.skip(info.project.use.viewport!.width < 1280, 'checks inline 1440/1280 and stacked 125%');
    await openApp(page, ready);
    test.skip(!(await page.evaluate(() => /Mac/.test(navigator.platform))), 'a Mac only');
    const row = await box(page.locator('.media-pane > .pane-heading'));
    await expect(page.getByRole('button', { name: 'Add Media…' })).toHaveCount(0);
    await expect(
      page.locator('.media-actions').getByRole('button', { name: 'Add files…' }),
    ).toBeVisible();
    const tabs = await box(page.getByRole('tablist', { name: 'Media' }));
    const media = await box(page.locator('.media-pane'));
    expect(Math.round(row.height)).toBe(52);
    expect(tabs.y + tabs.height).toBeLessThanOrEqual(row.y + 52);
    expect(tabs.x).toBeGreaterThan(70);
    expect(tabs.x + tabs.width).toBeLessThanOrEqual(media.x + media.width + 0.5);

    // At 125% text scale the clear strip stays and the tabs sit below, level with the list content.
    await openApp(page, { ...ready, settings: { ...ready.settings, interface_scale: 125 } });
    const stackedRow = await box(page.locator('.media-pane > .pane-heading'));
    const strip = await box(page.locator('.preview-header'));
    const stackedTabs = await box(page.getByRole('tablist', { name: 'Media' }));
    expect(stackedTabs.y).toBeGreaterThanOrEqual(stackedRow.y + strip.height);
    const inputs = page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Inputs/ });
    const textLeft = await inputs.evaluate((element) => {
      const range = document.createRange();
      range.selectNodeContents(element);
      return range.getBoundingClientRect().left;
    });
    const listLeft = await page
      .locator('.media-row .thumb')
      .first()
      .evaluate((element) => element.getBoundingClientRect().left);
    expect(Math.round(textLeft)).toBe(Math.round(listLeft));
  });

  test('on Windows in the wide layout the tabs occupy the 52 px header row with no top add button', async ({
    page,
  }) => {
    await openApp(page, windows);
    test.skip(await isCompactLayout(page), 'the wide layout only');
    const row = await box(page.locator('.media-pane > .pane-heading'));
    expect(row.height).toBe(52);
    const tabs = await box(page.getByRole('tablist', { name: 'Media' }));
    await expect(page.getByRole('button', { name: 'Add Media…' })).toHaveCount(0);
    await expect(
      page.locator('.media-actions').getByRole('button', { name: 'Add files…' }),
    ).toBeVisible();
    expect(tabs.y).toBeGreaterThanOrEqual(row.y);
    expect(tabs.y + tabs.height).toBeLessThanOrEqual(row.y + 52);
  });

  test('keeps the centre header on one row without pane tabs in Preview and Compare', async ({
    page,
  }) => {
    await openApp(page, {
      ...withEdit,
      outputs: {
        1: [
          { id: 'span', label: 'SPAN ×4' },
          { id: 'hat', label: 'HAT-S ×4' },
        ],
      },
    });
    await showPane(page, 'preview');
    const { header, name } = await centreHeader(page);
    await expect(header.getByRole('tablist', { name: 'Main pane' })).toHaveCount(0);
    const row = await box(header);
    expect(row.height).toBe(52);
    if (row.width >= 560) {
      const previewLastWordRight = (await textEdges(header.getByRole('button', { name: '1:1' })))
        .right;
      expect(Math.round(row.x + row.width - previewLastWordRight)).toBe(16);
    } else {
      await expect(header.locator('.viewer-zoom-header')).toBeHidden();
    }

    await showPane(page, 'media');
    await page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    await expect(page.getByText('Tick two to compare')).toBeVisible();
    for (const label of ['Original', 'HAT-S ×4'])
      await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    const compareHeader = page.locator('.compare-header');
    const compareRow = await box(compareHeader);
    await expect(compareHeader.getByRole('tablist', { name: 'Main pane' })).toHaveCount(0);
    const views = compareHeader.getByRole('radiogroup', { name: 'Compare layout' });
    const done = compareHeader.getByRole('button', { name: 'Done' });
    await expect(views).toBeVisible();
    await expect(done).toBeVisible();
    const firstSlotBox = await box(page.locator('.compare-slots .compare-slot').first());
    expect(Math.round(firstSlotBox.x - compareRow.x)).toBe(16);

    const inRow = async (parts: Locator[]) => {
      let left = compareRow.x;
      for (const part of parts) {
        const { x, y, height } = await box(part);
        expect(y).toBeGreaterThanOrEqual(compareRow.y);
        expect(y + height).toBeLessThanOrEqual(compareRow.y + compareRow.height);
        expect(x).toBeGreaterThanOrEqual(left);
        left = x;
      }
    };
    await inRow([compareHeader.locator('.compare-names'), views, done]);
    expect(name).toBeTruthy();
  });
});

/** WCAG contrast of an element's text against its own background laid over its parent's. */
const contrast = (locator: Locator) =>
  locator.evaluate((element) => {
    const rgba = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
    const own = rgba(getComputedStyle(element).backgroundColor);
    const under = rgba(getComputedStyle(element.closest('.toolbar')!).backgroundColor);
    const alpha = own[3] ?? 1;
    const back = under.slice(0, 3).map((c, i) => own[i] * alpha + c * (1 - alpha));
    const fore = rgba(getComputedStyle(element).color);
    const lum = (rgb: number[]) =>
      rgb
        .map((c) => c / 255)
        .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
        .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    const [hi, lo] = [lum(fore), lum(back)].sort((a, b) => b - a);
    return (hi + 0.05) / (lo + 0.05);
  });

test('the narrow window switch is a row of words with a readable count', async ({ page }, info) => {
  test.skip(info.project.use.viewport!.width >= 1280, 'the switch shows only in narrow windows');
  await page.setViewportSize({ width: 960, height: 700 });
  await openApp(page, ready);
  const nav = page.getByRole('navigation', { name: 'Workspace' });
  await expect(nav.getByRole('button', { name: 'Viewer', exact: true })).toBeVisible();
  await expect(nav.getByRole('button', { name: 'Preview' })).toHaveCount(0);
  const boxed = await nav.evaluate((element) => {
    const style = getComputedStyle(element);
    return style.borderTopStyle !== 'none' || style.backgroundColor !== 'rgba(0, 0, 0, 0)';
  });
  expect(boxed).toBe(false);
  // The Media page button only shows below 920 px; its colours apply at every width.
  expect(await contrast(nav.locator('button').first().locator('span'))).toBeGreaterThanOrEqual(4.5);
});

test('the Media pane has no Process line', async ({ page }) => {
  await openApp(page, { ...ready, photos: 3 });
  await showPane(page, 'media');
  await expect(page.locator('.process-scope')).toHaveCount(0);
  await expect(page.locator('.media-pane').getByText('Process', { exact: true })).toHaveCount(0);
  const overflow = await page
    .locator('.media-pane')
    .evaluate((pane) => pane.scrollWidth - pane.clientWidth);
  expect(overflow).toBe(0);
});

test('while a queue runs the bar keeps its cancel buttons inside and shows no scope buttons', async ({
  page,
}) => {
  for (const size of [
    { width: 880, height: 640 },
    { width: 1380, height: 860 },
  ]) {
    await page.setViewportSize(size);
    await openApp(page, { ...ready, photos: 7, running: true });
    const bar = page.locator('.status-bar');
    await expect(bar.getByRole('button', { name: 'Cancel all' })).toBeVisible();
    await expect(bar.getByRole('button', { name: 'Upscale this one' })).toHaveCount(0);
    const barBox = await box(bar);
    for (const button of await bar.locator('.status-actions button').all()) {
      const rect = await box(button);
      expect(rect.x + rect.width).toBeLessThanOrEqual(barBox.x + barBox.width);
    }
  }
});

test.describe('status bar start buttons', () => {
  // With a finished result Reveal and Open sit beside the two start buttons; the pending
  // download makes the primary label its longest.
  const scenarios = {
    'a finished result': { ...withOutputs, worker: 'ready' as const, finished: true, photos: 7 },
    'a finished result and a download': {
      ...withOutputs,
      worker: 'ready' as const,
      finished: true,
      photos: 7,
      installed: [] as string[],
    },
  };
  for (const [name, scenario] of Object.entries(scenarios)) {
    for (const size of [
      { width: 880, height: 640 },
      { width: 1380, height: 860 },
    ]) {
      test(`${name} at ${size.width} x ${size.height}: the buttons stay apart and inside`, async ({
        page,
      }) => {
        await page.setViewportSize(size);
        await openApp(page, scenario);
        const bar = page.locator('.status-bar');
        const buttons = bar.locator(
          '.status-actions > button, .status-actions > .more-menu > button',
        );
        await expect(bar.getByRole('button', { name: 'Upscale this one' })).toBeVisible();
        const revealBtn = bar.getByRole('button', { name: /^Show in / });
        const openBtn = bar.getByRole('button', { name: 'Open', exact: true });
        const moreBtn = bar.getByRole('button', { name: 'More actions' });
        await expect(revealBtn).toBeVisible();
        await expect(openBtn).toBeVisible();
        await expect(moreBtn).toBeVisible();
        const barBox = await box(bar);
        const text = await box(bar.locator('.status-copy'));
        const rects = [];
        for (const button of await buttons.all()) rects.push(await box(button));
        for (const [index, rect] of rects.entries()) {
          expect(rect.x).toBeGreaterThanOrEqual(barBox.x);
          expect(rect.x + rect.width).toBeLessThanOrEqual(barBox.x + barBox.width);
          expect(rect.y).toBeGreaterThanOrEqual(barBox.y);
          expect(rect.y + rect.height).toBeLessThanOrEqual(barBox.y + barBox.height + 0.5);
          if (index > 0) {
            const before = rects[index - 1];
            expect(rect.x).toBeGreaterThanOrEqual(before.x + before.width);
          }
          // The status text ends before the first button starts.
          expect(text.x + text.width).toBeLessThanOrEqual(rects[0].x + 0.5);
        }
        // More sits after Open; one row of equal height; the primary is the rightmost.
        const open2 = await box(openBtn);
        const moreBox = await box(moreBtn);
        expect(moreBox.x).toBeGreaterThanOrEqual(open2.x + open2.width);
        expect(new Set(rects.map((rect) => Math.round(rect.height))).size).toBe(1);
        const last = await buttons.last().textContent();
        expect(last).toMatch(/all 7$/);
        // The gap between the two starts is the gap between Show in Finder and Open;
        // from 1024 px More keeps 8 px of extra room before the start buttons.
        const reveal = await box(revealBtn);
        const one = await box(bar.getByRole('button', { name: 'Upscale this one' }));
        const all = rects[rects.length - 1];
        const baseGap = Math.round(open2.x - (reveal.x + reveal.width));
        expect(Math.round(all.x - (one.x + one.width))).toBe(baseGap);
        expect(Math.round(one.x - (moreBox.x + moreBox.width))).toBe(
          size.width >= 1024 ? baseGap + 8 : baseGap,
        );
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
          size.width,
        );
        // Saving a copy at 880 px keeps the note inside the 54 px bar without overlapping buttons.
        await moreBtn.click();
        await bar.getByRole('menuitem', { name: 'Save as…' }).click();
        const note = bar.getByRole('status').filter({ hasText: 'Saved a copy as' });
        await expect(note).toBeVisible();
        const noteBox = await box(note);
        const afterBarBox = await box(bar);
        expect(Math.round(afterBarBox.height)).toBe(54);
        expect(noteBox.x + noteBox.width).toBeLessThanOrEqual(rects[0].x + 0.5);
        expect(noteBox.y + noteBox.height).toBeLessThanOrEqual(
          afterBarBox.y + afterBarBox.height + 0.5,
        );
      });
    }
  }
});

test.describe('D-8 reserved primary Start button width', () => {
  const cases = [
    { name: 'upscale', task: 'upscale' as const, one: 'Upscale', all: 'Upscale all 2' },
    { name: 'restore', task: 'denoise' as const, one: 'Restore', all: 'Restore all 2' },
    { name: 'edit', task: 'edit' as const, one: 'Edit', all: 'Edit all 2' },
  ];

  for (const entry of cases) {
    test(`${entry.name}: identical Start width between 1 and 2 files, and 54 px bar on run`, async ({
      page,
    }) => {
      const base =
        entry.task === 'edit'
          ? {
              ...ready,
              task: 'edit' as const,
              features: ['image_edit'],
              editRuntime: '/fixture/sd-cli',
              settings: { edit_model_id: 'flux2_klein_4b_q4_0' },
              installed: ['flux2_klein_4b_q4_0'],
            }
          : { ...ready, task: entry.task };

      await openApp(page, { ...base, photos: 1 });
      const bar = page.locator('.status-bar');
      const oneBtn = bar.getByRole('button', { name: entry.one, exact: true });
      await expect(oneBtn).toBeVisible();
      const oneWidth = Math.round((await box(oneBtn)).width);
      expect(Math.round((await box(bar)).height)).toBe(54);

      await openApp(page, { ...base, photos: 2 });
      const allBtn = bar.getByRole('button', { name: entry.all, exact: true });
      await expect(allBtn).toBeVisible();
      const allWidth = Math.round((await box(allBtn)).width);
      expect(allWidth).toBe(oneWidth);
      expect(Math.round((await box(bar)).height)).toBe(54);

      await openApp(page, { ...base, photos: 2, running: true });
      await expect(bar.getByRole('button', { name: 'Cancel all' })).toBeVisible();
      expect(Math.round((await box(bar)).height)).toBe(54);
    });
  }
});

test('the update notice stays clear of the welcome note', async ({ page }) => {
  await openApp(page, { ...withOutputs, welcome: true, update: '0.3.9' });
  const notice = page.getByRole('status').filter({ hasText: 'LocalSR 0.3.9 is available' });
  await expect(notice).toBeVisible();
  const welcome = page.locator('.welcome-notice');
  await expect(welcome).toBeVisible();
  const card = await box(welcome);
  expect((await box(notice)).y + (await box(notice)).height).toBeLessThanOrEqual(card.y);
});

test('the update notice sits above the workspace', async ({ page }) => {
  await openApp(page, { ...withOutputs, update: '0.3.9' });
  const notice = page.getByRole('status').filter({ hasText: 'LocalSR 0.3.9 is available' });
  await expect(notice).toBeVisible();
  const card = await box(notice);
  const workspace = await box(page.locator('.workspace'));
  expect(Math.round(card.y + card.height)).toBe(Math.round(workspace.y));
});

test.describe('overflow and alignment', () => {
  const left = async (locator: Locator) => (await box(locator)).x;
  const right = async (locator: Locator) => {
    const b = await box(locator);
    return b.x + b.width;
  };

  test('a long unreadable name keeps Preview unavailable inside the stage, centred', async ({
    page,
  }) => {
    const name = `${'a'.repeat(176)}.jpeg`;
    await openApp(page, {
      ...ready,
      unreadable: { name, error: `Cannot open ${name}: the file ends unexpectedly.` },
    });
    await showPane(page, 'preview');
    const stage = await box(page.locator('.canvas-well'));
    const block = page.locator('.preview-error');
    await expect(block).toBeVisible();
    const b = await box(block);
    expect(b.x).toBeGreaterThanOrEqual(stage.x);
    expect(b.x + b.width).toBeLessThanOrEqual(stage.x + stage.width);
    expect(Math.abs(b.x + b.width / 2 - (stage.x + stage.width / 2))).toBeLessThan(2);
    const art = await box(block.locator('svg').first());
    expect(Math.abs(art.x + art.width / 2 - (stage.x + stage.width / 2))).toBeLessThan(2);
  });

  test('the Try others tip wraps inside its box', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.locator('.foot-plan').click();
    await page.getByRole('button', { name: 'About Try others' }).click();
    const tip = page.getByRole('tooltip').filter({ visible: true });
    const sizes = await tip.evaluate((node) => [node.scrollWidth, node.clientWidth]);
    expect(sizes[0]).toBeLessThanOrEqual(sizes[1]);
  });

  const advancedScenarios = {
    'Upscale on a Mac': { ...ready, settings: { ...ready.settings, output_format: 'heic' } },
    'Upscale on Windows': { ...windows, worker: 'ready' as const },
    Video: video,
    Edit: {
      ...upscale,
      task: 'edit',
      worker: 'ready' as const,
      features: ['image_edit'],
      settings: { edit_model_id: 'flux2_klein_4b_q4_0' },
      installed: ['flux2_klein_4b_q4_0'],
    },
  };

  for (const [name, scenario] of Object.entries(advancedScenarios)) {
    test(`Output or Advanced, ${name}: every tip wraps inside its box and the window`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: 880, height: 640 });
      await openApp(page, scenario);
      await showPane(page, 'enhance');
      const isEdit = name === 'Edit';
      if (isEdit) {
        await page.getByRole('button', { name: /^Advanced/ }).click();
      } else {
        await page.locator('.foot-output').click();
      }
      const column = await box(page.locator('.inspector-scroll'));
      const tips = page.locator(
        isEdit ? '.advanced-controls .help-tip' : '.enhance-pane .sheet .help-tip',
      );
      const count = await tips.count();
      expect(count).toBeGreaterThan(2);
      for (let index = 0; index < count; index++) {
        const tip = tips.nth(index);
        await tip.scrollIntoViewIfNeeded();
        const target = await box(tip);
        expect(
          Math.min(target.width, target.height),
          await tip.getAttribute('aria-label'),
        ).toBeGreaterThanOrEqual(24);
        await tip.click();
        const text = page.getByRole('tooltip').filter({ visible: true });
        await expect(text).toHaveCount(1);
        const label = await tip.getAttribute('aria-label');
        const [scroll, client] = await text.evaluate((node) => [
          node.scrollWidth,
          node.clientWidth,
        ]);
        expect(scroll, label).toBeLessThanOrEqual(client);
        const shown = await box(text);
        expect(shown.x, label).toBeGreaterThanOrEqual(column.x);
        expect(shown.x + shown.width, label).toBeLessThanOrEqual(column.x + column.width);
        expect(shown.y, label).toBeGreaterThanOrEqual(0);
        expect(shown.y + shown.height, label).toBeLessThanOrEqual(640);
        await page.keyboard.press('Escape');
      }
    });
  }

  test('Advanced: a tip beside a label leaves the select column and the Steps and Seed pair where they were', async ({
    page,
  }) => {
    await openApp(page, advancedScenarios.Edit);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: /^Advanced/ }).click();
    const select = await box(page.locator('#edit-size'));
    // The Hardware select sits in the same column as the other selects.
    expect(Math.abs((await left(page.locator('#device'))) - select.x)).toBeLessThan(0.5);
    const steps = await box(page.locator('#edit-steps'));
    const seed = await box(page.locator('#edit-seed'));
    expect(Math.abs(steps.y - seed.y)).toBeLessThan(0.5);
    expect(seed.x).toBeGreaterThan(steps.x + steps.width);
    expect(Math.abs(seed.x - select.x)).toBeLessThan(0.5);
  });

  test.describe('while a queue runs', () => {
    // Open Advanced before the lock: its toggle is disabled once settings are locked.
    // For photo and video, RunSettings lives in the Plan sheet, which opens while locked.
    async function lockedPane(page: Page, scenario: Scenario, openSheet = false): Promise<void> {
      await openApp(page, scenario);
      await showPane(page, 'enhance');
      await page.evaluate(() => {
        const fieldset = document.querySelector('fieldset.processing-settings');
        (fieldset as HTMLFieldSetElement).disabled = false;
        (document.querySelector('.disclosure') as HTMLButtonElement | null)?.click();
      });
      if (openSheet) {
        await page.locator('.foot-plan').click();
      }
      await expect(page.locator('#device')).toBeVisible();
      await page.evaluate(() => {
        const fieldset = document.querySelector('fieldset.processing-settings');
        (fieldset as HTMLFieldSetElement).disabled = true;
      });
    }

    const scenarios = {
      image: { ...ready, running: true },
      edit: { ...advancedScenarios.Edit, running: true },
      video: { ...video, worker: 'ready' as const, running: true },
    };

    for (const [name, scenario] of Object.entries(scenarios)) {
      test(`${name}: chosen values, labels, headings and tips stay readable while unchosen controls dim`, async ({
        page,
      }) => {
        await page.setViewportSize({ width: 1380, height: 900 });
        await lockedPane(page, scenario, name !== 'edit');
        const found = await page.evaluate(() => {
          // The lock is set by hand: a queue that only runs leaves `settingsLocked` false, so the
          // panel's next render (any snapshot change, often late on WebKit) sets the fieldset back
          // to enabled. Lock it again in the same task as the reading, so no render comes between.
          (document.querySelector('fieldset.processing-settings') as HTMLFieldSetElement).disabled =
            true;
          const effective = (element: Element) => {
            let opacity = 1;
            for (let node: Element | null = element; node; node = node.parentElement)
              opacity *= Number(getComputedStyle(node).opacity);
            return opacity;
          };
          const label = (element: Element) =>
            `${element.tagName}.${element.className} "${(element.textContent ?? '').trim().slice(0, 30)}"`;
          const dimmed = [
            ...document.querySelectorAll(
              '.processing-settings .seg-inline button:not(.active), .processing-settings .fix-row:not(:has(input:checked)) .fix-check, .processing-settings .recipe-bar-btn, .enhance-pane .sheet :is(button:disabled:not(.sheet-model-trigger), label:has(> input:disabled:not(:checked)))',
            ),
          ];
          const full = [
            ...document.querySelectorAll(
              '.processing-settings :is(.eyebrow, .disclosure, .help-tip, .memory-refresh, .live-setting, .panel-label, .field-label, .seg-inline button.active, select, .select-trigger, .upscale-model-trigger, .edit-model-trigger), .enhance-pane .sheet :is(.eyebrow, .help-tip, .memory-refresh, .live-setting, .field-label, select:disabled, .sheet-model-trigger), .pane-heading',
            ),
          ];
          return {
            dimmed: dimmed.map((element) => [label(element), effective(element)] as const),
            full: full.map((element) => [label(element), effective(element)] as const),
          };
        });
        expect(found.dimmed.length).toBeGreaterThanOrEqual(2);
        for (const [what, opacity] of found.dimmed) {
          expect(opacity, what).toBeCloseTo(0.4, 2);
        }
        expect(found.full.length).toBeGreaterThan(8);
        for (const [what, opacity] of found.full) expect(opacity, what).toBe(1);
      });
    }

    test('Refresh stays active, asks the host, says Refreshed and keeps its width', async ({
      page,
    }) => {
      await page.setViewportSize({ width: 1380, height: 900 });
      await lockedPane(page, scenarios.image, true);
      const refresh = page.locator('.memory-refresh');
      await refresh.scrollIntoViewIfNeeded();
      const before = await box(refresh);
      await refresh.click();
      await expect(refresh).toHaveText(/Refreshed/);
      expect((await hostCalls(page, 'refresh_capabilities')).length).toBe(1);
      expect((await box(refresh)).width).toBe(before.width);
      await expect(
        page.getByRole('status').filter({ hasText: 'Memory status refreshed' }),
      ).toHaveCount(1);
      await expect(page.locator('.refresh-now')).toHaveText('Refresh', { timeout: 3000 });
      expect((await box(refresh)).width).toBe(before.width);
    });

    test('help tips still open while locked', async ({ page }) => {
      await page.setViewportSize({ width: 1380, height: 900 });
      await lockedPane(page, scenarios.image, true);
      const tip = page.getByRole('button', { name: 'About Hardware' });
      await tip.scrollIntoViewIfNeeded();
      await tip.click();
      await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveCount(1);
      await page.keyboard.press('Escape');
      await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveCount(0);
      await tip.focus();
      await page.keyboard.press('?');
      await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveCount(1);
    });

    for (const size of [
      { width: 1380, height: 860 },
      { width: 880, height: 640 },
    ]) {
      test(`the Task heading stays where it was, at ${size.width} x ${size.height}`, async ({
        page,
      }) => {
        await page.setViewportSize(size);
        const heading = () =>
          page.locator('.processing-settings .panel-label', { hasText: 'Task' });
        await openApp(page, ready);
        await showPane(page, 'enhance');
        const idle = (await box(heading())).y;
        await openApp(page, { ...ready, running: true });
        await showPane(page, 'enhance');
        // A run no longer locks the panel (EQ-1).
        await expect(page.getByText('Locked while running')).toHaveCount(0);
        await expect(page.getByText(/Finish or cancel the queue/)).toHaveCount(0);
        expect((await box(heading())).y).toBe(idle);
      });
    }
  });

  test('Output and Plan sheets: three selects share the select column; the FFmpeg actions are one line', async ({
    page,
  }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.locator('.foot-output').click();
    const column = page.locator('#format');
    await column.scrollIntoViewIfNeeded();
    const formatLeft = await left(column);
    const formatRight = await right(column);
    await page.locator('.foot-plan').click();
    expect(Math.abs((await left(page.locator('#halo-size'))) - formatLeft)).toBeLessThan(0.5);
    expect(Math.abs((await right(page.locator('#precision'))) - formatRight)).toBeLessThan(0.5);

    await openApp(page, {
      ...video,
      settings: { ...video.settings, external_ffmpeg_path: '/opt/homebrew/bin/ffmpeg' },
    });
    await showPane(page, 'enhance');
    await page.locator('.foot-output').click();
    // The FFmpeg actions live in Settings > Storage; the Output sheet links there.
    await page
      .locator('.field-row', { hasText: 'External FFmpeg' })
      .getByRole('button', { name: 'Change…' })
      .click();
    const find = page.getByRole('button', { name: 'Find installed', exact: true });
    await find.scrollIntoViewIfNeeded();
    const unset = page.getByRole('button', { name: 'Don’t use', exact: true });
    expect(Math.abs((await box(find)).y - (await box(unset)).y)).toBeLessThan(2);
    expect(Math.abs((await box(find)).height - (await box(unset)).height)).toBeLessThan(2);
  });

  test('Edit: Steps and Seed look like the other inputs', async ({ page }) => {
    await openApp(page, { ...ready, task: 'edit' });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: /^Advanced/ }).click();
    const steps = page.getByRole('spinbutton', { name: 'Steps' });
    await steps.scrollIntoViewIfNeeded();
    const look = (locator: Locator) =>
      locator.evaluate((node) => {
        const style = getComputedStyle(node);
        return [style.borderRadius, style.backgroundColor, style.fontSize, style.minHeight];
      });
    // The values the other inputs and selects of Advanced use (styles.css).
    const field = ['2px', 'rgb(20, 20, 20)', '12px', '34px'];
    expect(await look(steps)).toEqual(field);
    expect(await look(page.getByRole('spinbutton', { name: 'Seed' }))).toEqual(field);
  });

  test('at 880 px the Enhance page is a centred column as wide as Media', async ({ page }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, ready);
    await showPane(page, 'enhance');
    const task = await box(page.locator('.panel-row').first());
    const contentCentre = await page.locator('.inspector-scroll').evaluate((el) => {
      const rect = el.getBoundingClientRect();
      return rect.left + el.clientLeft + el.clientWidth / 2;
    });
    expect(task.width).toBeLessThanOrEqual(440);
    expect(Math.abs(task.x + task.width / 2 - contentCentre)).toBeLessThan(2);
  });

  for (const width of [880, 1380]) {
    test(`at ${width} px library rows with a fit line do not overflow and the list scrolls`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 640 });
      await openApp(page, ready);
      await emit(page, 'native-menu-action', 'view.models');
      const library = page.getByRole('dialog', { name: 'Model library' });
      await library.getByRole('button', { name: /^Upscale photos/ }).click();
      const list = library.locator('section.list');
      const rows = list.locator('button.row');
      expect(await rows.count()).toBeGreaterThan(3);
      const widths = await rows.evaluateAll((all) =>
        all.map((row) => {
          const fit = row.querySelector<HTMLElement>('.row-fit span');
          return {
            soon: row.classList.contains('soon'),
            row: row.scrollWidth - row.clientWidth,
            fit: fit ? fit.getBoundingClientRect().right - row.getBoundingClientRect().right : 0,
            line: !!fit,
          };
        }),
      );
      for (const entry of widths) {
        expect(entry.row).toBeLessThanOrEqual(0);
        if (!entry.soon) {
          expect(entry.fit).toBeLessThanOrEqual(0);
          expect(entry.line).toBe(true);
        }
      }
      expect(await list.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
      await list.evaluate((el) => el.scrollTo(0, el.scrollHeight));
      expect(await list.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    });
  }

  for (const width of [880, 1380]) {
    test(`at ${width} px the Lightning row and its details are not cut`, async ({ page }) => {
      await page.setViewportSize({ width, height: 640 });
      await openApp(page, qwenMac16);
      await emit(page, 'native-menu-action', 'view.models');
      const library = page.getByRole('dialog', { name: 'Model library' });
      await library.getByRole('button', { name: /^Edit with a prompt/ }).click();
      const row = library.getByRole('button', { name: /^Qwen Image Edit 2511/ });
      await row.scrollIntoViewIfNeeded();
      const list = await box(library.locator('section.list'));
      const shown = await box(row);
      expect(shown.x).toBeGreaterThanOrEqual(list.x);
      expect(shown.x + shown.width).toBeLessThanOrEqual(list.x + list.width + 0.5);
      await row.click();
      // Nothing in the row or in the details is wider than its box.
      const parts = [
        ...(await row
          .locator('.name, .role, .right b, .right span:not(.visually-hidden), .tech')
          .all()),
        ...(await library.locator('aside.detail').locator('h3, .role, dd, dt, p, button').all()),
      ];
      expect(parts.length).toBeGreaterThan(10);
      for (const part of parts) {
        const [scroll, client] = await part.evaluate((node) => [
          node.scrollWidth,
          node.clientWidth,
        ]);
        expect(scroll, await part.innerText()).toBeLessThanOrEqual(client);
      }
      const detail = await box(library.locator('aside.detail'));
      for (const part of parts.slice(5)) {
        const b = await box(part);
        expect(b.x + b.width, await part.innerText()).toBeLessThanOrEqual(
          detail.x + detail.width + 0.5,
        );
      }
      await expect(library.getByRole('button', { name: 'Download 850 MB' })).toBeVisible();
    });
  }

  test('at 880 x 640 the library keeps its Download button in view', async ({ page }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, ready);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /HAT-L ×4 ImageNet/ }).click();
    const download = library.getByRole('button', { name: /^Download/ });
    const b = await box(download);
    expect(b.y + b.height).toBeLessThanOrEqual(640);
  });
});

test.describe('contrast and targets', () => {
  test('library rows carry a fit line that stays readable', async ({ page }) => {
    await openApp(page, ready);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Upscale photos/ }).click();
    const row = library.getByRole('button', { name: /RealPLKSR ×4 NomosWebPhoto/ });
    await row.click();
    const fit = row.locator('.row-fit');
    await expect(fit).toContainText('Runs well here');
    expect(await fit.locator('i').getAttribute('aria-hidden')).toBe('true');
    expect(await contrastOnPage(fit)).toBeGreaterThanOrEqual(4.5);
  });

  test('library labels on a selected row stay readable', async ({ page }) => {
    await openApp(page, photoTimes);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Upscale photos/ }).click();
    const row = library.getByRole('button', { name: /RealPLKSR ×4 NomosWebPhoto/ });
    await row.click();
    const checks = [
      library.locator('.rail-item.active small'),
      row.locator('.time b'),
      row.locator('.time span').first(),
      row.locator('.pill.best'),
      row.getByTitle('Runs well here · Neural Engine'),
    ];
    for (const label of checks) expect(await contrastOnPage(label)).toBeGreaterThanOrEqual(4.5);
  });

  test('help tips and the Plan sheet links are at least 24 px targets', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.locator('.foot-plan').click();
    const sheet = page.getByRole('group', { name: 'Plan' });
    const targets = [
      ...(await page.locator('.inspector-scroll .help-tip').all()),
      ...(await sheet.locator('.help-tip').all()),
      ...(await sheet.locator('.link-button').all()),
    ];
    expect(targets.length).toBeGreaterThan(3);
    for (const target of targets) {
      const { width, height } = await box(target);
      expect(Math.min(width, height)).toBeGreaterThanOrEqual(24);
    }
  });
});

test.describe('preview controls and playback banner (spec B & D)', () => {
  test('square controls have 2 px radius and no drop shadow', async ({ page }) => {
    // A slow square keeps its loading pill on screen while the styles are read.
    await openApp(page, { ...grainy, patch: { delayMs: 60_000 } });
    await showPane(page, 'preview');
    await page.locator('.status-bar .foot-preview-btn').click();
    await expect(page.locator('.patch-handle-bar')).toBeVisible();
    await expect(page.locator('.patch-status-pill').first()).toBeVisible();
    for (const selector of ['.patch-handle-bar', '.patch-status-pill', '.patch-view-btn']) {
      const style = await page
        .locator(selector)
        .first()
        .evaluate((el) => {
          const cs = getComputedStyle(el);
          return { radius: cs.borderRadius, shadow: cs.boxShadow };
        });
      expect(style.radius, selector).toBe('2px');
      expect(style.shadow, selector).toBe('none');
    }
  });

  test('patch-bar spans the full canvas width as a 36 px + 1 px band', async ({ page }) => {
    await openApp(page, {
      ...sectionClip,
      features: [...(sectionClip.features ?? []), 'patch_preview'],
    });
    await showPane(page, 'preview');
    await expect(page.locator('.video-loading')).toHaveCount(0);
    await page.keyboard.press('Shift+P');
    const bar = page.locator('.patch-bar');
    await expect(bar).toBeVisible();
    const well = await box(page.locator('.canvas-well'));
    const barBox = await box(bar);
    expect(Math.round(barBox.x - well.x)).toBe(0);
    expect(Math.round(barBox.width)).toBe(Math.round(well.width));
    expect(Math.round(barBox.height)).toBe(37);
  });

  test('per-frame video offers two-item Preview menu in wide layout and header words in compact layout', async ({
    page,
  }, info) => {
    const narrow = info.project.use.viewport!.width < 1280;
    if (narrow) await page.setViewportSize({ width: 960, height: 700 });
    await openApp(page, {
      ...sectionClip,
      features: [...(sectionClip.features ?? []), 'patch_preview'],
    });
    await showPane(page, 'preview');
    await expect(page.locator('.video-loading')).toHaveCount(0);
    if (!(await isCompactLayout(page))) {
      await expect(page.locator('.preview-header .patch-toggle')).toHaveCount(0);
      const footBtn = page.locator('.status-bar .foot-preview-btn');
      await footBtn.click();
      const menu = page.getByRole('menu', { name: 'Preview options' });
      await expect(menu).toBeVisible();
      await expect(menu.getByRole('menuitem')).toHaveCount(2);
      await menu.getByRole('menuitem', { name: /Preview section/ }).click();
      await expect(page.locator('.section-bar')).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(page.locator('.section-bar')).toHaveCount(0);
      await page.keyboard.press('Shift+P');
      await expect(page.locator('.section-bar')).toBeVisible();
    } else {
      await expect(page.locator('.preview-header .patch-toggle')).toHaveCount(2);
      await page
        .locator('.preview-header')
        .getByRole('button', { name: 'Preview section' })
        .click();
      await expect(page.getByRole('menu', { name: 'Preview options' })).toHaveCount(0);
      await expect(page.locator('.section-bar')).toBeVisible();
    }
  });

  test('photo with no output keeps the view switch disabled with a reason and hides the divider', async ({
    page,
  }) => {
    await openApp(page, ready);
    await showPane(page, 'preview');
    const viewGroup = page.getByRole('radiogroup', { name: 'Comparison view' });
    await expect(viewGroup).toHaveCount(1);
    for (const name of ['Original', 'Split', 'Result']) {
      const btn = viewGroup.getByRole('radio', { name });
      await expect(btn).toBeDisabled();
      await expect(btn).toHaveAttribute('title', 'Run Enhance to compare with a result');
    }
    await expect(page.locator('.divider-labels')).toHaveCount(0);
    await expect(page.locator('.compare-line')).toHaveCount(0);
  });

  test('long video playback error banner keeps Try again button at 16 + 8 px from pane edge at 900 px', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 900, height: 700 });
    await openApp(page, video);
    await showPane(page, 'preview');
    const longError = 'E'.repeat(300);
    await refuse(page, 'prepare_video_comparison', longError);
    await page.getByRole('button', { name: 'Try again' }).click();
    const banner = page.locator('.viewer-inline-message');
    await expect(banner).toContainText('Video playback is unavailable.');
    await expect(banner).not.toContainText(longError);
    await expect(banner.getByRole('button', { name: 'Copy details' })).toBeVisible();
    const pane = await box(page.locator('.preview-pane'));
    const textBox = await box(banner.locator('.im-text'));
    const actionsBox = await box(banner.locator('.im-actions'));
    const btnBox = await box(banner.getByRole('button', { name: 'Try again' }));
    // 16 px right inset + 1 px banner border + 8 px right padding = 25 px.
    expect(Math.round(pane.x + pane.width - (actionsBox.x + actionsBox.width))).toBe(25);
    expect(textBox.x + textBox.width).toBeLessThanOrEqual(actionsBox.x);
    expect(textBox.x + textBox.width).toBeLessThanOrEqual(btnBox.x);
  });
});

test.describe('hold M and hint (spec A)', () => {
  test('main preview shows header HelpTip, view titles, one-time hint, and M peeks both ways', async ({
    page,
  }) => {
    await openApp(page, { ...withOutputs, worker: 'ready', pairs: true });
    await showPane(page, 'media');
    await page.getByRole('tab', { name: /^Outputs/ }).click();
    await page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ }).click();
    await showPane(page, 'preview');
    const header = page.locator('.preview-header');
    await expect(header.locator('.help-tip')).toHaveCount(1);
    const tipTrigger = header.getByRole('button', { name: 'About Preview' });
    await tipTrigger.hover();
    await expect(header.getByRole('tooltip')).toContainText('Hold M to see the original');

    const views = page.getByRole('radiogroup', { name: 'Comparison view' });
    await expect(views.getByRole('radio', { name: 'Original' })).toHaveAttribute(
      'title',
      'Show only the original · hold M for the result',
    );
    await expect(views.getByRole('radio', { name: 'Result' })).toHaveAttribute(
      'title',
      'Show only the result · hold M for the original',
    );

    const hint = page.locator('.hold-m-hint');
    await expect(hint).toHaveCount(0);
    const canvas = page.getByRole('application', { name: 'Media comparison canvas' });
    await canvas.hover();
    await expect(hint).toHaveText('Hold M for the original');
    const cBox = await box(canvas);
    await page.mouse.click(cBox.x + cBox.width * 0.5, cBox.y + cBox.height * 0.5);
    await expect(hint).toHaveCount(0);
    await expect(page.locator('.original-chip')).toHaveCount(0);

    await views.getByRole('radio', { name: 'Original' }).click();
    await expect(page.locator('.original-chip')).toHaveText('Original');
    await page.keyboard.down('m');
    await expect(page.locator('.original-chip')).toHaveText('SPAN ×4 · 4× output');
    await page.keyboard.up('m');
    await expect(page.locator('.original-chip')).toHaveText('Original');
  });

  test('preview square shows hold-M pill, ignores a click, toggles with Space, and flips with M from On and Off', async ({
    page,
  }) => {
    await openApp(page, grainy);
    await showPane(page, 'preview');
    if (!(await isCompactLayout(page))) {
      await page.locator('.status-bar .foot-preview-btn').click();
    } else {
      await page.locator('.preview-header .patch-toggle').first().click();
    }
    const frame = page.getByTestId('patch-frame');
    const toggleGroup = page.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
    const origRadio = toggleGroup.getByRole('radio', { name: 'Original' });
    const resultRadio = toggleGroup.getByRole('radio', { name: 'Result' });
    await expect(resultRadio).toBeEnabled({ timeout: 10_000 });
    const pill = page.locator('.patch-hold-m-hint');
    await expect(pill).toHaveCount(0);
    await page.locator('.preview-pane .canvas-well').hover();
    await expect(pill).toHaveText('Space shows the original · hold M to peek');

    // Clicking the square does not flip it; Space does, and Space again flips it back.
    const fBox = await box(frame);
    await page.mouse.click(fBox.x + fBox.width * 0.5, fBox.y + fBox.height * 0.5);
    await expect(pill).toHaveCount(0);
    await expect(resultRadio).toHaveAttribute('aria-checked', 'true');
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await page.keyboard.press('Space');
    await expect(origRadio).toHaveAttribute('aria-checked', 'true');
    await page.keyboard.press('Space');
    await expect(resultRadio).toHaveAttribute('aria-checked', 'true');

    // Holding M peeks at the original from Result, and peeks at the result from Original.
    await page.keyboard.down('m');
    await expect(frame.locator('img')).toHaveCount(0);
    await page.keyboard.up('m');
    await expect(frame.locator('img')).toHaveCount(1);

    await origRadio.click();
    await expect(origRadio).toHaveAttribute('aria-checked', 'true');
    await expect(frame.locator('img')).toHaveCount(0);
    await page.keyboard.down('m');
    await expect(frame.locator('img')).toHaveCount(1);
    await page.keyboard.up('m');
    await expect(frame.locator('img')).toHaveCount(0);
  });

  test('Settings General has no hold-compare switch', async ({ page }) => {
    await openApp(page, withOutputs);
    await emit(page, 'native-menu-action', 'app.settings');
    await expect(page.getByRole('dialog', { name: 'Settings' })).toBeVisible();
    await expect(page.locator('#settings-hold-compare')).toHaveCount(0);
  });
});

test('the interface scale grows text set with the size tokens', async ({ page }) => {
  // The tokens use var(--ui-scale); they must be computed where the window sets the scale (.app-shell), not on
  // :root, where the scale is always 1.
  const sizes = async () =>
    page.evaluate(() =>
      ['.panel-head-title', '.fix-name'].map((selector) => {
        const el = document.querySelector(selector);
        return el ? parseFloat(getComputedStyle(el).fontSize) : NaN;
      }),
    );
  await openApp(page, ready);
  await showPane(page, 'enhance');
  const normal = await sizes();
  await openApp(page, { ...ready, settings: { ...ready.settings, interface_scale: 125 } });
  await showPane(page, 'enhance');
  const scaled = await sizes();
  for (const [i, size] of normal.entries()) {
    expect(size).toBeGreaterThan(0);
    expect(scaled[i]).toBeCloseTo(size * 1.25, 1);
  }
  await openApp(page, {
    ...ready,
    settings: { ...ready.settings, interface_scale: 150, interface_font: 'legible' },
  });
  await showPane(page, 'enhance');
  const largest = await sizes();
  for (const [i, size] of normal.entries()) {
    expect(largest[i]).toBeCloseTo(size * 1.5, 1);
  }
  const cut150 = await page
    .locator('.upscale-model-name-text, .panel-label, .seg-inline button')
    .evaluateAll((els) =>
      els
        .filter((el) => (el as HTMLElement).offsetParent && el.scrollWidth > el.clientWidth + 1)
        .map((el) => ({
          text: el.textContent?.trim(),
          scrollWidth: el.scrollWidth,
          clientWidth: el.clientWidth,
        })),
    );
  expect(cut150).toEqual([]);
  // At 150% with the wider Atkinson font, the label + "?" column stays clear of its control.
  const keyOverlaps = await page.locator('.panel-row').evaluateAll((rows) =>
    rows
      .map((row) => {
        const key = row.querySelector<HTMLElement>('.panel-key');
        const control = key?.nextElementSibling as HTMLElement | null;
        if (!key || !control || !key.offsetParent) return null;
        const tip = key.querySelector<HTMLElement>('.help-tip');
        const rightEdge = (tip ?? key).getBoundingClientRect().right;
        const controlLeft = control.getBoundingClientRect().left;
        return rightEdge > controlLeft + 0.5
          ? { label: key.textContent?.trim(), rightEdge, controlLeft }
          : null;
      })
      .filter(Boolean),
  );
  expect(keyOverlaps).toEqual([]);
});

test('with scrollbars that take room, the Enhance column keeps its content width and cuts nothing at 125 %', async ({
  page,
}) => {
  // Constrain the scroll region itself so WebKit reserves the classic gutter in the wide layout.
  await page.addInitScript(() => {
    document.addEventListener('DOMContentLoaded', () => {
      const style = document.createElement('style');
      style.textContent = '.inspector-scroll { max-height: 240px; }';
      document.head.append(style);
    });
  });
  const scenario = { ...ready, settings: { ...ready.settings, interface_scale: 125 } };
  const contentWidth = () =>
    page.locator('.inspector-scroll').evaluate((el) => (el as HTMLElement).clientWidth);
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  const overlay = await contentWidth();
  await classicScrollbars(page);
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  const inspector = page.locator('.inspector-scroll');
  // The scrollbar really takes room here, and the column grows by it.
  expect(
    await inspector.evaluate(
      (el) => (el as HTMLElement).offsetWidth - (el as HTMLElement).clientWidth,
    ),
  ).toBeGreaterThanOrEqual(15);
  expect(await contentWidth()).toBe(overlay);
  const cut = await page
    .locator('.upscale-model-name-text, .panel-label, .seg-inline button')
    .evaluateAll((els) =>
      els
        .filter((el) => (el as HTMLElement).offsetParent && el.scrollWidth > el.clientWidth)
        .map((el) => el.textContent),
    );
  expect(cut).toEqual([]);
});

// No rendered text in the Enhance panel is smaller than 10 px (the help-tip "?" and the "native"
// label of the Size row were 9 and 8.5 px).
test.describe('smallest text', () => {
  const states = {
    'Upscale, Mac': ready,
    'Upscale, Windows': { ...windows, worker: 'ready' as const },
    Edit: withEdit,
    Video: video,
    'Grain model': grainy,
  };
  for (const [name, scenario] of Object.entries(states)) {
    test(`${name}: no text under 10 px in the Enhance panel`, async ({ page }) => {
      await openApp(page, scenario);
      await showPane(page, 'enhance');
      const small = await page.locator('.enhance-pane').evaluate((root) => {
        const found: string[] = [];
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          const parent = node.parentElement;
          if (!parent || !node.textContent?.trim()) continue;
          const style = getComputedStyle(parent);
          if (style.display === 'none' || style.visibility === 'hidden') continue;
          const rect = parent.getBoundingClientRect();
          if (rect.width === 0 || rect.height === 0) continue;
          const px = parseFloat(style.fontSize);
          if (px < 10)
            found.push(
              `${parent.className || parent.tagName}: ${px}px "${node.textContent.trim()}"`,
            );
        }
        return found;
      });
      expect(small).toEqual([]);
    });
  }
  test('the Size row shows the native label at 10 px or more', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    const label = page.locator('.size-native-sub').first();
    await expect(label).toBeVisible();
    const px = await label.evaluate((node) => parseFloat(getComputedStyle(node).fontSize));
    expect(px).toBeGreaterThanOrEqual(10);
  });
});

test.describe('W-19 Media fold, focus-the-photo, and E-7 Preview/Compare header', () => {
  test('Media hides the list only while Compare is open', async ({ page }) => {
    await page.setViewportSize({ width: 1080, height: 760 });
    await openApp(page, { ...withOutputs, worker: 'ready' });
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();

    await expect(page.locator('.media-pane')).toBeVisible();
    await page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    for (const label of ['Original', 'SPAN ×4', 'HAT-S ×4']) {
      await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
    }
    // Below 1100 px with 3 slots, opening Compare starts with Media hidden.
    await page.getByRole('button', { name: 'Compare these 3' }).click();
    const mediaToggle = page.locator('.compare-pane').getByRole('button', { name: 'Media' });
    await expect(mediaToggle).toBeVisible();
    await expect(mediaToggle).toHaveAttribute('aria-pressed', 'false');
    await expect(page.locator('.media-pane')).toBeHidden();

    // L toggles the media list back into view.
    await page.keyboard.press('l');
    await expect(mediaToggle).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('.media-pane')).toBeVisible();

    // Clicking Media hides it again, and leaving Compare brings it back.
    await mediaToggle.click();
    await expect(mediaToggle).toHaveAttribute('aria-pressed', 'false');
    await expect(page.locator('.media-pane')).toBeHidden();

    await page.locator('.compare-pane').getByRole('button', { name: 'Done' }).click();
    await expect(page.locator('.media-pane')).toBeVisible();

    // Above 1280 px, the Media toggle is not shown in Compare.
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByRole('button', { name: 'Compare these 3' }).click();
    await expect(page.locator('.compare-pane').getByRole('button', { name: 'Media' })).toHaveCount(
      0,
    );
    await expect(page.locator('.media-pane')).toBeVisible();
  });

  test('F hides both side columns so the viewer fills the window, and Show panels or F restores them', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await openApp(page, { ...withOutputs, worker: 'ready', finished: true });
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();

    const beforeMain = await box(page.locator('.main-area'));
    await expect(page.locator('.media-pane')).toBeVisible();
    await expect(page.locator('.enhance-pane')).toBeVisible();

    await page.keyboard.press('f');
    await expect(page.locator('.media-pane')).toBeHidden();
    await expect(page.locator('.enhance-pane')).toBeHidden();
    const focusedMain = await box(page.locator('.main-area'));
    expect(focusedMain.width).toBeGreaterThan(beforeMain.width + 400);

    const restoreBtn = page.getByRole('button', { name: 'Show panels' });
    await expect(restoreBtn).toBeVisible();
    await restoreBtn.click();
    await expect(page.locator('.media-pane')).toBeVisible();
    await expect(page.locator('.enhance-pane')).toBeVisible();
  });

  test('picks survive leaving Compare and floating view switch changes view in one click', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await openApp(page, { ...withOutputs, worker: 'ready', finished: true, pairs: true });
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();

    await page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    for (const label of ['Original', 'SPAN ×4']) {
      await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
    }
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(page.locator('.compare-pane')).toBeVisible();

    // Return to Preview via Done: picks remain checked and one-click view switch works.
    await page.getByRole('button', { name: 'Done' }).click();
    await expect(page.locator('.preview-pane')).toBeVisible();
    await expect(page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' })).toBeChecked();
    await expect(page.getByRole('checkbox', { name: 'SPAN ×4, Alpine lake 1.jpg' })).toBeChecked();
    await expect(page.getByRole('button', { name: 'Compare these 2' })).toBeVisible();

    const views = page.locator('.canvas-well').getByRole('radiogroup', { name: 'Comparison view' });
    await expect(views).toBeVisible();
    await views.getByRole('radio', { name: 'Original' }).click();
    await expect(views.getByRole('radio', { name: 'Original' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    await views.getByRole('radio', { name: 'Result' }).click();
    await expect(views.getByRole('radio', { name: 'Result' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
  });

  test('in compact drawer below 1100 px Back to does not overlap the pill', async ({ page }) => {
    await page.setViewportSize({ width: 960, height: 700 });
    await openApp(page, {
      ...ready,
      features: [...(ready.features ?? []), 'patch_preview'],
      installed: ['localsr_quick_x4_v1', 'denoise_realplksr_1x'],
      settings: {
        ...ready.settings,
        output_scale: 4,
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
      },
    });
    await showPane(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    const noiseRow = page
      .getByRole('group', { name: 'Clean up' })
      .getByRole('checkbox', { name: 'Noise', exact: true })
      .locator('../..');
    await noiseRow.locator('.fix-value').click();
    await page
      .getByRole('group', { name: 'Noise options' })
      .getByRole('button', { name: 'See it on this photo' })
      .click();

    const controls = page.getByRole('group', { name: 'Preview square controls' });
    await expect(controls).toBeVisible();
    const back = controls.getByRole('button', { name: 'Back to Noise' });
    await expect(back).toBeVisible();
    await expect(back).toHaveAttribute('title', 'Back to Noise');

    const pillBox = await box(controls);
    const backBox = await box(back);
    const moveBox = await box(
      controls.getByRole('button', { name: 'Drag handle to move preview square' }),
    );
    const toggleBox = await box(
      controls.getByRole('radiogroup', { name: 'Toggle enhanced preview' }),
    );
    const closeBox = await box(controls.getByRole('button', { name: 'Close preview' }));

    // Below 1100 px it is a 28 px icon button at the pill's left end with no overlap.
    expect(Math.round(backBox.width)).toBe(28);
    expect(backBox.x).toBeGreaterThanOrEqual(pillBox.x);
    expect(backBox.x + backBox.width).toBeLessThanOrEqual(moveBox.x + 0.5);
    expect(moveBox.x + moveBox.width).toBeLessThanOrEqual(toggleBox.x + 0.5);
    expect(toggleBox.x + toggleBox.width).toBeLessThanOrEqual(closeBox.x + 0.5);
    expect(closeBox.x + closeBox.width).toBeLessThanOrEqual(pillBox.x + pillBox.width + 0.5);
  });
});

test('@visual settings-appearance-font', async ({ page }) => {
  await openApp(page, {
    ...withOutputs,
    settings: { ...withOutputs.settings, interface_font: 'legible' },
  });
  await expect(page.locator('html')).toHaveAttribute('data-font', 'legible');
  await emit(page, 'native-menu-action', 'app.settings');
  const dialog = page.getByRole('dialog', { name: 'Settings' });
  await dialog.getByRole('tab', { name: 'Accessibility' }).click();
  const fontSelect = dialog.getByLabel('Font', { exact: true });
  await expect(fontSelect).toHaveValue('legible');
  await fontSelect.scrollIntoViewIfNeeded();
  await page.evaluate(() => document.fonts.ready);
  await expect(page).toHaveScreenshot('settings-appearance-font.png');
});

test.describe('D-7 Media tab header alignment and single-dimension Enhance facts', () => {
  const matrixCells = [
    { width: 1000, height: 700, scale: 100 as const, layout: 'wide', mediaTabs: 'stacked' },
    { width: 1024, height: 700, scale: 100 as const, layout: 'wide', mediaTabs: 'stacked' },
    { width: 1100, height: 700, scale: 100 as const, layout: 'wide', mediaTabs: 'stacked' },
    { width: 1280, height: 800, scale: 100 as const, layout: 'wide', mediaTabs: 'inline' },
    { width: 1280, height: 800, scale: 110 as const, layout: 'wide', mediaTabs: 'inline' },
    { width: 1280, height: 800, scale: 125 as const, layout: 'wide', mediaTabs: 'stacked' },
    { width: 1440, height: 900, scale: 100 as const, layout: 'wide', mediaTabs: 'inline' },
    { width: 1440, height: 900, scale: 125 as const, layout: 'wide', mediaTabs: 'stacked' },
  ];

  for (const cell of matrixCells) {
    test(`${cell.width}x${cell.height} @ ${cell.scale}%: Media tabs clear traffic lights and stay inside Media`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: cell.width, height: cell.height });
      await openApp(page, {
        ...withOutputs,
        worker: 'ready',
        photos: 4,
        settings: { ...withOutputs.settings, interface_scale: cell.scale },
      });
      await expect(page.locator('html')).toHaveAttribute('data-layout', cell.layout);
      await expect(page.locator('html')).toHaveAttribute('data-media-tabs', cell.mediaTabs);

      const isMac = await page.evaluate(() => /Mac/.test(navigator.platform));
      const mediaBox = await box(page.locator('.media-pane'));
      const headingBox = await box(page.locator('.media-pane > .pane-heading'));
      const tabs = page.getByRole('tablist', { name: 'Media' });
      const tabsBox = await box(tabs);
      const inputsBox = await box(tabs.getByRole('tab', { name: /^Inputs/ }));
      const outputsBox = await box(tabs.getByRole('tab', { name: /^Outputs/ }));

      expect(inputsBox.x).toBeGreaterThanOrEqual(mediaBox.x);
      expect(outputsBox.x + outputsBox.width).toBeLessThanOrEqual(
        mediaBox.x + mediaBox.width + 0.5,
      );

      if (isMac && cell.mediaTabs === 'inline') {
        expect(Math.round(headingBox.height)).toBe(52);
        expect(tabsBox.y + tabsBox.height).toBeLessThanOrEqual(headingBox.y + 52);
        // Clear the macOS traffic-light box (x 18-70).
        expect(inputsBox.x).toBeGreaterThan(70);
        const enhanceHeading = page.getByRole('heading', { name: 'Enhance' });
        const inputsTab = tabs.getByRole('tab', { name: /^Inputs/ });
        expect(
          Math.abs((await textBottom(inputsTab)) - (await textBottom(enhanceHeading))),
        ).toBeLessThan(1.5);
      } else if (isMac && cell.mediaTabs === 'stacked') {
        const strip = await box(page.locator('.preview-header'));
        expect(tabsBox.y).toBeGreaterThanOrEqual(headingBox.y + strip.height);
      }
    });
  }

  test('dimensions appear once in the viewer header while Enhance keeps format and bit depth', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await openApp(page, ready);
    await expect(page.locator('.preview-header .header-size')).toHaveText('1600 × 1067');
    await expect(page.locator('.enhance-pane .pane-heading-facts')).toHaveText('JPEG');
    await expect(page.locator('.enhance-pane .pane-heading-facts')).not.toContainText(
      '1600 × 1067',
    );

    await openApp(page, {
      ...ready,
      photos: 0,
      fits: { name: 'M31.fits', bits: 32, linear: true, mono: true },
    });
    await expect(page.locator('.preview-header .header-size')).toHaveText('4144 × 2822');
    await expect(page.locator('.enhance-pane .pane-heading-facts')).toHaveText(
      'FITS · 32-bit · mono',
    );
    await expect(page.locator('.enhance-pane .pane-heading-facts')).not.toContainText(
      '4144 × 2822',
    );
  });
});

// The Speed row (lane 397) makes the Advanced settings sheet taller. Where the window is too
// short for the whole sheet it scrolls, as it already did at the smallest window: nothing may
// stick out sideways, the closed Speed menu shows its whole choice, and the last row of This run
// can be scrolled fully into view.
test.describe('Run settings Speed row fits the sheet', () => {
  const sizes = [
    { width: 1024, height: 700 },
    { width: 880, height: 640 },
  ];
  const scenarios = { Mac: ready, Windows: { ...windows, worker: 'ready' as const } };
  for (const lang of ['en', 'de'] as const)
    for (const [name, scenario] of Object.entries(scenarios))
      for (const size of sizes)
        test(`${lang}, ${name}, ${size.width}×${size.height}`, async ({ page }, info) => {
          test.skip(info.project.use.viewport!.width !== 1024, 'sets its own window sizes');
          await page.setViewportSize(size);
          await openApp(page, { ...scenario, settings: { ...scenario.settings, language: lang } });
          if (lang === 'en') await showPane(page, 'enhance');
          else {
            const nav = page
              .getByRole('navigation', { name: 'Arbeitsbereich' })
              .getByRole('button', { name: 'Verbessern', exact: true });
            if (await nav.isVisible()) await nav.click();
          }
          await page.locator('.foot-plan').click();
          const sheet = page.locator('.enhance-pane .sheet');
          const speed = sheet.locator('#speed-mode');
          await expect(speed).toBeVisible();

          const fit = await sheet.evaluate((node) => {
            const sheetBox = node.getBoundingClientRect();
            const settings = node.querySelector('.run-settings')!;
            const outside = [...settings.querySelectorAll('select, label, button, .check-row')]
              .filter((el) => {
                const b = el.getBoundingClientRect();
                return (
                  b.width > 0 && (b.left < sheetBox.left - 0.5 || b.right > sheetBox.right + 0.5)
                );
              })
              .map((el) => el.id || el.textContent?.trim());
            const select = node.querySelector<HTMLSelectElement>('#speed-mode')!;
            const style = getComputedStyle(select);
            const context = document.createElement('canvas').getContext('2d')!;
            context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
            const widest = Math.max(
              ...[...select.options].map((option) => context.measureText(option.text.trim()).width),
            );
            const room =
              select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            return {
              sideways: node.scrollWidth - node.clientWidth,
              outside,
              widest,
              room,
            };
          });
          expect(fit.sideways).toBeLessThanOrEqual(0);
          expect(fit.outside).toEqual([]);
          expect(fit.widest).toBeLessThanOrEqual(fit.room);

          // Scrolled to its end, the sheet shows the last row of This run whole.
          await sheet.evaluate((node) => node.scrollTo({ top: node.scrollHeight }));
          const last = sheet.locator('.run-settings > :last-child');
          const lastBox = await box(last);
          const sheetBox = await box(sheet);
          expect(lastBox.y).toBeGreaterThanOrEqual(sheetBox.y);
          expect(lastBox.y + lastBox.height).toBeLessThanOrEqual(sheetBox.y + sheetBox.height);
        });
});

test.describe('status bar in the smallest window (D2-14)', () => {
  // The window's minimum is 880 x 640 (tauri.conf.json minWidth/minHeight). Windows and Linux
  // draw their menu bar inside it, so the page gets about 613 px of height. Both status lines
  // must stay inside the bar, and the bar inside the window, at 100 % and at 150 % text.
  for (const scale of [100, 150] as const) {
    test(`keeps both status lines inside the window at ${scale} %`, async ({ page }) => {
      await page.setViewportSize({ width: 880, height: 613 });
      await openApp(page, { ...ready, settings: { ...ready.settings, interface_scale: scale } });
      await expect(page.locator('.status-line-2 .status-detail')).not.toBeEmpty();
      const bar = await box(page.locator('.status-bar'));
      expect(bar.y + bar.height).toBeLessThanOrEqual(613.5);
      for (const line of [
        page.locator('.status-copy strong'),
        page.locator('.status-line-2 .status-detail'),
      ]) {
        const text = await textEdges(line);
        const top = (await box(line)).y;
        expect(top).toBeGreaterThanOrEqual(bar.y - 0.5);
        expect(text.bottom).toBeLessThanOrEqual(bar.y + bar.height + 0.5);
        expect(text.bottom).toBeLessThanOrEqual(613.5);
      }
    });
  }
});
