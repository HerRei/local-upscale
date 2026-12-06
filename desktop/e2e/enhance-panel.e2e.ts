import { expect, test, type Locator, type Page } from '@playwright/test';
import { contrastOnPage, openApp, openUpscalerLibrary, showPane } from './app';
import { hostCalls } from './fake-host';
import {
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
  page.getByRole('group', { name: 'Fix' }).getByRole('checkbox', { name, exact: true });
const value = (page: Page, name: string) => fix(page, name).locator('../..').locator('.fix-value');

for (const scale of [100, 125]) {
  test(`the Upscaler row is labelled, names its model and opens the library, at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(page, { ...ready, settings: { ...ready.settings, interface_scale: scale } });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const result = page.getByRole('region', { name: 'Result' });
    const label = result.locator('.panel-label', { hasText: 'Upscaler' });
    const row = label.locator('xpath=ancestor::*[contains(@class,"panel-row")][1]');
    const button = row.getByRole('button', { name: 'Change the upscaler' });
    await expect(button).toHaveText('LocalSR Photo S');
    // It sits under Size, nothing in it is cut, and the label and value share a line.
    const size = (await page.getByRole('radiogroup', { name: 'Size' }).boundingBox())!;
    const box = (await row.boundingBox())!;
    expect(box.y).toBeGreaterThan(size.y);
    const cut = await row
      .locator('.panel-label, .result-model-name')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    const column = (await page.locator('.inspector-scroll').boundingBox())!;
    const value = (await button.boundingBox())!;
    expect(value.x + value.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    // The row opens its list; the library is one click further.
    await button.click();
    await expect(page.getByRole('menu', { name: 'Upscaler model' })).toBeVisible();
    await page.getByRole('button', { name: /^All \d+ models…$/ }).click();
    await expect(page.getByRole('dialog', { name: 'Model library' })).toBeVisible();
    // At Same size the row is gone.
    await page.keyboard.press('Escape');
    await page.getByRole('radio', { name: 'Same size' }).click();
    await expect(page.getByRole('button', { name: 'Change the upscaler' })).toHaveCount(0);
  });
}

for (const scale of [100, 125]) {
  test(`the Upscaler list is inside the window at interface_scale ${scale}`, async ({ page }) => {
    await openApp(page, { ...ready, settings: { ...ready.settings, interface_scale: scale } });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('button', { name: 'Change the upscaler' }).click();
    const pop = page.locator('.pop');
    const menu = pop.getByRole('menu', { name: 'Upscaler model' });
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('menuitemradio')).toHaveCount(4);
    const view = page.viewportSize()!;
    const box = (await pop.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(view.width);
    expect(box.y + box.height).toBeLessThanOrEqual(view.height);
    const cut = await pop
      .locator('.picker-name, .picker-sub, .picker-option')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    // The foot can be reached: its library link is whole, inside the popover and the window.
    const foot = pop.getByRole('button', { name: /^All \d+ models…$/ });
    await foot.scrollIntoViewIfNeeded();
    const footBox = (await foot.boundingBox())!;
    expect(footBox.x + footBox.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
    expect(footBox.y + footBox.height).toBeLessThanOrEqual(view.height);
  });
}

test('Quality is the second row for a photo, a video and with no file', async ({ page }) => {
  for (const scenario of [ready, video, empty]) {
    await openApp(page, scenario);
    await showPane(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    const task = page.getByRole('group', { name: 'Task' });
    const quality = page.getByRole('group', { name: 'Quality' });
    await expect(quality).toBeVisible();
    const taskBox = (await task.boundingBox())!;
    const qualityBox = (await quality.boundingBox())!;
    expect(qualityBox.y).toBeGreaterThan(taskBox.y);
    // Directly under Task, before the photo's own section and before Size.
    expect(qualityBox.y - (taskBox.y + taskBox.height)).toBeLessThan(40);
    const content = page.getByRole('radiogroup', { name: 'Content' });
    if (await content.isVisible())
      expect((await content.boundingBox())!.y).toBeGreaterThan(qualityBox.y);
    const size = page.getByRole('radiogroup', { name: 'Size' });
    if (await size.isVisible()) expect((await size.boundingBox())!.y).toBeGreaterThan(qualityBox.y);
    await expect(quality.getByRole('button', { name: 'Quick' })).toBeVisible();
    await expect(quality.getByRole('button', { name: 'Best' })).toBeVisible();
  }
});

test('pressing Best changes the Noise row to NAFNet SIDD Width64', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Noise').check();
  await expect(value(page, 'Noise')).toHaveText('RealPLKSR Denoise');
  await page.getByRole('group', { name: 'Quality' }).getByRole('button', { name: 'Best' }).click();
  await expect(value(page, 'Noise')).toHaveText('NAFNet SIDD Width64');
  await page.getByRole('group', { name: 'Quality' }).getByRole('button', { name: 'Quick' }).click();
  await expect(value(page, 'Noise')).toHaveText('RealPLKSR Denoise');
});

test('photo rows stay put as fixes and Same size are chosen', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const body = page.locator('.inspector-scroll');
  const size = page.getByRole('radiogroup', { name: 'Size' });
  const rows = page.locator('.fix-row');
  const top = async () =>
    Promise.all((await rows.all()).map(async (row) => (await row.boundingBox())!.y));
  const initial = await top();
  const sizeTop = (await size.boundingBox())!.y;
  const bodyBox = (await body.boundingBox())!;
  const foot = page.locator('.panel-foot');
  let footTop = (await foot.boundingBox())!.y;
  if (page.viewportSize()!.height === 700)
    expect(sizeTop + (await size.boundingBox())!.height).toBeLessThanOrEqual(
      bodyBox.y + bodyBox.height,
    );
  for (const name of ['Blur', 'JPEG artifacts', 'Noise', 'Colour']) {
    await fix(page, name).check();
    await expect(page.locator('.foot-plan')).toContainText(
      name === 'JPEG artifacts' ? 'JPEG' : name,
    );
    const nextFootTop = (await foot.boundingBox())!.y;
    if (name === 'Blur') expect(nextFootTop).toBeLessThan(footTop);
    else expect(Math.abs(nextFootTop - footTop)).toBeLessThanOrEqual(0.5);
    footTop = nextFootTop;
    const current = await top();
    current.forEach((y, i) => expect(Math.abs(y - initial[i])).toBeLessThanOrEqual(0.5));
    expect(Math.abs((await size.boundingBox())!.y - sizeTop)).toBeLessThanOrEqual(0.5);
  }
  await page.getByRole('radio', { name: 'Same size' }).click();
  expect(Math.abs((await size.boundingBox())!.y - sizeTop)).toBeLessThanOrEqual(0.5);
  await expect(page.getByRole('radio', { name: 'Photo' })).toBeDisabled();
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
  const sheet = page.getByRole('group', { name: 'Plan' });
  await expect(sheet).toBeVisible();
  expect((await sheet.boundingBox())!.y).toBeLessThan((await foot.boundingBox())!.y);
  await page.keyboard.press('Escape');
  await expect(sheet).toHaveCount(0);
  await expect(page.locator('.foot-plan')).toBeFocused();
});

// WebKit on macOS reaches buttons with Alt+Tab, not Tab.
const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

test('fix popover opens by keyboard and returns focus', async ({ page, browserName }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await fix(page, 'Noise').check();
  const trigger = value(page, 'Noise');
  await trigger.focus();
  await page.keyboard.press('Enter');
  const pop = page.getByRole('group', { name: 'Noise options' });
  await expect(pop).toBeVisible();
  // The focus starts on the chosen model; Tab goes on to the foot.
  await expect(pop.getByRole('menuitemradio', { checked: true })).toBeFocused();
  await page.keyboard.press(tabKey(browserName));
  await expect(
    pop.getByRole('button', { name: /^(All \d+ models|Open in the library)…$/ }),
  ).toBeFocused();
  await page.keyboard.press(`Shift+${tabKey(browserName)}`);
  await expect(pop.getByRole('menuitemradio', { checked: true })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(trigger).toBeFocused();
  await page.keyboard.press('Enter');
  for (let step = 0; step < 6 && (await pop.count()) > 0; step += 1)
    await page.keyboard.press(tabKey(browserName));
  await expect(pop).toHaveCount(0);
});

test('loading and failed plans prevent a premature start', async ({ page }) => {
  await openApp(page, { ...ready, plan: { delayMs: 1500 } });
  await showPane(page, 'enhance');
  await expect(page.locator('.foot-plan')).toContainText('Working out the plan');
  await expect(page.locator('.foot-plan')).toContainText('Upscale');
  await page.evaluate(() =>
    (
      window as unknown as { __fakeHost: { setPlan: (plan: { delayMs: number }) => void } }
    ).__fakeHost.setPlan({ delayMs: 1500 }),
  );
  await fix(page, 'Noise').check();
  await expect(page.locator('.foot-plan')).toHaveAttribute('aria-busy', 'true');
  await expect(page.locator('.foot-plan')).toHaveClass(/dimmed/);
  await expect(page.locator('.foot-plan')).toContainText('Noise');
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
  await expect(page.locator('.foot-plan')).toContainText('Upscale');
});

test('LocalSR accent fills Start and checked fixes', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  const start = page.locator('.status-actions button.primary.start');
  await expect(start).toHaveCSS('background-color', 'rgb(179, 69, 42)');
  await expect(start).toHaveCSS('color', 'rgb(255, 255, 255)');
  expect(await contrastOnPage(start)).toBeGreaterThanOrEqual(4.5);
  await fix(page, 'Noise').check();
  await expect(fix(page, 'Noise')).toHaveCSS('background-color', 'rgb(179, 69, 42)');
});

test('a custom checkpoint needs a file in the foot', async ({ page }) => {
  await openApp(page, {
    ...ready,
    settings: { ...ready.settings, selected_model_id: '__custom__', custom_model_path: '' },
  });
  await showPane(page, 'enhance');
  await expect(
    page.locator('.panel-foot').getByRole('button', { name: 'Choose checkpoint…' }),
  ).toBeVisible();
  await expect(page.locator('.status-actions button.primary.start')).toBeDisabled();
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
  const flash = library.getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ });
  await flash.click();
  await flash.click();
  await library.getByRole('button', { name: 'Use for this job' }).click();
  await expect(page.getByLabel('Output resolution')).toBeVisible();
  await expect(page.getByLabel('FlashVSR memory')).toBeVisible();
  await expect(page.getByRole('group', { name: 'Fix' })).toHaveCount(0);
  await expect(page.locator('#frame-rate')).toHaveCount(0);
});

test('system accent and accessible palette overrides', async ({ page }) => {
  const yellow = { light: '#ffc726', dark: '#ffc726' };
  for (const [extra, expected] of [
    [{}, 'rgb(255, 199, 38)'],
    [{ colour_blind_palette: true }, 'rgb(58, 110, 165)'],
    [{ contrast: 'high' }, 'rgb(130, 40, 20)'],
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

test('a low fix popover flips above its row inside the scroll body', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 658 });
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await fix(page, 'Noise').check();
  const trigger = value(page, 'Noise');
  await trigger.click();
  const pop = page.getByRole('group', { name: 'Noise options' });
  const popBox = (await pop.boundingBox())!;
  const triggerBox = (await trigger.boundingBox())!;
  const bodyBox = (await page.locator('.inspector-scroll').boundingBox())!;
  expect(popBox.y + popBox.height).toBeLessThanOrEqual(triggerBox.y + 1);
  expect(popBox.y).toBeGreaterThanOrEqual(bodyBox.y);
  expect(popBox.x + popBox.width).toBeLessThanOrEqual(bodyBox.x + bodyBox.width + 1);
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

const background = (page: Page) => page.getByRole('radiogroup', { name: 'Background' });

test('Backgr.: Remove fills the plan, the Output line and the cost', async ({ page }) => {
  await openApp(page, cutout);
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
  const quality = page.getByRole('group', { name: 'Quality' });
  const sizeTop = await top(size);
  const qualityTop = await top(quality);
  await background(page).getByRole('radio', { name: 'Remove' }).click();
  await expect(page.locator('.foot-plan')).toHaveText(/^Background/);
  await expect(page.locator('.foot-output-value')).toHaveText('PNG · transparent · Desktop');
  await expect(page.locator('.panel-foot')).toContainText('444 MB to download');
  expect(Math.abs((await top(size)) - sizeTop)).toBeLessThanOrEqual(0.5);
  expect(Math.abs((await top(quality)) - qualityTop)).toBeLessThanOrEqual(0.5);
});

test('Backgr.: arrow keys move between Keep and Remove, and both show a focus ring', async ({
  page,
}) => {
  await openApp(page, cutout);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const keep = background(page).getByRole('radio', { name: 'Keep' });
  const remove = background(page).getByRole('radio', { name: 'Remove' });
  await keep.focus();
  await page.keyboard.press('ArrowRight');
  await expect(remove).toBeFocused();
  await expect(remove).toHaveAttribute('aria-checked', 'true');
  const ring = (locator: Locator) =>
    locator.evaluate((el) => {
      const style = getComputedStyle(el);
      const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
      return el.matches(':focus-visible') && (outline || style.boxShadow !== 'none');
    });
  expect(await ring(remove)).toBe(true);
  await page.keyboard.press('ArrowLeft');
  await expect(keep).toBeFocused();
  await expect(keep).toHaveAttribute('aria-checked', 'true');
  expect(await ring(keep)).toBe(true);
});

test('Backgr.: nothing is cut at 1024 × 700', async ({ page }) => {
  await openApp(page, cutout);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await background(page).getByRole('radio', { name: 'Remove' }).click();
  const row = background(page).locator('xpath=ancestor::div[contains(@class, "panel-row")][1]');
  const cut = await row
    .locator('.panel-key, .panel-label, .seg-inline button')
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
  await expect(page.getByRole('radiogroup', { name: 'Content' })).toBeVisible();
  await expect(scan(page)).toHaveCount(0);
});

test('Scan: Double rate changes the head, the plan line and Frames', async ({ page }) => {
  await openApp(page, tape);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await scan(page).selectOption({ label: 'Double rate · 50 fps' });
  await expect(page.locator('.panel-head-value.field-value')).toContainText('· 50 fps');
  await expect(page.locator('.foot-plan')).toHaveText(/^Deinterlace to 50 fps/);
  await expect(
    page.locator('#frame-rate option').filter({ hasText: '2× · 100 fps' }).first(),
  ).toBeAttached();
  const body = page.locator('.inspector-scroll');
  expect(await body.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await scan(page).evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
});

const strengthGroup = (page: Page) => page.getByRole('radiogroup', { name: 'Strength' });

async function openNoise(page: Page): Promise<void> {
  await openApp(page, strength);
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
    await openApp(page, {
      ...strength,
      settings: { ...strength.settings, interface_scale: scale },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    for (const name of ['Blur', 'JPEG artifacts', 'Noise', 'Colour']) await fix(page, name).check();
    const names = ['NAFNet REDS Deblur', 'FBCNN Color', 'RealPLKSR Denoise', 'DDColor'];
    const rowNames = ['Blur', 'JPEG artifacts', 'Noise', 'Colour'];
    for (const [i, name] of rowNames.entries()) {
      // No size on the row, and no `Full`.
      await expect(value(page, name)).toHaveText(names[i]);
    }
    // Light on Noise: the name stays and the strength follows it.
    await value(page, 'Noise').click();
    await strengthGroup(page).getByRole('radio', { name: 'Light' }).click();
    await page.keyboard.press('Escape');
    await expect(value(page, 'Noise')).toHaveText('RealPLKSR Denoise · Light');
    await expect(value(page, 'Noise')).toHaveAttribute('title', 'RealPLKSR Denoise · Light');
    // Whatever shortens, the strength is whole.
    const strengthCut = await page
      .locator('.fix-value-strength')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(strengthCut).toBe(0);
    const strengthBox = (await page.locator('.fix-value-strength').boundingBox())!;
    const rowBox = (await fix(page, 'Noise').locator('../..').boundingBox())!;
    expect(strengthBox.x + strengthBox.width).toBeLessThanOrEqual(rowBox.x + rowBox.width);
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
  await expect(page.locator('.foot-plan')).toContainText('Noise (light)');
  await expect(strengthGroup(page)).toBeVisible();
  expect(await tops()).toEqual(before);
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
  const group = page.getByRole('group', { name: 'Fix' });
  const names = () => group.locator('.fix-name').allTextContents();
  const headBefore = await page.locator('.panel-head-value.field-value').textContent();
  const before = await names();
  expect(before[0]).toBe('Stabilise');
  const tops = () =>
    group
      .locator('.fix-row')
      .evaluateAll((rows) => rows.map((row) => row.getBoundingClientRect().top));
  const topsBefore = await tops();
  await fix(page, 'Stabilise').check();
  await expect(value(page, 'Stabilise')).toHaveText('Medium');
  expect(await names()).toEqual(before);
  expect(await tops()).toEqual(topsBefore);
  await expect(page.locator('.panel-head-value.field-value')).toHaveText(headBefore ?? '');
  await expect(page.locator('.foot-plan')).toHaveText(/^Stabilise/);
});

test('Stabilise: the band shows while the popover is open and goes when it closes', async ({
  page,
}) => {
  await openApp(page, shaky);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Stabilise').check();
  await expect(crop(page)).toHaveCount(0);
  await value(page, 'Stabilise').click();
  await expect(crop(page)).toHaveAttribute('data-crop', '0.05');
  await page
    .getByRole('radiogroup', { name: 'Smoothing' })
    .getByRole('radio', { name: 'Strong' })
    .click();
  await expect(crop(page)).toHaveAttribute('data-crop', '0.08');
  await page.keyboard.press('Escape');
  await expect(crop(page)).toHaveCount(0);
});

test('Dust & scratches with its model: the cost line asks for 28 MB and no row moves', async ({
  page,
}) => {
  /** The panel with the row ticked: where each Fix row and the Result block start. */
  const ticked = async (shown: Page, scenario: typeof scratched) => {
    await openApp(shown, scenario);
    await showPane(shown, 'enhance');
    await shown.getByRole('button', { name: 'Not now' }).click();
    await fix(shown, 'Dust & scratches').check();
    await expect(value(shown, 'Dust & scratches')).toHaveText('3 marks');
    const rows = await shown.locator('.fix-row').all();
    return {
      rows: await Promise.all(rows.map(async (row) => (await row.boundingBox())!.y)),
      result: (await shown.locator('section[aria-label="Result"]').boundingBox())!.y,
    };
  };
  const before = await ticked(page, scratched);
  await expect(page.locator('.panel-foot')).not.toContainText('to download');
  const other = await page.context().newPage();
  await other.setViewportSize(page.viewportSize()!);
  const after = await ticked(other, scratchedModel);
  await expect(other.locator('.foot-cost')).toContainText('28 MB to download');
  await expect(other.getByRole('button', { name: 'Download 28 MB, then upscale' })).toBeVisible();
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
  // Undo has nothing to take yet, so it is off and out of the order.
  expect(names).toEqual([
    'Paint',
    'Erase',
    'Brush size',
    'Clear',
    'About Dust & scratches',
    'Done',
  ]);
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
const HVI = 'cidnet_lowlight';
const dimInstalled = { ...dim, installed: [...(dim.installed ?? []), HVI] };

test('Low light: ticking fills the plan and the cost and moves no other row', async ({ page }) => {
  await openApp(page, dim);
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
  const result = page.locator('section[aria-label="Result"]');
  const before = { rows: await tops(), result: await top(result) };
  await expect(lowLight(page)).not.toBeChecked();
  await lowLight(page).check();
  await expect(lowLightValue(page)).toHaveText('50% · 8 MB');
  await expect(page.locator('.foot-plan')).toHaveText(/^Low light/);
  await expect(page.locator('.foot-cost')).toContainText('8 MB to download');
  await expect(page.getByRole('button', { name: 'Download 8 MB, then upscale' })).toBeVisible();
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
  await lowLightValue(page).focus();
  await page.keyboard.press('Enter');
  const slider = strengthSlider(page);
  await expect(slider).toBeFocused();
  const head = page.locator('.pop .range-head b');
  await expect(head).toHaveText('50%');
  await page.keyboard.press('ArrowRight');
  await expect(head).toHaveText('55%');
  await expect(lowLightValue(page)).toHaveText('55%');
  await expect(slider).toHaveAttribute('aria-valuetext', '55 %');
  await expect(page.locator('.foot-plan')).toContainText('Low light (55%)');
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
  await page.keyboard.press('Escape');
  await expect(page.locator('.pop')).toHaveCount(0);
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
  // Let go far outside the popover.
  await page.mouse.move(box.x + box.width * 0.8, box.y + 260);
  await page.mouse.up();
  await expect(page.locator('.pop')).toHaveCount(1);
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: { params: { lowlight_strength: number } }[] };
  };
  expect(saved.settings.step_stages[0].params.lowlight_strength).toBeGreaterThan(0.6);
  await expect(lowLightValue(page)).not.toHaveText('50%');
});

test('Low light: nothing is cut at 1024 × 700 and the popover is inside the window', async ({
  page,
}) => {
  await openApp(page, dim);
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
  await lowLightValue(page).click();
  const pop = (await page.locator('.pop').boundingBox())!;
  const view = page.viewportSize()!;
  expect(pop.x).toBeGreaterThanOrEqual(0);
  expect(pop.y).toBeGreaterThanOrEqual(0);
  expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
  expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
  const inner = await page
    .locator('.pop .range-head, .pop .fix-pop-model, .pop .fix-pop-note')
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
    'Not available on this device: Low light needs about 7.8 GB of graphics memory.',
  );
  await page.getByRole('button', { name: 'About Fix' }).hover();
  await expect(page.getByRole('tooltip')).toContainText(
    'It is not available on this device: it needs about 7.8 GB of graphics memory.',
  );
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
  await openApp(page, glass);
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
  const result = page.locator('section[aria-label="Result"]');
  const before = { rows: await tops(), result: await top(result) };
  await expect(reflections(page)).not.toBeChecked();
  await reflections(page).check();
  await expect(reflectionsValue(page)).toHaveText('WindowSeat · 10.2 GB');
  await expect(page.locator('.foot-plan')).toHaveText(/^Reflections/);
  await expect(page.locator('.foot-cost')).toContainText('10.2 GB to download');
  await expect(page.getByRole('button', { name: 'Download 10.2 GB, then upscale' })).toBeVisible();
  const after = await tops();
  expect(after).toHaveLength(before.rows.length);
  after.forEach((y, i) => expect(Math.abs(y - before.rows[i])).toBeLessThanOrEqual(0.5));
  expect(Math.abs((await top(result)) - before.result)).toBeLessThanOrEqual(0.5);
});

test('Reflections: the arrow keys choose a size and the cost follows', async ({ page }) => {
  await openApp(page, glass);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await reflections(page).check();
  await reflectionsValue(page).focus();
  await page.keyboard.press('Enter');
  await expect(size(page, 'Small')).toBeFocused();
  await page.keyboard.press('ArrowRight');
  await expect(size(page, 'Medium')).toBeChecked();
  await expect(page.locator('.foot-cost')).toContainText('10.2 GB to download');
  await page.keyboard.press('End');
  await expect(size(page, 'Large')).toBeChecked();
  await expect(page.locator('.foot-cost')).toContainText('13.5 GB to download');
  await expect(reflectionsValue(page)).toHaveText('WindowSeat · 13.5 GB');
  await page.keyboard.press('Home');
  await expect(size(page, 'Small')).toBeChecked();
  await expect(page.locator('.foot-cost')).toContainText('7.9 GB to download');
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(saved.settings.step_stages).toEqual([{ step: 'dereflect', model_id: 'windowseat_q2' }]);
  // Choosing by key starts no download.
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
  await page.keyboard.press('Escape');
  await expect(page.locator('.pop')).toHaveCount(0);
  await expect(reflectionsValue(page)).toBeFocused();
});

test('Reflections: a size that does not fit is passed over', async ({ page }) => {
  await openApp(page, glassMid);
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

test('Reflections: a popover opened near the foot of the panel scrolls until it clears the footer', async ({
  page,
}) => {
  await openApp(page, glassMid);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await reflections(page).check();
  // The download state: the footer carries the cost line, which makes it taller.
  await expect(page.locator('.foot-cost')).toContainText('10.2 GB to download');
  await reflectionsValue(page).click();
  const link = page.getByRole('button', { name: 'See it on this photo' });
  await expect(link).toBeVisible();
  await expect
    .poll(async () => {
      const foot = (await page.locator('.panel-foot').boundingBox())!;
      const box = (await link.boundingBox())!;
      return box.y + box.height <= foot.y;
    })
    .toBe(true);
  const box = (await link.boundingBox())!;
  const onTop = await page.evaluate(
    ([x, y]) => document.elementFromPoint(x, y)?.textContent?.trim(),
    [box.x + box.width / 2, box.y + box.height / 2],
  );
  expect(onTop).toBe('See it on this photo');
  // The whole popover is in the scroll area, not only its last line.
  const pop = (await page.locator('.pop').boundingBox())!;
  const scroll = (await page.locator('.inspector-scroll').boundingBox())!;
  expect(pop.y).toBeGreaterThanOrEqual(scroll.y);
  expect(pop.y + pop.height).toBeLessThanOrEqual(scroll.y + scroll.height);
});

for (const scale of [100, 125]) {
  test(`the Noise list is inside the window and its footer can be reached at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(page, {
      ...strength,
      settings: { ...strength.settings, interface_scale: scale },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await fix(page, 'Noise').check();
    await value(page, 'Noise').click();
    const pop = page.locator('.pop');
    const menu = pop.getByRole('menu', { name: 'Model for Noise' });
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('menuitemradio')).toHaveCount(3);
    const view = page.viewportSize()!;
    const box = (await pop.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(view.width);
    expect(box.y + box.height).toBeLessThanOrEqual(view.height);
    // Every name is whole, the pills wrap under a long name, nothing runs out of the popover.
    const cut = await pop
      .locator('.picker-name, .picker-sub, .picker-option')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    // SCUNet Color's subtitle fits on one line without stranding "download" at 100% scale.
    if (scale === 100) {
      const scunetSub = menu
        .getByRole('menuitemradio', { name: /^SCUNet Color/ })
        .locator('.picker-sub');
      const subLines = await scunetSub.evaluate((el) => {
        const range = document.createRange();
        range.selectNodeContents(el);
        return range.getClientRects().length;
      });
      expect(subLines).toBe(1);
    }
    for (const option of await menu.getByRole('menuitemradio').all()) {
      const inner = (await option.boundingBox())!;
      expect(inner.x).toBeGreaterThanOrEqual(box.x);
      expect(inner.x + inner.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
    }
    // The foot is reachable: the library link is inside the popover and the window.
    const foot = pop.getByRole('button', { name: 'All 3 models…' });
    await foot.scrollIntoViewIfNeeded();
    const footBox = (await foot.boundingBox())!;
    expect(footBox.y + footBox.height).toBeLessThanOrEqual(view.height);
    expect(footBox.x + footBox.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
  });
}

test('All 3 models… opens the library on Noise', async ({ page }) => {
  await openApp(page, strength);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await fix(page, 'Noise').check();
  await value(page, 'Noise').click();
  await page.locator('.pop').getByRole('button', { name: 'All 3 models…' }).click();
  const library = page.getByRole('dialog', { name: 'Model library' });
  await expect(library).toBeVisible();
  await expect(library).toContainText('Noise');
});

for (const scale of [100, 125]) {
  test(`Reflections: nothing is cut at interface_scale ${scale} and the popover is inside the window`, async ({
    page,
  }) => {
    await openApp(page, { ...glass, settings: { ...glass.settings, interface_scale: scale } });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await reflections(page).check();
    await reflectionsValue(page).click();
    await size(page, 'Large').click();
    await expect(reflectionsValue(page)).toHaveText('WindowSeat · 13.5 GB');
    await page.keyboard.press('Escape');
    const row = reflections(page).locator('../..');
    // The value may end in an ellipsis at a larger interface; its title and the cost line hold it.
    const cut = await row
      .locator(scale === 100 ? '.fix-name, .fix-tag, .fix-value-text' : '.fix-name, .fix-tag')
      .evaluateAll((els) =>
        els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.textContent),
      );
    expect(cut).toEqual([]);
    await expect(reflectionsValue(page)).toHaveAttribute('title', 'WindowSeat · Large · 13.5 GB');
    await reflectionsValue(page).click();
    const pop = (await page.locator('.pop').boundingBox())!;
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
    const inner = await page
      .locator('.pop .fix-pop-head, .pop .fix-pop-model, .pop .fix-pop-note')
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
  await page.getByRole('button', { name: 'About Fix' }).hover();
  await expect(page.getByRole('tooltip')).toContainText(
    'It is not available on this device: it needs a graphics card with 8 GB of memory.',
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

const finishGroup = (page: Page) => page.getByRole('group', { name: 'Finish' });
const finishRow = (page: Page, name: string) =>
  finishGroup(page).getByRole('checkbox', { name, exact: true }).locator('../..');

test('Finish is the last row of the Result block for a photo and a video', async ({ page }) => {
  for (const scenario of [ready, video]) {
    await openApp(page, scenario);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const result = page.getByRole('region', { name: 'Result' });
    const head = result.locator('#finish-label');
    await expect(head).toHaveText('Finish');
    await expect(result.getByRole('button', { name: 'More (2)' })).toBeVisible();
    // The head is the last thing in the block: nothing of the Result block sits below it.
    const lastPanelRow = result.locator('.panel-row').last();
    await expect(lastPanelRow.locator('#finish-label')).toHaveCount(1);
    // With nothing ticked the list is one line.
    await expect(finishGroup(page)).toHaveCount(0);
    const sizeBox = (await page.getByRole('radiogroup', { name: 'Size' }).boundingBox())!;
    expect((await head.boundingBox())!.y).toBeGreaterThan(sizeBox.y);
  }
});

test('the plan line names Natural sharpen after the upscale', async ({ page }) => {
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('button', { name: 'More (2)' }).click();
  await finishRow(page, 'Natural sharpen').getByRole('checkbox').check();
  await expect(finishRow(page, 'Natural sharpen').locator('.fix-value')).toHaveText('Medium');
  await expect(page.locator('.foot-plan')).toHaveText(/^Upscale 4× → Natural sharpen\s*$/);
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(saved.settings.step_stages).toEqual([{ step: 'sharpen', params: { strength: 0.5 } }]);
});

for (const scale of [100, 125]) {
  test(`Finish: the popover is inside the window and nothing is cut at interface_scale ${scale}`, async ({
    page,
  }) => {
    await openApp(page, { ...ready, settings: { ...ready.settings, interface_scale: scale } });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const head = page.locator('.finish-head');
    const column = (await page.locator('.inspector-scroll').boundingBox())!;
    const link = (await head.getByRole('button', { name: 'More (2)' }).boundingBox())!;
    expect(link.x + link.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
    // The head fits on one line.
    expect((await head.boundingBox())!.height).toBeLessThan(40 * (scale / 100));
    await head.getByRole('button', { name: 'More (2)' }).click();
    await finishRow(page, 'Dehalo').getByRole('checkbox').check();
    await finishRow(page, 'Dehalo').locator('.fix-value').click();
    const pop = (await page.locator('.pop').boundingBox())!;
    const view = page.viewportSize()!;
    expect(pop.x).toBeGreaterThanOrEqual(0);
    expect(pop.y).toBeGreaterThanOrEqual(0);
    expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
    expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
    const cut = await page
      .locator('.pop .seg-inline button')
      .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(cut).toBe(0);
    await page.keyboard.press('Escape');
    await expect(finishRow(page, 'Dehalo').locator('.fix-value')).toBeFocused();
  });
}

test('Film grain shows its chip in the preview on the photo', async ({ page }) => {
  await openApp(page, grainy);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('button', { name: 'More (3)' }).click();
  await finishRow(page, 'Film grain').getByRole('checkbox').check();
  await expect(finishRow(page, 'Film grain').locator('.fix-value')).toHaveText('25%');
  await expect(page.locator('.foot-plan')).toHaveText(/^Upscale 4× → Film grain\s*$/);
  // The preview lists it after the upscale; a drag shows in the row and saves nothing until release.
  await showPane(page, 'preview');
  await page.getByRole('button', { name: 'Preview on photo', exact: true }).click();
  const chips = page
    .getByRole('group', { name: 'Preview on photo' })
    .getByRole('group', { name: 'Step the preview shows' });
  await expect(chips.getByRole('button')).toHaveText(['Original', '4×', 'Film grain']);
  await showPane(page, 'enhance');
  await finishRow(page, 'Film grain').locator('.fix-value').click();
  const before = (await hostCalls(page, 'save_settings')).length;
  await page.getByRole('slider', { name: 'Amount' }).evaluate((input: HTMLInputElement) => {
    input.value = '70';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await expect(page.locator('.pop .range-head b').first()).toHaveText('70%');
  await expect(finishRow(page, 'Film grain').locator('.fix-value')).toHaveText('70%');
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
  await openApp(page, lettered);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('button', { name: 'More (3)' }).click();
  await finishRow(page, 'Natural sharpen').getByRole('checkbox').check();
  await finishRow(page, 'Text').getByRole('checkbox').check();
  await expect(finishRow(page, 'Text').locator('.fix-tag')).toHaveText('Labs');
  await expect(finishRow(page, 'Text').locator('.fix-value')).toHaveText('Check…');
  await expect(page.locator('.foot-plan')).toHaveText(/^Upscale 4× → Text → Natural sharpen\s*$/);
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
  await openApp(page, {
    ...lettered,
    features: lettered.features!.filter((feature) => feature !== 'text_detect'),
  });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('button', { name: 'More (3)' }).click();
  await finishRow(page, 'Text').getByRole('checkbox').check();
  await expect(finishRow(page, 'Text').locator('.fix-value')).toHaveCount(0);
});

test('expanding Finish scrolls all its rows into view and shows an overflow cue', async ({
  page,
}) => {
  await openApp(page, lettered);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('button', { name: /^More \(/ }).click();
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
  await page.getByRole('button', { name: 'Edit', exact: true }).click();
  const prompt = page.locator('textarea');
  await expect(prompt).toBeVisible();
  const promptSelect = await prompt.evaluate((el) => getComputedStyle(el).userSelect);
  expect(promptSelect).not.toBe('none');
});
