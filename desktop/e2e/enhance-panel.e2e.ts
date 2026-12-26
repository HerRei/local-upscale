import { expect, test, type Locator, type Page } from '@playwright/test';
import {
  contentButton,
  contrastOnPage,
  openApp,
  openUpscalerLibrary,
  planText,
  showPane,
} from './app';
import { emit, hostCalls } from './fake-host';
import {
  asPhoto,
  cutout,
  dim,
  dimSmall,
  empty,
  glass,
  glassMid,
  glassSmall,
  grainy,
  lettered,
  ready,
  scratched,
  scratchedModel,
  shaky,
  slow,
  strength,
  tape,
  video,
  windows,
} from './fixtures';

const fix = (page: Page, name: string) =>
  page
    .getByRole('group', {
      name: /^(Clean up|Detail & look|Clean up & detail|Motion & timing|Audio)$/,
    })
    .getByRole('checkbox', { name, exact: true });
const value = (page: Page, name: string) => fix(page, name).locator('../..').locator('.fix-value');

for (const scale of [100, 125]) {
  test(`the Upscaler row is labelled, names its model and opens the library, at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(
      page,
      asPhoto({ ...ready, settings: { ...ready.settings, interface_scale: scale } }),
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const upscale = page.getByRole('region', { name: 'Upscale' });
    const label = upscale.locator('.panel-label', { hasText: /^Model$/ });
    const row = label.locator('xpath=ancestor::*[contains(@class,"upscale-model-row")][1]');
    const button = row.getByRole('button', { name: /^Upscale model,/ });
    await expect(row.locator('.upscale-model-name')).toHaveText('LocalSR Photo S');
    // It sits under Size, nothing in it is cut, and the label and value share a line.
    const size = (await page.getByRole('radiogroup', { name: 'Size' }).boundingBox())!;
    const box = (await row.boundingBox())!;
    expect(box.y).toBeGreaterThan(size.y);
    const cut = await row
      .locator('.panel-label, .upscale-model-name-text')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    const column = (await page.locator('.inspector-scroll').boundingBox())!;
    const value = (await button.boundingBox())!;
    expect(value.x + value.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    // Opening the picker and clicking All N models… opens the library.
    await button.click();
    await page
      .getByRole('group', { name: 'Upscale model options' })
      .getByRole('button', { name: /^All \d+ models…$/ })
      .click();
    await expect(page.getByRole('dialog', { name: 'Model library' })).toBeVisible();
    // At Same size the row is gone.
    await page.keyboard.press('Escape');
    await page.getByRole('radio', { name: 'Same size' }).click();
    await expect(upscale.getByRole('button', { name: /^Upscale model,/ })).toHaveCount(0);
  });
}

for (const scale of [100, 125]) {
  test(`the Upscaler list is inside the window at interface_scale ${scale}`, async ({ page }) => {
    await openApp(
      page,
      asPhoto({ ...ready, settings: { ...ready.settings, interface_scale: scale } }),
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    // The list of upscalers opens from the Upscale model picker at the top of Advanced settings.
    await page.locator('.foot-plan').click();
    const sheet = page.getByRole('group', { name: 'Advanced settings' });
    const trigger = sheet.getByRole('button', { name: /^Upscale model,/ });
    await expect(trigger).toBeVisible();
    await expect(trigger).toHaveText('LocalSR Photo S');
    await trigger.click();
    const pop = page.getByRole('group', { name: 'Upscale model options' });
    const menu = pop.getByRole('menu', { name: 'Upscale model' });
    await expect(menu).toBeVisible();
    const items = menu.getByRole('menuitemradio');
    expect(await items.count()).toBeGreaterThanOrEqual(4);
    await expect(items.first()).toHaveAttribute('aria-checked', 'true');
    const view = page.viewportSize()!;
    const box = (await pop.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(view.width);
    expect(box.y + box.height).toBeLessThanOrEqual(view.height);
    // The All N models… footer link is whole, inside the popover and the window.
    const library = pop.getByRole('button', { name: /^All \d+ models…$/ });
    const libraryBox = (await library.boundingBox())!;
    expect(await library.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    expect(libraryBox.x + libraryBox.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
    expect(libraryBox.x + libraryBox.width).toBeLessThanOrEqual(view.width);
    expect(libraryBox.y + libraryBox.height).toBeLessThanOrEqual(view.height);
  });
}

test('Quality is the second row for a photo, a video and with no file', async ({ page }) => {
  for (const scenario of [ready, video, empty]) {
    await openApp(page, scenario);
    await showPane(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    const task = page.getByRole('radiogroup', { name: 'Task' });
    const quality = page.getByRole('radiogroup', { name: 'Preset' });
    if (scenario === empty) {
      await expect(quality).toHaveCount(0);
      continue;
    }
    await expect(quality).toBeVisible();
    const taskBox = (await task.boundingBox())!;
    const qualityBox = (await quality.boundingBox())!;
    expect(qualityBox.y).toBeGreaterThan(taskBox.y);
    // The next row after Task (the recipe buttons sit between them), before the photo's own
    // section and before Size.
    const rows = page.locator('.inspector-scroll .panel-row');
    await expect(rows.nth(0).getByRole('radiogroup', { name: 'Task' })).toBeVisible();
    await expect(rows.nth(1).getByRole('radiogroup', { name: 'Preset' })).toBeVisible();
    const content = contentButton(page);
    if (await content.isVisible())
      expect((await content.boundingBox())!.y).toBeGreaterThan(qualityBox.y);
    const size = page.getByRole('radiogroup', { name: 'Size' });
    if (await size.isVisible()) expect((await size.boundingBox())!.y).toBeGreaterThan(qualityBox.y);
    await expect(quality.getByRole('radio', { name: 'Quick' })).toBeVisible();
    await expect(quality.getByRole('radio', { name: 'Best' })).toBeVisible();
  }
});

test('pressing Best changes the Noise row to SCUNet Color', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Noise').check();
  await expect(value(page, 'Noise')).toHaveText('RealPLKSR Denoise');
  await page
    .getByRole('radiogroup', { name: 'Preset' })
    .getByRole('radio', { name: 'Best' })
    .click();
  await expect(value(page, 'Noise')).toHaveText('SCUNet Color');
  await page
    .getByRole('radiogroup', { name: 'Preset' })
    .getByRole('radio', { name: 'Quick' })
    .click();
  await expect(value(page, 'Noise')).toHaveText('RealPLKSR Denoise');
});

test('RAW noise is a Labs step that downloads both sensor models for a RAW photo', async ({
  page,
}) => {
  const rawStep = { step: 'raw_denoise', model_id: 'rawdenoise_treenet' };
  const scenario = asPhoto({
    ...ready,
    features: [...(ready.features ?? []), 'image_raw_denoise'],
    settings: { ...ready.settings, output_directory: '/Users/test/Desktop' },
  });
  await openApp(page, { ...scenario, photoPaths: ['/fixture/camera.NEF'] });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const row = fix(page, 'RAW noise');
  await expect(row.locator('../..')).toContainText('Labs');
  await row.check();
  await expect(page.getByRole('button', { name: 'Download 20 MB, then upscale' })).toBeVisible();
  await expect.poll(() => planText(page)).toContain('RAW noise');

  await openApp(page, {
    ...scenario,
    settings: { ...scenario.settings, step_stages: [rawStep] },
  });
  await showPane(page, 'enhance');
  await expect(fix(page, 'RAW noise')).toHaveCount(0);
  await expect(page.locator('.foot-plan')).not.toHaveAttribute('title', /RAW noise/);
  await page.getByRole('radio', { name: 'Same size' }).click();
  await expect(
    page
      .getByText('Nothing to run. Pick what to fix, or choose a larger size.', { exact: true })
      .first(),
  ).toBeVisible();
});

test('photo rows stay put as fixes and Same size are chosen', async ({ page }) => {
  await openApp(page, asPhoto(ready));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const body = page.locator('.inspector-scroll');
  const size = page.getByRole('radiogroup', { name: 'Size' });
  const rows = page.locator('.fix-row');
  const contentTop = (element: Locator) =>
    element.evaluate((el) => {
      const scroll = el.closest('.inspector-scroll')!;
      return el.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop;
    });
  const top = async () => Promise.all((await rows.all()).map(contentTop));
  const initial = await top();
  const sizeTop = await contentTop(size);
  const bodyBox = (await body.boundingBox())!;
  const foot = page.locator('.panel-foot');
  let footTop = (await foot.boundingBox())!.y;
  if (page.viewportSize()!.height === 700)
    expect((await size.boundingBox())!.y + (await size.boundingBox())!.height).toBeLessThanOrEqual(
      bodyBox.y + bodyBox.height,
    );
  for (const name of ['Blur', 'JPEG artifacts', 'Noise', 'Colour']) {
    await fix(page, name).check();
    await expect.poll(() => planText(page)).toContain(name === 'JPEG artifacts' ? 'JPEG' : name);
    const nextFootTop = (await foot.boundingBox())!.y;
    expect(Math.abs(nextFootTop - footTop)).toBeLessThanOrEqual(0.5);
    footTop = nextFootTop;
    // Popovers float above the panel without shifting later rows.
    await value(page, name).click();
    const current = await top();
    current.forEach((y, i) => expect(Math.abs(y - initial[i])).toBeLessThanOrEqual(0.5));
    expect(Math.abs((await contentTop(size)) - sizeTop)).toBeLessThanOrEqual(0.5);
    await page.keyboard.press('Escape');
  }
  await page.getByRole('radio', { name: 'Same size' }).click();
  expect(Math.abs((await contentTop(size)) - sizeTop)).toBeLessThanOrEqual(0.5);
  await expect(contentButton(page)).toBeDisabled();
  const cut = await body
    .locator('.panel-key, .seg-inline button')
    .evaluateAll((els) =>
      els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
    );
  expect(cut).toEqual([]);
});

test('video scrolls above a visible foot and sheets dismiss with Escape', async ({ page }) => {
  await openApp(page, video);
  await showPane(page, 'enhance');
  const body = page.locator('.inspector-scroll');
  const foot = page.locator('.panel-foot');
  await expect(fix(page, 'De-flicker')).toBeVisible();
  const metrics = await body.evaluate((el) => ({
    scroll: el.scrollHeight,
    height: el.clientHeight,
    width: el.scrollWidth,
    client: el.clientWidth,
  }));
  if (page.viewportSize()!.height === 700) expect(metrics.scroll).toBeGreaterThan(metrics.height);
  expect(metrics.width).toBeLessThanOrEqual(metrics.client);
  const cut = await body
    .locator('.panel-key, .seg-inline button')
    .evaluateAll((els) =>
      els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
    );
  expect(cut).toEqual([]);
  await expect(foot).toBeInViewport();
  await page.locator('.foot-plan').click();
  const sheet = page.getByRole('group', { name: 'Advanced settings' });
  await expect(sheet).toBeVisible();
  expect((await sheet.boundingBox())!.y).toBeLessThan((await foot.boundingBox())!.y);
  await page.keyboard.press('Escape');
  await expect(sheet).toHaveCount(0);
  await expect(page.locator('.foot-plan')).toBeFocused();
});

// WebKit on macOS reaches buttons with Alt+Tab, not Tab.
const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

test('fix options open and close by keyboard from the value', async ({ page, browserName }) => {
  await openApp(page, asPhoto(ready));
  await showPane(page, 'enhance');
  await fix(page, 'Noise').check();
  const trigger = value(page, 'Noise');
  const pop = page.getByRole('group', { name: 'Noise options' });
  // Enter on the value opens the Popover; Escape closes it and returns focus to the trigger.
  await expect(pop).toHaveCount(0);
  await trigger.focus();
  await page.keyboard.press('Enter');
  await expect(pop).toBeVisible();
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  const firstModel = pop
    .getByRole('menu', { name: 'Model for Noise' })
    .getByRole('menuitemradio')
    .first();
  await expect(firstModel).toBeFocused();
  await page.keyboard.press(tabKey(browserName));
  await expect(
    pop.getByRole('button', { name: /^(All \d+ models|Open in (the )?library)…$/ }),
  ).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(pop).toHaveCount(0);
  await expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await expect(trigger).toBeFocused();
});

test('loading and failed plans prevent a premature start', async ({ page }) => {
  await openApp(page, { ...ready, plan: { delayMs: 1500 } });
  await showPane(page, 'enhance');
  await expect(page.locator('.foot-plan')).toHaveAccessibleDescription(/Working out the plan/);
  await expect.poll(() => planText(page)).toContain('Upscale');
  await page.evaluate(() =>
    (
      window as unknown as { __fakeHost: { setPlan: (plan: { delayMs: number }) => void } }
    ).__fakeHost.setPlan({ delayMs: 1500 }),
  );
  await fix(page, 'Noise').check();
  await expect(page.locator('.foot-plan')).toHaveAttribute('aria-busy', 'true');
  await expect(page.locator('.foot-plan')).toHaveClass(/dimmed/);
  await expect.poll(() => planText(page)).toContain('Noise');
  await openApp(page, { ...ready, plan: 'error' });
  await showPane(page, 'enhance');
  await expect(page.getByText('Could not work out the plan.')).toBeVisible();
  await expect(page.locator('.status-actions button.primary.start')).toBeDisabled();
  await page.evaluate(() =>
    (
      window as unknown as { __fakeHost: { setPlan: (plan: undefined) => void } }
    ).__fakeHost.setPlan(undefined),
  );
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect.poll(() => planText(page)).toContain('Upscale');
});

test('LocalSR accent fills Start and checked fixes', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  const start = page.locator('.status-actions button.primary.start');
  await expect(start).toHaveCSS('background-color', 'rgb(41, 104, 222)');
  await expect(start).toHaveCSS('color', 'rgb(255, 255, 255)');
  expect(await contrastOnPage(start)).toBeGreaterThanOrEqual(4.5);
  await fix(page, 'Noise').check();
  await expect(fix(page, 'Noise')).toHaveCSS('background-color', 'rgb(41, 104, 222)');
});

test('a custom checkpoint needs a file in the foot', async ({ page }) => {
  await openApp(
    page,
    asPhoto({
      ...ready,
      settings: { ...ready.settings, selected_model_id: '__custom__', custom_model_path: '' },
    }),
  );
  await showPane(page, 'enhance');
  await expect(
    page.locator('.panel-foot').getByRole('button', { name: 'Choose checkpoint…' }),
  ).toBeVisible();
  await expect(page.locator('.status-actions button.primary.start')).toBeDisabled();
});

test('a custom checkpoint path stays on one line with middle ellipsis and full path tooltip', async ({
  page,
}) => {
  const fullPath =
    '/cache/inputs/extra/models/4xNomosUni_span_multijpg_long_checkpoint_name_v2.pth';
  await openApp(
    page,
    asPhoto({
      ...ready,
      settings: {
        ...ready.settings,
        selected_model_id: '__custom__',
        custom_model_path: fullPath,
      },
    }),
  );
  await showPane(page, 'enhance');
  const note = page.locator('.upscale-model-row .plan-note');
  await expect(note).toBeVisible();
  const fileName = note.locator('.file-name');
  await expect(fileName).toBeVisible();
  await expect(fileName).toHaveAttribute('title', fullPath);
  await expect(fileName.locator('.file-name-tail')).toHaveText('ame_v2.pth');
  const geometry = await note.evaluate((el) => {
    const style = getComputedStyle(el);
    const lineHeight = parseFloat(style.lineHeight);
    const rect = el.getBoundingClientRect();
    const fn = el.querySelector('.file-name') as HTMLElement;
    const fnRect = fn.getBoundingClientRect();
    return {
      height: rect.height,
      lineHeight,
      fnWidth: fnRect.width,
      noteWidth: rect.width,
    };
  });
  expect(geometry.height).toBeLessThanOrEqual(geometry.lineHeight * 1.35);
  expect(geometry.fnWidth).toBeLessThanOrEqual(geometry.noteWidth + 0.5);
});

test('a multi-frame photo shows the first-frame note in the Enhance foot before Start', async ({
  page,
}) => {
  await openApp(page, asPhoto(ready));
  await page.evaluate(async () => {
    const invoke = (
      window as unknown as {
        __TAURI_INTERNALS__: { invoke: (command: string, args?: unknown) => Promise<unknown> };
      }
    ).__TAURI_INTERNALS__.invoke;
    const snap = (await invoke('get_snapshot')) as { media: Array<Record<string, unknown>> };
    snap.media[0].name = 'animated.gif';
    snap.media[0].path = '/Users/test/animated.gif';
    snap.media[0].frame_count = 6;
    (
      window as unknown as { __fakeHost: { answers: Record<string, unknown> } }
    ).__fakeHost.answers.get_snapshot = snap;
  });
  await emit(page, 'state-changed', {});
  await showPane(page, 'enhance');
  await expect(page.locator('.panel-foot')).toContainText(
    'animated.gif has 6 frames or pages; only the first one is used.',
  );
});

test('a hand-picked temporal video model has its own controls', async ({ page }) => {
  await openApp(page, {
    ...video,
    worker: 'ready',
    videoEngines: ['spandrel_image', 'flashvsr'],
    installed: ['span_photo_x4', 'flashvsr_v11'],
    settings: {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
    },
  });
  await showPane(page, 'enhance');
  await openUpscalerLibrary(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  const flash = library.getByRole('button', { name: /^FlashVSR v1\.1\b/ });
  await flash.click();
  await flash.click();
  await library.getByRole('button', { name: 'Use for this job' }).click();
  await expect(
    page
      .getByRole('radiogroup', { name: 'Size' })
      .getByRole('radio', { name: 'Target', exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel('FlashVSR memory')).toBeVisible();
  await expect(
    page.getByRole('group', {
      name: /^(Clean up|Detail & look|Clean up & detail|Motion & timing|Audio)$/,
    }),
  ).toHaveCount(0);
  await expect(page.locator('#frame-rate')).toHaveCount(0);
});

test('system accent and accessible palette overrides', async ({ page }) => {
  const yellow = { light: '#ffc726', dark: '#ffc726' };
  for (const [extra, expected] of [
    [{}, 'rgb(255, 199, 38)'],
    [{ colour_blind_palette: true }, 'rgb(23, 80, 42)'],
    [{ contrast: 'high' }, 'rgb(20, 67, 143)'],
  ] as const) {
    await openApp(page, {
      ...ready,
      systemAccent: yellow,
      settings: { ...ready.settings, appearance: 'light', accent: 'system', ...extra },
    });
    await showPane(page, 'enhance');
    const start = page.locator('.status-actions button.primary.start');
    await expect(start).toHaveCSS('background-color', expected);
    expect(await contrastOnPage(start)).toBeGreaterThanOrEqual(4.5);
    if (!Object.keys(extra).length) {
      await expect(start).toHaveCSS('color', 'rgb(0, 0, 0)');
      await expect(start).toHaveCSS('box-shadow', /inset/);
    }
  }
});

test("a low fix's options open in a popover inside the window", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 658 });
  await openApp(page, asPhoto(ready));
  await showPane(page, 'enhance');
  await fix(page, 'Noise').check();
  const trigger = value(page, 'Noise');
  await trigger.click();
  const pop = page.getByRole('group', { name: 'Noise options' });
  await expect(pop).toBeVisible();
  const popBox = (await pop.boundingBox())!;
  const view = page.viewportSize()!;
  expect(popBox.x).toBeGreaterThanOrEqual(0);
  expect(popBox.y).toBeGreaterThanOrEqual(0);
  expect(popBox.x + popBox.width).toBeLessThanOrEqual(view.width + 1);
  expect(popBox.y + popBox.height).toBeLessThanOrEqual(view.height + 1);
});

test('the cost line shows a measured time, and nothing without one', async ({ page }) => {
  await openApp(page, { ...ready, estimateSeconds: 40 });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const cost = page.locator('.foot-cost');
  await expect(cost).toContainText('about 40 s');
  const first = await hostCalls(page, 'estimate_start');
  expect(first.length).toBeGreaterThan(0);
  const args = first[0].args as { mediaIds: string[]; input: { task: string } };
  expect(args.mediaIds.length).toBe(1);
  expect(args.input.task).toBe('upscale');

  // Two quick changes are one call, and the answer follows the last one.
  const before = (await hostCalls(page, 'estimate_start')).length;
  await page.getByRole('radio', { name: '3×' }).click();
  await page.getByRole('radio', { name: '2×' }).click();
  await expect(async () => {
    expect((await hostCalls(page, 'estimate_start')).length).toBe(before + 1);
  }).toPass();
  await page.waitForTimeout(700);
  expect((await hostCalls(page, 'estimate_start')).length).toBe(before + 1);
});

test('the cost line has no time when the host has no estimate', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect
    .poll(async () => (await hostCalls(page, 'estimate_start')).length)
    .toBeGreaterThan(0);
  await expect(page.locator('.panel-foot')).not.toContainText('about');
  await expect(page.locator('.foot-cost')).toHaveCount(0);
});

const background = (page: Page) =>
  page.getByRole('checkbox', { name: 'Remove background', exact: true });

test('Backgr.: Remove fills the plan, the Output line and the cost', async ({ page }) => {
  await openApp(page, asPhoto(cutout));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  // Clicking a row below the fold scrolls the body, so rows are measured inside its content.
  const top = (locator: Locator) =>
    locator.evaluate(
      (el) =>
        el.getBoundingClientRect().y -
        el.closest('.inspector-scroll')!.getBoundingClientRect().y +
        el.closest('.inspector-scroll')!.scrollTop,
    );
  const size = page.getByRole('radiogroup', { name: 'Size' });
  const quality = page.getByRole('radiogroup', { name: 'Preset' });
  const sizeTop = await top(size);
  const qualityTop = await top(quality);
  await background(page).check();
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Background/);
  await expect(page.locator('.foot-output-value')).toHaveText('PNG · transparent · Desktop');
  await expect(page.locator('.status-actions button.primary.start')).toContainText('444 MB');
  expect(Math.abs((await top(size)) - sizeTop)).toBeLessThanOrEqual(0.5);
  expect(Math.abs((await top(quality)) - qualityTop)).toBeLessThanOrEqual(0.5);
});

test('Backgr.: the keyboard ticks and unticks Remove background, with a focus ring', async ({
  page,
  browserName,
}) => {
  await openApp(page, asPhoto(cutout));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  // Keep and Remove became one checkbox: Space ticks it, a second Space keeps the background.
  const remove = background(page);
  await page.getByRole('button', { name: 'About Remove background' }).focus();
  await page.keyboard.press(
    browserName === 'webkit' && process.platform === 'darwin' ? 'Shift+Alt+Tab' : 'Shift+Tab',
  );
  await expect(remove).toBeFocused();
  await page.keyboard.press('Space');
  await expect(remove).toBeChecked();
  const ring = (locator: Locator) =>
    locator.evaluate((el) => {
      const style = getComputedStyle(el);
      const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
      return el.matches(':focus-visible') && (outline || style.boxShadow !== 'none');
    });
  expect(await ring(remove)).toBe(true);
  await page.keyboard.press('Space');
  await expect(remove).not.toBeChecked();
  expect(await ring(remove)).toBe(true);
});

test('Backgr.: nothing is cut at 1024 × 700', async ({ page }) => {
  await openApp(page, asPhoto(cutout));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await background(page).check();
  const row = background(page).locator('xpath=ancestor::div[contains(@class, "fix-row")][1]');
  const cut = await row
    .locator('.fix-name, .fix-value-text')
    .evaluateAll((els) =>
      els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
    );
  expect(cut).toEqual([]);
});

const scan = (page: Page) => page.getByRole('combobox', { name: 'Scan' });

test('Scan: an interlaced video gets the row, a progressive one does not', async ({ page }) => {
  await openApp(page, tape);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(scan(page)).toBeVisible();
  await expect(scan(page).locator('option:checked')).toHaveText('Automatic · interlaced');
});

test('Scan: a video that says it is progressive has no row', async ({ page }) => {
  await openApp(page, { ...tape, videoFieldOrder: 'progressive' });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(contentButton(page)).toBeVisible();
  await expect(scan(page)).toHaveCount(0);
});

test('Scan: Double rate changes the head, the plan line and Frames', async ({ page }) => {
  await openApp(page, tape);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await scan(page).selectOption({ label: 'Double rate · 50 fps' });
  await expect(page.locator('.panel-head-value.field-value')).toContainText('· 50 fps');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Deinterlace to 50 fps/);
  await expect(
    page.locator('#frame-rate option').filter({ hasText: '2× · 100 fps' }).first(),
  ).toBeAttached();
  const body = page.locator('.inspector-scroll');
  expect(await body.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await scan(page).evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
});

const strengthGroup = (page: Page) => page.getByRole('radiogroup', { name: 'Strength' });

async function openNoise(page: Page): Promise<void> {
  await openApp(page, asPhoto(strength));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Noise').check();
  await value(page, 'Noise').click();
}

test('Strength: the three segments fit the popover and arrow keys move between them', async ({
  page,
}) => {
  await openNoise(page);
  const group = strengthGroup(page);
  await expect(group).toBeVisible();
  const cut = await group
    .locator('button')
    .evaluateAll((els) =>
      els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
    );
  expect(cut).toEqual([]);
  const light = group.getByRole('radio', { name: 'Light' });
  const medium = group.getByRole('radio', { name: 'Medium' });
  await group.getByRole('radio', { name: 'Full' }).focus();
  await page.keyboard.press('ArrowLeft');
  await expect(medium).toBeFocused();
  await page.keyboard.press('Home');
  await expect(light).toBeFocused();
  await expect(light).toHaveAttribute('aria-checked', 'true');
  await page.keyboard.press('End');
  await expect(group.getByRole('radio', { name: 'Full' })).toHaveAttribute('aria-checked', 'true');
});

for (const scale of [100, 125]) {
  test(`Strength: a ticked row reads its model's name with the strength engine on, at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(
      page,
      asPhoto({
        ...strength,
        settings: { ...strength.settings, interface_scale: scale },
      }),
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    for (const name of ['Blur', 'JPEG artifacts', 'Noise', 'Colour']) await fix(page, name).check();
    // At Full, each row shows its model's name; Colour has no strength.
    const names = ['NAFNet GoPro Deblur', 'FBCNN Color', 'RealPLKSR Denoise', 'DDColor'];
    const rowNames = ['Blur', 'JPEG artifacts', 'Noise', 'Colour'];
    for (const [i, name] of rowNames.entries()) {
      await expect(value(page, name)).toHaveText(names[i]);
    }
    // Light on Noise: the name stays and the strength follows it.
    await value(page, 'Noise').click();
    await strengthGroup(page).getByRole('radio', { name: 'Light' }).click();
    await expect(value(page, 'Noise')).toHaveText('RealPLKSR Denoise · Light');
    await expect(value(page, 'Noise')).toHaveAttribute('title', 'RealPLKSR Denoise · Light');
    // As drawn, a space stands between the name and the dot (GUI round 2, #12): a flex row
    // drops a bare space between its items, which drew "RealPLKSR Denoise· Light".
    const dotGap = await value(page, 'Noise').evaluate((button) => {
      const name = button.querySelector('.fix-value-name')!;
      const strength = button.querySelector('.fix-value-strength')!.firstChild!;
      const dotAt = strength.textContent!.indexOf('·');
      const dot = document.createRange();
      dot.setStart(strength, dotAt);
      dot.setEnd(strength, dotAt + 1);
      return dot.getBoundingClientRect().left - name.getBoundingClientRect().right;
    });
    expect(dotGap).toBeGreaterThanOrEqual(2);
    // Spoken with its row first, as the other fix values are.
    await expect(value(page, 'Noise')).toHaveAccessibleName(
      'Noise options, RealPLKSR Denoise · Light',
    );
    // Whatever shortens, the value is whole and inside its row.
    const valueText = value(page, 'Noise').locator('.fix-value-text');
    expect(await valueText.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    const valueBox = (await valueText.boundingBox())!;
    const rowBox = (await fix(page, 'Noise').locator('../..').boundingBox())!;
    expect(valueBox.x + valueBox.width).toBeLessThanOrEqual(rowBox.x + rowBox.width);
    // The row names are never cut.
    const cut = await page
      .locator('.fix-row .fix-name, .fix-row .fix-tag')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
  });
}

test('Strength: choosing one moves no row', async ({ page }) => {
  await openNoise(page);
  const rows = page.locator('.fix-row');
  const tops = async () =>
    Promise.all((await rows.all()).map(async (row) => (await row.boundingBox())!.y));
  const before = await tops();
  await strengthGroup(page).getByRole('radio', { name: 'Light' }).click();
  await expect(value(page, 'Noise')).toHaveText('RealPLKSR Denoise · Light');
  await expect.poll(() => planText(page)).toContain('Noise (light)');
  await expect(strengthGroup(page)).toBeVisible();
  expect(await tops()).toEqual(before);
});

test('Strength: the open popover and the scroll stay put while the Time row refreshes', async ({
  page,
}) => {
  // GUI check 18 Dec, item 4: after a pick the plan and the estimate reload; the Time row in
  // the foot used to go and come back, which moved an open popover by about 23 px for good.
  await openApp(page, asPhoto({ ...strength, estimateSeconds: 240, plan: { delayMs: 250 } }));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Noise').check();
  const time = page.locator('.panel-foot .foot-cost');
  await expect(time).toContainText('4 min');
  // Watch the foot: the Time row must never be taken out while the plan and estimate refresh.
  await page.evaluate(() => {
    const win = window as unknown as { __timeRowRemoved: number };
    win.__timeRowRemoved = 0;
    const row = document.querySelector('.panel-foot .foot-cost')!;
    new MutationObserver(() => {
      if (!row.isConnected) win.__timeRowRemoved += 1;
    }).observe(document.querySelector('.panel-foot')!, { childList: true, subtree: true });
  });
  const scroll = page.locator('.inspector-scroll');
  await scroll.evaluate((el) => (el.scrollTop = el.scrollHeight));
  await value(page, 'Noise').click();
  const group = strengthGroup(page);
  await expect(group).toBeVisible();
  const before = {
    y: (await group.boundingBox())!.y,
    top: await scroll.evaluate((el) => el.scrollTop),
  };
  const asked = (await hostCalls(page, 'estimate_start')).length;
  await group.getByRole('radio', { name: 'Medium' }).click();
  await expect.poll(() => planText(page)).toContain('Noise (medium)');
  // The new estimate has arrived once the request has gone out and the row shows a time again.
  await expect
    .poll(async () => (await hostCalls(page, 'estimate_start')).length)
    .toBeGreaterThan(asked);
  await expect(time).toContainText('about 4 min');
  await expect(group).toBeVisible();
  expect((await group.boundingBox())!.y).toBe(before.y);
  expect(await scroll.evaluate((el) => el.scrollTop)).toBe(before.top);
  expect(
    await page.evaluate(() => (window as unknown as { __timeRowRemoved: number }).__timeRowRemoved),
  ).toBe(0);
});

test("Slow motion: the option's text is not cut in the select and the head fits", async ({
  page,
}) => {
  await openApp(page, slow);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const frames = page.locator('#frame-rate');
  await expect(frames).toHaveValue('slow:x2');
  await expect(frames.locator('option:checked')).toHaveText('2× slower · 24 s');
  const head = page.locator('.panel-head-value').last();
  await expect(head).toContainText(' · 24 s');
  const cut = await page
    .locator('.inspector-scroll')
    .locator('.panel-head-value, .panel-key, #frame-rate')
    .evaluateAll((els) =>
      els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
    );
  expect(cut).toEqual([]);
});

const crop = (page: Page) => page.locator('.crop-guide');

test('Stabilise: ticking moves no other row and changes no number in the head', async ({
  page,
}) => {
  await openApp(page, shaky);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const group = page.getByRole('group', {
    name: /^(Clean up|Detail & look|Clean up & detail|Motion & timing|Audio)$/,
  });
  const names = () => group.locator('.fix-name').allTextContents();
  const headBefore = await page.locator('.panel-head-value.field-value').textContent();
  const before = await names();
  expect(before[0]).toBe('Stabilise');
  const tops = () =>
    group.locator('.fix-row').evaluateAll((rows) =>
      rows.map((row) => {
        const scroll = row.closest('.inspector-scroll')!;
        return (
          row.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop
        );
      }),
    );
  const topsBefore = await tops();
  await fix(page, 'Stabilise').check();
  await expect(value(page, 'Stabilise')).toHaveText('Medium');
  expect(await names()).toEqual(before);
  // Ticking does not auto-open; opening and closing the popover moves no row.
  await expect(page.getByRole('group', { name: 'Stabilise options' })).toHaveCount(0);
  expect(await tops()).toEqual(topsBefore);
  await value(page, 'Stabilise').click();
  await expect(page.getByRole('group', { name: 'Stabilise options' })).toBeVisible();
  expect(await tops()).toEqual(topsBefore);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('group', { name: 'Stabilise options' })).toHaveCount(0);
  expect(await tops()).toEqual(topsBefore);
  await expect(page.locator('.panel-head-value.field-value')).toHaveText(headBefore ?? '');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Stabilise/);
});

test('Stabilise: the band shows while the popover is open and goes when it closes', async ({
  page,
}) => {
  await openApp(page, shaky);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Stabilise').check();
  await value(page, 'Stabilise').click();
  // Opening the popover shows the band.
  await expect(crop(page)).toHaveAttribute('data-crop', '0.05');
  await page
    .getByRole('radiogroup', { name: 'Smoothing' })
    .getByRole('radio', { name: 'Strong' })
    .click();
  await expect(crop(page)).toHaveAttribute('data-crop', '0.08');
  await page.keyboard.press('Escape');
  await expect(crop(page)).toHaveCount(0);
  await value(page, 'Stabilise').click();
  await expect(crop(page)).toHaveAttribute('data-crop', '0.08');
});

test('Dust & scratches with its model: the cost line asks for 28 MB and no row moves', async ({
  page,
}) => {
  /** The panel with the row ticked: where each Fix row and the Detail & look block start. */
  const ticked = async (shown: Page, scenario: typeof scratched) => {
    await openApp(shown, asPhoto(scenario));
    await showPane(shown, 'enhance');
    await shown.getByRole('button', { name: 'Not now' }).click();
    await fix(shown, 'Dust & scratches').check();
    await expect(value(shown, 'Dust & scratches')).toHaveText('3 marks');
    const rows = await shown.locator('.fix-row').all();
    return {
      rows: await Promise.all(rows.map(async (row) => (await row.boundingBox())!.y)),
      result: (await shown.locator('section[aria-label="Detail and look"]').boundingBox())!.y,
    };
  };
  const before = await ticked(page, scratched);
  await expect(page.locator('.panel-foot')).not.toContainText('to download');
  const other = await page.context().newPage();
  await other.setViewportSize(page.viewportSize()!);
  const after = await ticked(other, scratchedModel);
  await expect(other.locator('.status-actions button.primary.start')).toContainText('28 MB');
  await expect(
    other.getByRole('button', { name: 'Download 28 MB, then upscale all 2' }),
  ).toBeVisible();
  expect(after.rows).toHaveLength(before.rows.length);
  after.rows.forEach((y, i) => expect(Math.abs(y - before.rows[i])).toBeLessThanOrEqual(0.5));
  expect(Math.abs(after.result - before.result)).toBeLessThanOrEqual(0.5);
  await expect(fix(other, 'Dust & scratches').locator('../..')).toHaveAttribute(
    'title',
    'Repairs marks that you paint over: dust, scratches, spots, stains · 28 MB download',
  );
});

const bar = (page: Page) => page.getByRole('toolbar', { name: 'Dust & scratches' });
const well = (page: Page) => page.locator('.canvas-well');

/** Ticks Dust & scratches and opens painting on the open photo from the row's value. */
async function startPainting(page: Page, keyboard = false): Promise<void> {
  await openApp(page, scratched);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Dust & scratches').check();
  await expect(value(page, 'Dust & scratches')).toHaveText('3 marks');
  if (keyboard) {
    await value(page, 'Dust & scratches').focus();
    await page.keyboard.press('Enter');
  } else {
    await value(page, 'Dust & scratches').click();
  }
  await expect(bar(page)).toBeVisible();
  await expect(page.locator('.mask-paint path')).toHaveCount(3);
}

/** How many screen pixels one source pixel of the 1600 px wide photo takes now. */
const screenScale = async (page: Page) =>
  (await page.locator('.image-stage').boundingBox())!.width / 1600;

test('Dust & scratches: the bar fits the viewer at 1024 × 700 and wraps instead of being cut', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1024, height: 700 });
  await startPainting(page);
  const inside = async () => {
    const box = (await well(page).boundingBox())!;
    const parts = await bar(page)
      .locator('button, input, .help-tip, .paint-size-text')
      .evaluateAll((elements) =>
        elements.map((element) => {
          const r = element.getBoundingClientRect();
          return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
        }),
      );
    for (const part of parts) {
      expect(part.left).toBeGreaterThanOrEqual(box.x);
      expect(part.right).toBeLessThanOrEqual(box.x + box.width);
      expect(part.top).toBeGreaterThanOrEqual(box.y);
    }
    const cut = await bar(page)
      .locator('button, .paint-size-text')
      .evaluateAll(
        (elements) =>
          elements.filter((element) => element.scrollWidth > element.clientWidth).length,
      );
    expect(cut).toBe(0);
  };
  const barBox = (await bar(page).boundingBox())!;
  const wellBox = (await well(page).boundingBox())!;
  expect(barBox.y - wellBox.y).toBeCloseTo(8, 0);
  expect(Math.abs(barBox.x + barBox.width / 2 - (wellBox.x + wellBox.width / 2))).toBeLessThan(1);
  await inside();
  const oneLine = barBox.height;
  // A viewer narrower than the bar: it takes two lines and every control stays inside.
  await well(page).evaluate((element) => {
    (element as HTMLElement).style.width = '360px';
  });
  await expect
    .poll(async () => (await bar(page).boundingBox())!.height)
    .toBeGreaterThan(oneLine + 10);
  await inside();
});

/** The box of the pixels a stroke changed in the viewer, in page pixels. */
async function changedBox(page: Page, before: Buffer, after: Buffer, clip: Clip) {
  return page.evaluate(
    async ({ a, b, clip }) => {
      const pixels = async (data: string) => {
        const image = await createImageBitmap(await (await fetch(data)).blob());
        const canvas = new OffscreenCanvas(image.width, image.height);
        const context = canvas.getContext('2d')!;
        context.drawImage(image, 0, 0);
        return context.getImageData(0, 0, image.width, image.height);
      };
      const [one, two] = [await pixels(a), await pixels(b)];
      let [left, top, right, bottom] = [Infinity, Infinity, -Infinity, -Infinity];
      for (let y = 0; y < one.height; y += 1) {
        for (let x = 0; x < one.width; x += 1) {
          const i = (y * one.width + x) * 4;
          const change =
            Math.abs(one.data[i] - two.data[i]) +
            Math.abs(one.data[i + 1] - two.data[i + 1]) +
            Math.abs(one.data[i + 2] - two.data[i + 2]);
          if (change < 60) continue;
          left = Math.min(left, x);
          right = Math.max(right, x + 1);
          top = Math.min(top, y);
          bottom = Math.max(bottom, y + 1);
        }
      }
      return {
        left: clip.x + left,
        top: clip.y + top,
        right: clip.x + right,
        bottom: clip.y + bottom,
      };
    },
    {
      a: `data:image/png;base64,${before.toString('base64')}`,
      b: `data:image/png;base64,${after.toString('base64')}`,
      clip,
    },
  );
}

interface Clip {
  x: number;
  y: number;
  width: number;
  height: number;
}

async function strokeIsTinted(page: Page): Promise<void> {
  const wellBox = (await well(page).boundingBox())!;
  const scale = await screenScale(page);
  const size = Number(await bar(page).getByRole('slider', { name: 'Brush size' }).inputValue());
  const width = size * scale;
  const from = { x: wellBox.x + wellBox.width * 0.4, y: wellBox.y + wellBox.height * 0.62 };
  const to = { x: from.x + 90, y: from.y + 30 };
  const clip = {
    x: Math.round(from.x - width - 20),
    y: Math.round(from.y - width - 20),
    width: Math.round(to.x - from.x + 2 * width + 40),
    height: Math.round(to.y - from.y + 2 * width + 40),
  };
  // The pointer leaves the viewer, so the ring is not in either picture.
  await page.mouse.move(wellBox.x - 40, wellBox.y + 40);
  const before = await page.screenshot({ clip });
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps: 8 });
  await page.mouse.up();
  await page.mouse.move(wellBox.x - 40, wellBox.y + 40);
  const box = await changedBox(page, before, await page.screenshot({ clip }), clip);
  expect(Math.abs(box.left - (from.x - width / 2))).toBeLessThanOrEqual(2);
  expect(Math.abs(box.right - (to.x + width / 2))).toBeLessThanOrEqual(2);
  expect(Math.abs(box.top - (from.y - width / 2))).toBeLessThanOrEqual(2);
  expect(Math.abs(box.bottom - (to.y + width / 2))).toBeLessThanOrEqual(2);
}

test('Dust & scratches: a stroke is tinted where the pointer went, at 100 % and at 400 %', async ({
  page,
}) => {
  await startPainting(page);
  const zoom = page.getByRole('group', { name: 'Preview zoom' });
  for (let step = 0; step < 12; step += 1) await page.keyboard.press(']');
  await expect(zoom).toContainText('100%');
  await strokeIsTinted(page);
  await expect(page.locator('.mask-paint path')).toHaveCount(4);
  await well(page).hover();
  for (let step = 0; step < 7; step += 1)
    await zoom.getByRole('button', { name: 'Zoom in' }).click();
  await expect(zoom).toContainText(/^[−-]?\s*(4\d\d)%/);
  await strokeIsTinted(page);
  await expect(page.locator('.mask-paint path')).toHaveCount(5);
});

test('Dust & scratches: every control of the bar is reached by Tab and shows a focus ring', async ({
  page,
  browserName,
}) => {
  await startPainting(page, true);
  const names: string[] = [];
  for (let step = 0; step < 7; step += 1) {
    const focused = await page.evaluate(() => {
      const element = document.activeElement as HTMLElement | null;
      if (!element?.closest('.paint-bar')) return null;
      const style = getComputedStyle(element);
      return {
        name: element.getAttribute('aria-label') || element.textContent?.trim() || '',
        ring:
          element.matches(':focus-visible') &&
          ((style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 1) ||
            style.boxShadow !== 'none'),
      };
    });
    if (!focused) break;
    expect(focused.ring, focused.name).toBe(true);
    names.push(focused.name);
    // Safari moves focus to buttons with Option-Tab, as the Mac does by default.
    await page.keyboard.press(
      browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab',
    );
  }
  // Undo is disabled, Erase shares a roving-tabindex radiogroup with Paint, and the ? tip is out of Tab order.
  expect(names).toEqual(['Paint', 'Brush size', 'Clear', 'Done']);
});

test('Dust & scratches: the ring is as wide as the brush at the current zoom', async ({ page }) => {
  await startPainting(page);
  const ring = page.locator('.brush-ring');
  const slider = bar(page).getByRole('slider', { name: 'Brush size' });
  const wellBox = (await well(page).boundingBox())!;
  const check = async () => {
    await page.mouse.move(wellBox.x + wellBox.width / 2, wellBox.y + wellBox.height * 0.6);
    await expect(ring).toBeVisible();
    const expected = Number(await slider.inputValue()) * (await screenScale(page));
    const box = (await ring.boundingBox())!;
    expect(Math.abs(box.width - expected)).toBeLessThanOrEqual(1);
    expect(Math.abs(box.height - expected)).toBeLessThanOrEqual(1);
  };
  for (let step = 0; step < 8; step += 1) await page.keyboard.press(']');
  await check();
  const zoom = page.getByRole('group', { name: 'Preview zoom' });
  for (let step = 0; step < 3; step += 1)
    await zoom.getByRole('button', { name: 'Zoom in' }).click();
  await check();
  await page.keyboard.press('Escape');
  await expect(bar(page)).toHaveCount(0);
  await expect(ring).toHaveCount(0);
});

const lowLight = (page: Page) => fix(page, 'Low light');
const lowLightValue = (page: Page) => value(page, 'Low light');
const strengthSlider = (page: Page) => page.getByRole('slider', { name: 'Strength' });
const lowLightOptions = (page: Page) => page.getByRole('group', { name: 'Low light options' });
const HVI = 'cidnet_lowlight';
const dimInstalled = asPhoto({ ...dim, installed: [...(dim.installed ?? []), HVI] });

test('Low light: ticking fills the plan and the cost and moves no other row', async ({ page }) => {
  await openApp(page, asPhoto(dim));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const top = (locator: Locator) =>
    locator.evaluate(
      (el) =>
        el.getBoundingClientRect().y -
        el.closest('.inspector-scroll')!.getBoundingClientRect().y +
        el.closest('.inspector-scroll')!.scrollTop,
    );
  const rows = page.locator('.fix-row');
  const tops = async () => Promise.all((await rows.all()).map(top));
  const result = page.locator('section[aria-label="Detail and look"]');
  const before = { rows: await tops(), result: await top(result) };
  await expect(lowLight(page)).not.toBeChecked();
  await lowLight(page).check();
  await expect(lowLightValue(page)).toHaveText('50% · 8 MB');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Low light/);
  await expect(page.locator('.status-actions button.primary.start')).toContainText('8 MB');
  await expect(page.getByRole('button', { name: 'Download 8 MB, then upscale' })).toBeVisible();
  // Ticking does not auto-open the options; opening and closing the popover moves no row.
  await expect(lowLightOptions(page)).toHaveCount(0);
  await lowLightValue(page).click();
  await expect(lowLightOptions(page)).toBeVisible();
  const whileOpen = await tops();
  whileOpen.forEach((y, i) => expect(Math.abs(y - before.rows[i])).toBeLessThanOrEqual(0.5));
  await page.keyboard.press('Escape');
  await expect(lowLightOptions(page)).toHaveCount(0);
  const after = await tops();
  expect(after).toHaveLength(before.rows.length);
  after.forEach((y, i) => expect(Math.abs(y - before.rows[i])).toBeLessThanOrEqual(0.5));
  expect(Math.abs((await top(result)) - before.result)).toBeLessThanOrEqual(0.5);
});

test('Low light: the arrow keys change the strength by 5 and the value follows', async ({
  page,
}) => {
  await openApp(page, dimInstalled);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await lowLight(page).check();
  await expect(lowLightValue(page)).toHaveText('50%');
  // Enter on the value opens the popover and focuses the slider.
  await lowLightValue(page).focus();
  await page.keyboard.press('Enter');
  const slider = strengthSlider(page);
  await expect(slider).toBeFocused();
  const head = lowLightOptions(page).locator('.range-head b');
  await expect(head).toHaveText('50%');
  await page.keyboard.press('ArrowRight');
  await expect(head).toHaveText('55%');
  await expect(lowLightValue(page)).toHaveText('55%');
  await expect(slider).toHaveAttribute('aria-valuetext', '55 %');
  await expect.poll(() => planText(page)).toContain('Low light (55%)');
  await page.keyboard.press('Home');
  await expect(head).toHaveText('10%');
  await expect(lowLightValue(page)).toHaveText('10%');
  await page.keyboard.press('End');
  await expect(head).toHaveText('100%');
  await expect(lowLightValue(page)).toHaveText('100%');
  await page.keyboard.press('ArrowLeft');
  await expect(lowLightValue(page)).toHaveText('95%');
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(saved.settings.step_stages).toEqual([
    { step: 'lowlight', model_id: HVI, params: { lowlight_strength: 0.95 } },
  ]);
  // Escape closes the popover and returns focus to the value button.
  await page.keyboard.press('Escape');
  await expect(lowLightOptions(page)).toHaveCount(0);
  await expect(lowLightValue(page)).toBeFocused();
});

test('Low light: a release outside the popover still writes the setting and keeps it open', async ({
  page,
}) => {
  await openApp(page, dimInstalled);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await lowLight(page).check();
  await lowLightValue(page).click();
  const slider = strengthSlider(page);
  const box = (await slider.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.8, box.y + box.height / 2);
  // Let go far outside the options.
  await page.mouse.move(box.x + box.width * 0.8, box.y + 260);
  await page.mouse.up();
  await expect(lowLightOptions(page)).toHaveCount(1);
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: { params: { lowlight_strength: number } }[] };
  };
  expect(saved.settings.step_stages[0].params.lowlight_strength).toBeGreaterThan(0.6);
  await expect(lowLightValue(page)).not.toHaveText('50%');
});

test('Low light: nothing is cut at 1024 × 700 and the popover is inside the window', async ({
  page,
}) => {
  await openApp(page, asPhoto(dim));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await lowLight(page).check();
  await expect(lowLightValue(page)).toHaveText('50% · 8 MB');
  const row = lowLight(page).locator('../..');
  const cut = await row
    .locator('.fix-name, .fix-tag, .fix-value-text')
    .evaluateAll((els) =>
      els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
    );
  expect(cut).toEqual([]);
  // The popover opens inside the window.
  await lowLightValue(page).click();
  const pop = (await lowLightOptions(page).boundingBox())!;
  const view = page.viewportSize()!;
  expect(pop.x).toBeGreaterThanOrEqual(0);
  expect(pop.y).toBeGreaterThanOrEqual(0);
  expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
  expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
  const inner = await lowLightOptions(page)
    .locator('.range-head, .fix-pop-model, .fix-pop-note')
    .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
  expect(inner).toBe(0);
});

test('Low light: a device with too little memory has the row disabled with its reason', async ({
  page,
}) => {
  await openApp(page, dimSmall);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(lowLight(page)).toBeDisabled();
  await expect(lowLight(page).locator('../..')).toHaveAttribute(
    'title',
    'Not available on this device: Low light needs 6 GB of graphics memory.',
  );
  await page.getByRole('button', { name: 'About Low light' }).hover();
  await expect(page.getByRole('tooltip')).toContainText('needs 6 GB of graphics memory');
});

test('Low light: a video has no row', async ({ page }) => {
  await openApp(page, { ...video, features: [...(video.features ?? []), 'image_lowlight'] });
  await showPane(page, 'enhance');
  await expect(lowLight(page)).toHaveCount(0);
});

const reflections = (page: Page) => fix(page, 'Reflections');
const reflectionsValue = (page: Page) => value(page, 'Reflections');
const sizes = (page: Page) => page.getByRole('radiogroup', { name: 'Model size' });
const size = (page: Page, name: string) => sizes(page).getByRole('radio', { name });

test('Reflections: ticking fills the plan and the cost and moves no other row', async ({
  page,
}) => {
  await openApp(page, asPhoto(glass));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const top = (locator: Locator) =>
    locator.evaluate(
      (el) =>
        el.getBoundingClientRect().y -
        el.closest('.inspector-scroll')!.getBoundingClientRect().y +
        el.closest('.inspector-scroll')!.scrollTop,
    );
  const rows = page.locator('.fix-row');
  const tops = async () => Promise.all((await rows.all()).map(top));
  const result = page.locator('section[aria-label="Detail and look"]');
  const before = { rows: await tops(), result: await top(result) };
  await expect(reflections(page)).not.toBeChecked();
  await reflections(page).check();
  await expect(reflectionsValue(page)).toHaveText('Medium · 10.2 GB');
  await expect(reflectionsValue(page)).toHaveAccessibleName(
    'Reflections options, WindowSeat · Medium · 10.2 GB',
  );
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Reflections/);
  await expect(page.locator('.status-actions button.primary.start')).toContainText('10.2 GB');
  await expect(page.getByRole('button', { name: 'Download 10.2 GB, then upscale' })).toBeVisible();
  // Ticking does not auto-open; opening and closing the popover moves no row.
  await expect(page.getByRole('group', { name: 'Reflections options' })).toHaveCount(0);
  await reflectionsValue(page).click();
  await expect(page.getByRole('group', { name: 'Reflections options' })).toBeVisible();
  const whileOpen = await tops();
  whileOpen.forEach((y, i) => expect(Math.abs(y - before.rows[i])).toBeLessThanOrEqual(0.5));
  await page.keyboard.press('Escape');
  await expect(page.getByRole('group', { name: 'Reflections options' })).toHaveCount(0);
  const after = await tops();
  expect(after).toHaveLength(before.rows.length);
  after.forEach((y, i) => expect(Math.abs(y - before.rows[i])).toBeLessThanOrEqual(0.5));
  expect(Math.abs((await top(result)) - before.result)).toBeLessThanOrEqual(0.5);
});

test('Reflections: the arrow keys choose a size and the cost follows', async ({ page }) => {
  await openApp(page, asPhoto(glass));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  // Enter on the value opens the popover and focuses the checked size (Medium).
  await reflections(page).check();
  await reflectionsValue(page).focus();
  await page.keyboard.press('Enter');
  await expect(size(page, 'Medium')).toBeFocused();
  await page.keyboard.press('ArrowLeft');
  await expect(size(page, 'Small')).toBeChecked();
  await expect(page.locator('.status-actions button.primary.start')).toContainText('7.9 GB');
  await page.keyboard.press('ArrowRight');
  await expect(size(page, 'Medium')).toBeChecked();
  await expect(page.locator('.status-actions button.primary.start')).toContainText('10.2 GB');
  await page.keyboard.press('End');
  await expect(size(page, 'Large')).toBeChecked();
  await expect(page.locator('.status-actions button.primary.start')).toContainText('13.5 GB');
  await expect(reflectionsValue(page)).toHaveText('Large · 13.5 GB');
  await page.keyboard.press('Home');
  await expect(size(page, 'Small')).toBeChecked();
  await expect(page.locator('.status-actions button.primary.start')).toContainText('7.9 GB');
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(saved.settings.step_stages).toEqual([{ step: 'dereflect', model_id: 'windowseat_q2' }]);
  // Choosing by key starts no download.
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
  // Escape closes the popover and returns focus to the value button.
  await page.keyboard.press('Escape');
  await expect(page.getByRole('group', { name: 'Reflections options' })).toHaveCount(0);
  await expect(reflectionsValue(page)).toBeFocused();
});

test('Reflections: a size that does not fit is passed over', async ({ page }) => {
  await openApp(page, asPhoto(glassMid));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await reflections(page).check();
  await reflectionsValue(page).click();
  await expect(size(page, 'Medium')).toBeChecked();
  await expect(size(page, 'Large')).toBeDisabled();
  await expect(size(page, 'Large')).toHaveAttribute('title', 'Needs 16 GB of GPU memory.');
  await size(page, 'Medium').focus();
  await page.keyboard.press('ArrowRight');
  await expect(size(page, 'Small')).toBeChecked();
  await page.keyboard.press('End');
  await expect(size(page, 'Medium')).toBeChecked();
});

test('Reflections: a popover opened near the foot of the panel clears the viewport edge and stays clickable', async ({
  page,
}) => {
  await openApp(page, asPhoto(glassMid));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await reflections(page).check();
  // The download state: the footer carries the cost line, which makes it taller.
  await expect(page.locator('.status-actions button.primary.start')).toContainText('10.2 GB');
  await reflectionsValue(page).click();
  const popEl = page.getByRole('group', { name: 'Reflections options' });
  const link = popEl.getByRole('button', { name: 'See it on this photo' });
  await expect(link).toBeVisible();
  const view = page.viewportSize()!;
  const pop = (await popEl.boundingBox())!;
  expect(pop.y).toBeGreaterThanOrEqual(0);
  expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
  const box = (await link.boundingBox())!;
  const onTop = await page.evaluate(
    ([x, y]) => document.elementFromPoint(x, y)?.textContent?.trim(),
    [box.x + box.width / 2, box.y + box.height / 2],
  );
  expect(onTop).toBe('See it on this photo');
});

for (const scale of [100, 125]) {
  test(`the Noise list is inside the window and its footer can be reached at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(
      page,
      asPhoto({
        ...strength,
        settings: { ...strength.settings, interface_scale: scale },
      }),
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await fix(page, 'Noise').check();
    await value(page, 'Noise').click();
    const pop = page.getByRole('group', { name: 'Noise options' });
    const menu = pop.getByRole('menu', { name: 'Model for Noise' });
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('menuitemradio')).toHaveCount(4);
    const view = page.viewportSize()!;
    const box = (await pop.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(view.width);
    expect(box.y + box.height).toBeLessThanOrEqual(view.height);
    // Nothing runs out of the options.
    const inner = (await menu.boundingBox())!;
    expect(inner.x).toBeGreaterThanOrEqual(box.x);
    expect(inner.x + inner.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
    const cut = await pop
      .locator('.seg-inline button')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    // The foot is reachable: the library link is inside the options and the window.
    const foot = pop.getByRole('button', { name: 'All 3 models…' });
    await foot.scrollIntoViewIfNeeded();
    const footBox = (await foot.boundingBox())!;
    expect(footBox.y + footBox.height).toBeLessThanOrEqual(view.height);
    expect(footBox.x + footBox.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
  });
}

for (const scale of [100, 125] as const) {
  test(`Blur and Noise popover model names fit without clipping at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(
      page,
      asPhoto({
        ...strength,
        settings: { ...strength.settings, interface_scale: scale },
      }),
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();

    for (const step of ['Blur', 'Noise'] as const) {
      await fix(page, step).check();
      await value(page, step).click();
      const pop = page.getByRole('group', { name: `${step} options` });
      const menu = pop.getByRole('menu', { name: `Model for ${step}` });
      await expect(menu).toBeVisible();
      const cutNames = await menu
        .locator('.picker-name')
        .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
      expect(cutNames).toBe(0);
      await page.keyboard.press('Escape');
    }
  });
}

test('All 3 models… opens the library on Noise', async ({ page }) => {
  await openApp(page, asPhoto(strength));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Noise').check();
  await value(page, 'Noise').click();
  await page
    .getByRole('group', { name: 'Noise options' })
    .getByRole('button', { name: 'All 3 models…' })
    .click();
  const library = page.getByRole('dialog', { name: 'Model library' });
  await expect(library).toBeVisible();
  await expect(library).toContainText('Noise');
});

for (const scale of [100, 125]) {
  test(`Reflections: nothing is cut at interface_scale ${scale} and the popover is inside the window`, async ({
    page,
  }) => {
    await openApp(
      page,
      asPhoto({ ...glass, settings: { ...glass.settings, interface_scale: scale } }),
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await reflections(page).check();
    await reflectionsValue(page).click();
    await size(page, 'Large').click();
    await expect(reflectionsValue(page)).toHaveText('Large · 13.5 GB');
    await page.keyboard.press('Escape');
    const row = reflections(page).locator('../..');
    // The value may end in an ellipsis at a larger interface; its title and the cost line hold it.
    const cut = await row
      .locator(scale === 100 ? '.fix-name, .fix-tag, .fix-value-text' : '.fix-name, .fix-tag')
      .evaluateAll((els) =>
        els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
      );
    expect(cut).toEqual([]);
    await expect(reflectionsValue(page)).toHaveAccessibleName(
      'Reflections options, WindowSeat · Large · 13.5 GB',
    );
    await reflectionsValue(page).click();
    const options = page.getByRole('group', { name: 'Reflections options' });
    const pop = (await options.boundingBox())!;
    const view = page.viewportSize()!;
    expect(pop.x).toBeGreaterThanOrEqual(0);
    expect(pop.y).toBeGreaterThanOrEqual(0);
    expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
    expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
    for (const name of ['Small', 'Medium', 'Large']) {
      const box = (await size(page, name).boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(pop.x);
      expect(box.x + box.width).toBeLessThanOrEqual(pop.x + pop.width);
    }
    const inner = await options
      .locator('.fix-pop-model, .fix-pop-note')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(inner).toBe(0);
  });
}

test('Reflections: a card with too little memory has the row disabled with its reason', async ({
  page,
}) => {
  await openApp(page, glassSmall);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(reflections(page)).toBeDisabled();
  await expect(reflections(page).locator('../..')).toHaveAttribute(
    'title',
    'Not available on this device: Reflections needs a graphics card with 8 GB of memory.',
  );
  await page.getByRole('button', { name: 'About Reflections' }).hover();
  await expect(page.getByRole('tooltip')).toContainText(
    'needs a graphics card with 8 GB of memory',
  );
});

test('Reflections: Windows has no row', async ({ page }) => {
  await openApp(page, windows);
  await showPane(page, 'enhance');
  await expect(reflections(page)).toHaveCount(0);
});

test('Reflections: a video has no row', async ({ page }) => {
  await openApp(page, { ...video, features: [...(video.features ?? []), 'image_dereflect'] });
  await showPane(page, 'enhance');
  await expect(reflections(page)).toHaveCount(0);
});

const finishGroup = (page: Page) => page.getByRole('group', { name: 'Detail & look' });
const finishRow = (page: Page, name: string) =>
  finishGroup(page).getByRole('checkbox', { name, exact: true }).locator('../..');

test('Finish is the last row of the Result block for a photo and a video', async ({ page }) => {
  // Finish became Detail & look, a block of its own under Clean up with every row shown.
  for (const scenario of [ready, video]) {
    await openApp(page, asPhoto(scenario));
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const group = finishGroup(page);
    await expect(group.getByRole('checkbox')).toHaveCount(2);
    for (const name of ['Dehalo', 'Natural sharpen'])
      await expect(group.getByRole('checkbox', { name, exact: true })).not.toBeChecked();
    await expect(page.locator('.enhance-pane').getByRole('button', { name: /^More/ })).toHaveCount(
      0,
    );
    const cleanUp = page.getByRole('group', { name: /^Clean up/ });
    expect((await group.boundingBox())!.y).toBeGreaterThan((await cleanUp.boundingBox())!.y);
    const sizeBox = (await page.getByRole('radiogroup', { name: 'Size' }).boundingBox())!;
    expect((await group.boundingBox())!.y).toBeGreaterThan(sizeBox.y);
  }
});

test('the plan line names Natural sharpen after the upscale', async ({ page }) => {
  await openApp(page, asPhoto(ready));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await finishRow(page, 'Natural sharpen').getByRole('checkbox').check();
  await expect(finishRow(page, 'Natural sharpen').locator('.fix-value')).toHaveText('Medium');
  await expect(page.locator('.foot-plan')).toHaveAttribute(
    'title',
    /^Upscale 4× → Natural sharpen\s*$/,
  );
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(saved.settings.step_stages).toEqual([{ step: 'sharpen', params: { strength: 0.5 } }]);
});

for (const scale of [100, 125]) {
  test(`Finish: the popover is inside the window and nothing is cut at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(
      page,
      asPhoto({ ...ready, settings: { ...ready.settings, interface_scale: scale } }),
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const head = page.locator('.finish-head');
    const column = (await page.locator('.inspector-scroll').boundingBox())!;
    const tip = (await head.getByRole('button', { name: 'About Detail & look' }).boundingBox())!;
    expect(tip.x + tip.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    // The head fits on one line.
    expect((await head.boundingBox())!.height).toBeLessThan(40 * (scale / 100));
    // Clicking the value opens the row's popover inside the window.
    await finishRow(page, 'Dehalo').getByRole('checkbox').check();
    await finishRow(page, 'Dehalo').locator('.fix-value').click();
    const options = page.getByRole('group', { name: 'Dehalo options' });
    const pop = (await options.boundingBox())!;
    const view = page.viewportSize()!;
    expect(pop.x).toBeGreaterThanOrEqual(0);
    expect(pop.y).toBeGreaterThanOrEqual(0);
    expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
    expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
    const cut = await options
      .locator('.seg-inline button')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    // Escape closes the popover and returns focus to the value button.
    await page.keyboard.press('Escape');
    await expect(options).toHaveCount(0);
    await expect(finishRow(page, 'Dehalo').locator('.fix-value')).toBeFocused();
  });
}

test('Film grain joins the preview plan and saves its slider only on release', async ({ page }) => {
  await openApp(page, asPhoto({ ...grainy, installed: [...(grainy.installed ?? []), 'hat_s_x4'] }));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await finishRow(page, 'Film grain').getByRole('checkbox').check();
  await expect(finishRow(page, 'Film grain').locator('.fix-value')).toHaveText('25% · 1 px');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Upscale 4× → Film grain\s*$/);
  // Trying another upscaler opens the unified comparison pill with grain in the preview request.
  await page
    .getByRole('region', { name: 'Upscale' })
    .getByRole('button', { name: /^Upscale model,/ })
    .click();
  await page
    .getByRole('group', { name: 'Upscale model options' })
    .getByRole('button', { name: /^All \d+ models…$/ })
    .click();
  const library = page.getByRole('dialog', { name: 'Model library' });
  await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
  await library.getByRole('button', { name: 'Try on this photo' }).click();
  await expect(library).toHaveCount(0);
  await showPane(page, 'preview');
  await expect(
    page
      .getByRole('group', { name: 'Preview square controls' })
      .getByRole('radiogroup', { name: 'Compare models' }),
  ).toBeVisible();
  await expect
    .poll(async () => {
      const reqs = (await hostCalls(page, 'request_patch_preview')).map(
        (call) => call.args as { input?: { step_stages?: { step: string }[] } },
      );
      return reqs.some((req) => req.input?.step_stages?.some((s) => s.step === 'grain'));
    })
    .toBe(true);
  await showPane(page, 'enhance');
  const grainValue = finishRow(page, 'Film grain').locator('.fix-value');
  if ((await grainValue.getAttribute('aria-expanded')) !== 'true') await grainValue.click();
  const before = (await hostCalls(page, 'save_settings')).length;
  await page.getByRole('slider', { name: 'Amount' }).evaluate((input: HTMLInputElement) => {
    input.value = '70';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await expect(
    page.getByRole('group', { name: 'Film grain options' }).locator('.range-head b').first(),
  ).toHaveText('70%');
  await expect(finishRow(page, 'Film grain').locator('.fix-value')).toHaveText('70% · 1 px');
  // Nothing is saved while it moves.
  expect((await hostCalls(page, 'save_settings')).length).toBe(before);
  await page.getByRole('slider', { name: 'Amount' }).evaluate((input: HTMLInputElement) => {
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await expect
    .poll(async () => {
      const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
        settings: { step_stages: { params: { strength: number } }[] };
      };
      return saved.settings.step_stages[0].params.strength;
    })
    .toBe(70);
});

test('the plan line names Text right after the upscale', async ({ page }) => {
  await openApp(page, asPhoto(lettered));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await finishRow(page, 'Natural sharpen').getByRole('checkbox').check();
  await finishRow(page, 'Text').getByRole('checkbox').check();
  await expect(finishRow(page, 'Text').locator('.fix-tag')).toHaveCount(0);
  await expect(finishRow(page, 'Text').locator('.fix-value')).toHaveText('Check…');
  await expect(page.locator('.foot-plan')).toHaveAttribute(
    'title',
    /^Upscale 4× → Text → Natural sharpen\s*$/,
  );
  // Same size has no enlargement: the row and its Check… button say so and stay ticked.
  await page.getByRole('radio', { name: 'Same size' }).click();
  await expect(finishRow(page, 'Text')).toHaveAttribute(
    'title',
    'Needs an enlargement: at Same size the text is not redrawn.',
  );
  await expect(finishRow(page, 'Text').getByRole('checkbox')).toBeChecked();
  await expect(finishRow(page, 'Text').getByRole('checkbox')).toBeEnabled();
  await expect(finishRow(page, 'Text').locator('.fix-value')).toBeDisabled();
  await expect(finishRow(page, 'Text').locator('.fix-value')).toHaveAttribute(
    'title',
    'Needs an enlargement: at Same size the text is not redrawn.',
  );
});

test('Text has no Check… value when text_detect or text_mask is missing', async ({ page }) => {
  await openApp(
    page,
    asPhoto({
      ...lettered,
      features: lettered.features!.filter((feature) => feature !== 'text_detect'),
    }),
  );
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await finishRow(page, 'Text').getByRole('checkbox').check();
  await expect(finishRow(page, 'Text').locator('.fix-value')).toHaveCount(0);
});

test('Detail & look shows all its rows above the foot once scrolled to, with an overflow cue', async ({
  page,
}) => {
  // There is no More to expand any longer: every row is listed, and the body scrolls to them.
  await openApp(page, asPhoto(lettered));
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await finishGroup(page).scrollIntoViewIfNeeded();
  const scroller = page.locator('.inspector-scroll');
  const scrollBox = (await scroller.boundingBox())!;
  const footBox = (await page.locator('.panel-foot').boundingBox())!;
  for (const name of ['Text', 'Dehalo', 'Natural sharpen']) {
    const rowBox = (await finishRow(page, name).boundingBox())!;
    expect(rowBox.y).toBeGreaterThanOrEqual(scrollBox.y - 0.5);
    expect(rowBox.y + rowBox.height).toBeLessThanOrEqual(scrollBox.y + scrollBox.height + 0.5);
    expect(rowBox.y + rowBox.height).toBeLessThanOrEqual(footBox.y + 0.5);
  }
  const overflows = await scroller.evaluate((el) => el.scrollHeight > el.clientHeight + 1);
  if (overflows) {
    const cueOpacity = await scroller.evaluate((el) => {
      const top = Number(getComputedStyle(el, '::before').opacity);
      const bottom = Number(getComputedStyle(el, '::after').opacity);
      return Math.max(top, bottom);
    });
    expect(cueOpacity).toBeGreaterThan(0);
  }
});

test('panel chrome text is not selectable while messages and text fields stay selectable', async ({
  page,
}) => {
  await openApp(page, {
    ...ready,
    settings: { ...ready.settings, output_scale: 1, fixes: [] },
  });
  await showPane(page, 'enhance');

  const chromeChecks = await page.evaluate(() => {
    const selectors = [
      '.foot-advanced-key',
      '.foot-output-key',
      '.panel-head-title',
      '.panel-label',
      '.fix-name',
    ];
    return selectors.map((selector) => {
      const el = document.querySelector<HTMLElement>(selector);
      const style = el ? getComputedStyle(el) : null;
      return {
        selector,
        found: Boolean(el),
        userSelect: style?.userSelect ?? '',
        webkitUserSelect: style?.webkitUserSelect ?? '',
      };
    });
  });
  for (const item of chromeChecks) {
    expect(item.found, item.selector).toBe(true);
    expect(item.userSelect === 'none' || item.webkitUserSelect === 'none', item.selector).toBe(
      true,
    );
  }

  // Dragging across the Advanced settings row must not select "Advanced".
  const adv = page.locator('.foot-advanced-key');
  const box = (await adv.boundingBox())!;
  await page.mouse.move(box.x + 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width - 2, box.y + box.height / 2);
  await page.mouse.up();
  expect(await page.evaluate(() => window.getSelection()?.toString() ?? '')).toBe('');

  // Copyable warning message in the foot stays selectable.
  const warning = page.locator('.panel-foot .inline-warning').first();
  await expect(warning).toBeVisible();
  const warnSelect = await warning.evaluate((el) => getComputedStyle(el).userSelect);
  expect(warnSelect).not.toBe('none');

  // Edit prompt textarea stays selectable.
  await page.getByRole('radio', { name: 'Edit', exact: true }).click();
  const prompt = page.locator('textarea');
  await expect(prompt).toBeVisible();
  const promptSelect = await prompt.evaluate((el) => getComputedStyle(el).userSelect);
  expect(promptSelect).not.toBe('none');
});

test('a stand-in is listed and cannot be chosen', async ({ page }) => {
  await openApp(page, {
    ...lettered,
    settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
  });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.locator('.fix-value[data-paints="text"]').click();
  const bar = page.getByRole('toolbar', { name: 'Text' });
  await bar.getByRole('button', { name: /2 lines/ }).click();

  const popover = page.getByRole('group', { name: 'Find text' });
  const menu = popover.getByRole('menu', { name: 'Redraw' });
  await expect(menu).toBeVisible();
  const options = menu.getByRole('menuitemradio');
  await expect(options).toHaveCount(2);
  await expect(options.nth(0)).toHaveText(/Standard/);
  await expect(options.nth(0)).toHaveAttribute('aria-checked', 'true');
  await expect(options.nth(1)).toHaveText(/LocalSR Text v3 · soon/);
  await expect(options.nth(1)).toBeDisabled();
  await expect(options.nth(1)).toHaveAttribute('title', 'Coming in an update.');

  const savesBefore = (await hostCalls(page, 'save_settings')).length;
  // Pointer cannot choose the stand-in.
  await options.nth(1).click({ force: true });
  await expect(options.nth(0)).toHaveAttribute('aria-checked', 'true');
  await expect(options.nth(1)).toHaveAttribute('aria-checked', 'false');

  // Keyboard navigation skips the disabled stand-in and never selects it.
  await options.nth(0).focus();
  await page.keyboard.press('ArrowDown');
  await expect(options.nth(0)).toBeFocused();
  await page.keyboard.press('End');
  await expect(options.nth(0)).toBeFocused();
  expect((await hostCalls(page, 'save_settings')).length).toBe(savesBefore);
});

test('opening a fix or finish popover shifts no panel row and stays inside 880×640', async ({
  page,
}) => {
  await page.setViewportSize({ width: 880, height: 640 });
  await openApp(page, asPhoto(strength));
  await showPane(page, 'enhance');
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();

  const rows = page.locator('.fix-row');
  const contentTop = (element: Locator) =>
    element.evaluate((el) => {
      const scroll = el.closest('.inspector-scroll')!;
      return el.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop;
    });
  const tops = async () => Promise.all((await rows.all()).map(contentTop));

  await fix(page, 'Noise').check();
  await fix(page, 'Blur').check();
  await finishRow(page, 'Dehalo').getByRole('checkbox').check();
  const noiseTrigger = value(page, 'Noise');
  const dehaloTrigger = finishRow(page, 'Dehalo').locator('.fix-value');
  // Close any open surface first so we measure the closed baseline.
  if ((await noiseTrigger.getAttribute('aria-expanded')) === 'true') await noiseTrigger.click();
  if ((await dehaloTrigger.getAttribute('aria-expanded')) === 'true') await dehaloTrigger.click();
  const baseline = await tops();

  // Opening Noise options must use a Popover, move no row, and stay within 880×640.
  await noiseTrigger.click();
  const noisePop = page.getByRole('group', { name: 'Noise options' });
  await expect(noisePop).toBeVisible();
  await expect(page.locator('.inline-tray')).toHaveCount(0);
  const afterNoise = await tops();
  afterNoise.forEach((y, i) => expect(Math.abs(y - baseline[i])).toBeLessThanOrEqual(0.5));
  const noiseBox = (await noisePop.boundingBox())!;
  expect(noiseBox.x).toBeGreaterThanOrEqual(0);
  expect(noiseBox.y).toBeGreaterThanOrEqual(0);
  expect(noiseBox.x + noiseBox.width).toBeLessThanOrEqual(880);
  expect(noiseBox.y + noiseBox.height).toBeLessThanOrEqual(640);

  // Close Noise popover before opening Dehalo (floating popover sits over lower rows at 880×640).
  await page.keyboard.press('Escape');
  await expect(noisePop).toHaveCount(0);

  // Opening Dehalo options (FinishList) must also move no row and stay within 880×640.
  await dehaloTrigger.click();
  const dehaloPop = page.getByRole('group', { name: 'Dehalo options' });
  await expect(dehaloPop).toBeVisible();
  const afterDehalo = await tops();
  afterDehalo.forEach((y, i) => expect(Math.abs(y - baseline[i])).toBeLessThanOrEqual(0.5));
  const dehaloBox = (await dehaloPop.boundingBox())!;
  expect(dehaloBox.x).toBeGreaterThanOrEqual(0);
  expect(dehaloBox.y).toBeGreaterThanOrEqual(0);
  expect(dehaloBox.x + dehaloBox.width).toBeLessThanOrEqual(880);
  expect(dehaloBox.y + dehaloBox.height).toBeLessThanOrEqual(640);
});

test('astro: content, stretch and the blur amount', async ({ page }) => {
  await openApp(page, {
    photos: 0,
    fits: { name: 'M31.fits', bits: 32, linear: true, mono: true },
    worker: 'ready',
    features: ['image_multi_fix', 'fix_strength', 'image_fits', 'diagnosis'],
    extraModels: [
      {
        model_id: 'localsr_astro_deconv_x1',
        name: 'AstroDeconv',
        display_name: 'AstroDeconv',
        native_scale: 1,
        purposes: ['deblur'],
        fixes: ['blur'],
        content: ['astro'],
        parameters: ['amount'],
        preset_eligible: false,
        commercial_use_allowed: true,
        availability: 'available',
        installed: true,
        size_bytes: 24_000_000,
      },
      {
        model_id: 'localsr_astro_denoise_x1',
        name: 'AstroDenoise',
        display_name: 'AstroDenoise',
        native_scale: 1,
        purposes: ['denoise'],
        fixes: ['noise'],
        content: ['astro'],
        preset_eligible: false,
        commercial_use_allowed: true,
        availability: 'available',
        installed: true,
        size_bytes: 22_000_000,
      },
    ],
    suggestions: {},
    settings: {
      task: 'upscale',
      output_scale: 4,
      auto_detect_content: true,
      suggestions: true,
      fits_stretch: 'auto',
    },
  });
  await showPane(page, 'enhance');
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();

  // Photo facts line shows FITS, bit depth, and mono (dimensions live in the viewer header).
  await expect(page.locator('.pane-heading-facts')).toHaveText('FITS · 32-bit · mono');

  // Content auto-detects Astro (Auto) and Size starts at Same.
  await expect(contentButton(page)).toHaveAccessibleName('Content, Astro (Auto)');
  await expect(contentButton(page)).toHaveText('Astro (Auto)');
  await expect(page.getByRole('radio', { name: 'Same size' })).toHaveAttribute(
    'aria-checked',
    'true',
  );

  // Stretch row shows for linear FITS and writes fits_stretch.
  const stretch = page.getByRole('radiogroup', { name: 'Stretch' });
  await expect(stretch).toBeVisible();
  await expect(stretch.getByRole('radio', { name: 'Automatic' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await stretch.getByRole('radio', { name: 'None' }).click();
  await expect(stretch.getByRole('radio', { name: 'None' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect
    .poll(
      async () =>
        (
          (await hostCalls(page, 'save_settings')).at(-1)?.args as {
            settings?: { fits_stretch?: string };
          }
        )?.settings?.fits_stretch,
    )
    .toBe('none');

  // Ticking Blur picks AstroDeconv with Amount slider (default 50%) and Astro copy.
  await expect(page.locator('.fix-row[data-step="blur"]')).toHaveAttribute(
    'title',
    'Sharpens stars and fine detail blurred by the air and by tracking.',
  );
  await expect(page.locator('.fix-row[data-step="noise"]')).toHaveAttribute(
    'title',
    'Removes the grain of a stacked picture and keeps faint stars.',
  );
  await fix(page, 'Blur').check();
  const blurValue = value(page, 'Blur');
  await expect(blurValue).toHaveText('AstroDeconv · 50%');
  await blurValue.click();
  const blurPop = page.getByRole('group', { name: 'Blur options' });
  const amountSlider = blurPop.getByRole('slider', { name: 'Amount' });
  await expect(amountSlider).toHaveValue('50');
  await amountSlider.evaluate((input: HTMLInputElement) => {
    input.value = '75';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await expect(blurValue).toHaveText('AstroDeconv · 75%');
  await expect
    .poll(async () => {
      const saved = (await hostCalls(page, 'save_settings')).at(-1)?.args as {
        settings?: { fix_stages?: { fix: string; params?: { amount?: number } }[] };
      };
      return saved?.settings?.fix_stages?.find((s) => s.fix === 'blur')?.params?.amount;
    })
    .toBe(0.75);
  await page.keyboard.press('Escape');

  // Output sheet lists FITS enabled for a FITS photo.
  await page.locator('.foot-output').click();
  const fitsOpt = page.locator('#format option[value="fits"]');
  await expect(fitsOpt).toHaveText('FITS');
  await expect(fitsOpt).toBeEnabled();
  await page.keyboard.press('Escape');

  // Suggest is not offered for Astro content.
  await page.getByRole('button', { name: 'Suggest' }).click();
  await expect(page.locator('.recipe-draft')).toContainText(
    'Not offered: astro photos are not checked',
  );
});
