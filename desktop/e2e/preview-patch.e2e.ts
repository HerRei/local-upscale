import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { emit, hostCalls } from './fake-host';
import { dim, glass, kandinsky, ready, scratchedModel, video } from './fixtures';

// The preview patch (section 3 of docs/design/previews-and-recipes.md) against the fake host:
// the Preview button, the request the app sends, the bar with its chips, moving it, the states
// of the host, the Settings row, the fix popover link and the two-model comparison.

const QUICK = 'localsr_quick_x4_v1';
const NOISE = 'denoise_realplksr_1x';
const FEATURES = [...(ready.features ?? []), 'patch_preview'];
const NOISE_STAGES = [{ fix: 'noise', model_id: NOISE }];

/** One photo, Noise ticked and 4x, every model installed. */
const patchScenario = {
  ...ready,
  features: FEATURES,
  installed: [QUICK, NOISE, 'scunet_color_real_psnr'],
  settings: {
    ...ready.settings,
    output_scale: 4,
    fix_stages: NOISE_STAGES,
    fixes: ['noise'],
  },
};

const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

const previewButton = (page: Page) =>
  page.getByRole('button', { name: 'Preview on photo', exact: true });
const patchBar = (page: Page) => page.getByRole('group', { name: 'Preview on photo' });
const chips = (page: Page) => patchBar(page).getByRole('group', { name: 'Step the preview shows' });
const frame = (page: Page) => page.getByTestId('patch-frame');
const fix = (page: Page, name: string) =>
  page.getByRole('group', { name: 'Fix' }).getByRole('checkbox', { name, exact: true });

type Region = { x: number; y: number; width: number; height: number };
type Request = {
  mediaId: string;
  slot: string;
  region: Region;
  force: boolean;
  replace: { slot: string; fix: string; model_id: string } | null;
  input: {
    fix_stages: { fix: string; model_id: string }[];
    step_stages: { step: string; model_id?: string; params?: Record<string, unknown> }[];
    output_scale: number;
  };
  stageLimit?: number | null;
};

const requests = async (page: Page, slot = 'a') =>
  (await hostCalls(page, 'request_patch_preview'))
    .map((call) => call.args as Request)
    .filter((args) => args.slot === slot);

async function box(locator: Locator) {
  const rect = await locator.boundingBox();
  if (!rect) throw new Error('missing element');
  return rect;
}

async function turnOn(page: Page) {
  await showPane(page, 'preview');
  await previewButton(page).click();
  await expect(frame(page)).toBeVisible();
}

test.describe('preview patch', () => {
  test('Preview on photo opens the preview, it stays through other work, and the button closes it', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'preview');
    const button = previewButton(page);
    await expect(button).toHaveAttribute('aria-pressed', 'false');
    await expect(button).toHaveAttribute(
      'title',
      'Shows what the ticked fixes and the size do on a part of this photo (P)',
    );
    await expect(patchBar(page)).toHaveCount(0);
    await button.click();
    await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(button).toHaveAttribute('title', 'Close the preview (P or Esc)');
    await expect(patchBar(page)).toBeVisible();
    await expect(frame(page)).toBeVisible();
    expect(await hostCalls(page, 'set_preference')).toContainEqual(
      expect.objectContaining({ args: { name: 'preview_patch_shown', value: true } }),
    );
    // The comparison view became Original.
    await expect(
      page.getByRole('radiogroup', { name: 'Comparison view' }).getByRole('radio'),
    ).toHaveCount(0);
    // Other work in the app does not turn it off.
    await showPane(page, 'enhance');
    await fix(page, 'Blur').check();
    await fix(page, 'Blur').uncheck();
    await showPane(page, 'preview');
    await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(patchBar(page)).toBeVisible();
    await button.click();
    await expect(button).toHaveAttribute('aria-pressed', 'false');
    await expect(patchBar(page)).toHaveCount(0);
  });

  test('the frame lies over the photo at the region and the bar stays on the canvas', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    const [first] = await requests(page);
    expect(first.region.width).toBe(384);
    expect(first.region.height).toBe(384);
    expect(first.region.x % 16).toBe(0);
    expect(first.region.y % 16).toBe(0);

    const photo = await box(page.locator('.image-stage .source-image').first());
    const square = await box(frame(page));
    const scale = photo.width / 1600;
    expect(Math.abs(square.x - (photo.x + first.region.x * scale))).toBeLessThanOrEqual(1);
    expect(Math.abs(square.y - (photo.y + first.region.y * scale))).toBeLessThanOrEqual(1);
    expect(Math.abs(square.width - 384 * scale)).toBeLessThanOrEqual(1);

    const well = await box(page.locator('.canvas-well'));
    const docked = await box(patchBar(page));
    expect(docked.x).toBeGreaterThanOrEqual(well.x - 1);
    expect(docked.y).toBeGreaterThanOrEqual(well.y - 1);
    expect(docked.x + docked.width).toBeLessThanOrEqual(well.x + well.width + 1);
    expect(docked.y + docked.height).toBeLessThanOrEqual(well.y + well.height + 1);
    // Docked at the top of the viewer, above the photo's frame.
    expect(docked.y + docked.height).toBeLessThanOrEqual(square.y);
  });

  test('one request goes out 400 ms after the last settings change', async ({ page }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    await showPane(page, 'enhance');
    await fix(page, 'Blur').check();
    await fix(page, 'JPEG artifacts').check();
    // Nothing yet: the changes are collected.
    expect(await requests(page)).toHaveLength(1);
    await expect.poll(async () => (await requests(page)).length).toBe(2);
    await page.waitForTimeout(700);
    expect(await requests(page)).toHaveLength(2);
    const last = (await requests(page)).at(-1)!;
    expect(last.input.fix_stages.map((stage) => stage.fix).sort()).toEqual([
      'blur',
      'jpeg',
      'noise',
    ]);
    expect(last.force).toBe(false);
  });

  test('chips are Original and the steps, and the newest finished step shows', async ({ page }) => {
    await openApp(page, { ...patchScenario, patch: { delayMs: 250 } });
    await turnOn(page);
    const row = chips(page).getByRole('button');
    await expect(row).toHaveText(['Original', 'Noise', '4×']);
    // Running: the state text names the step with whole seconds.
    await expect(patchBar(page).getByRole('status')).toHaveText(/^\s*Noise · \d+ s$/);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(patchBar(page).getByRole('status')).toHaveText('');
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(chips(page).getByRole('button', { name: 'Noise' })).toHaveAttribute(
      'title',
      /^After Noise · /,
    );
    const upscaled = await frame(page).locator('img').getAttribute('src');
    // A chip the user presses stays.
    await chips(page).getByRole('button', { name: 'Noise' }).click();
    await expect(chips(page).getByRole('button', { name: 'Noise' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page).locator('img')).not.toHaveAttribute('src', upscaled!);
    await chips(page).getByRole('button', { name: 'Original' }).click();
    await expect(frame(page).locator('img')).toHaveCount(0);
  });

  test('a removed background is a struck-through chip and the other steps still show', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      features: [...FEATURES, 'image_background_removal', 'stage_params_and_masks'],
      settings: {
        ...patchScenario.settings,
        step_stages: [{ step: 'remove_background', model_id: 'birefnet_general' }],
      },
      installed: [...patchScenario.installed, 'birefnet_general'],
    });
    await turnOn(page);
    const row = chips(page).getByRole('button');
    await expect(row).toHaveText(['Original', 'Background', 'Noise', '4×']);
    const cutout = chips(page).getByRole('button', { name: 'Background' });
    await expect(cutout).toBeDisabled();
    await expect(cutout).toHaveAttribute(
      'title',
      'This step changes transparency, which the preview patch cannot show.',
    );
    await expect(cutout).toHaveCSS('text-decoration-line', 'line-through');
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('Dust & scratches without its model is a download chip and the other steps still show', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      photos: 2,
      features: [...FEATURES, ...scratchedModel.features!],
      marks: scratchedModel.marks,
      settings: { ...patchScenario.settings, step_stages: [{ step: 'repair' }] },
      patch: { missing: 0 },
    });
    await turnOn(page);
    const row = chips(page).getByRole('button');
    await expect(row).toHaveText(['Original', /^↓\s*Dust & scratches$/, 'Noise', '4×']);
    await expect(chips(page).getByRole('button', { name: /Dust & scratches/ })).toHaveAttribute(
      'title',
      'MI-GAN is not downloaded.',
    );
    // The host stops at the missing step; the ones after it are named and wait.
    await expect(chips(page).getByRole('button', { name: 'Noise' })).toBeVisible();
    await expect(chips(page).getByRole('button', { name: '4×' })).toBeVisible();
    const sent = (await requests(page)).at(-1)!;
    expect((sent.input as unknown as { step_stages: { step: string }[] }).step_stages).toEqual([
      { step: 'repair' },
    ]);
  });

  test('arrow keys on Show square move the square by 32 and with Shift by 128', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    const square = patchBar(page).getByRole('button', { name: 'Show square' });
    await square.focus();
    const start = (await requests(page))[0].region;
    await page.keyboard.press('ArrowRight');
    await expect.poll(async () => (await requests(page)).length).toBe(2);
    const right = (await requests(page))[1].region;
    expect(right.x - start.x).toBe(32);
    expect(right.y).toBe(start.y);
    await page.keyboard.press('Shift+ArrowDown');
    await expect.poll(async () => (await requests(page)).length).toBe(3);
    const down = (await requests(page))[2].region;
    expect(down.y - right.y).toBe(128);
    expect(down.x).toBe(right.x);
    await expect(square).toBeFocused();
    // The arrow keys belong to Show square: on a chip they do nothing.
    await chips(page).getByRole('button', { name: 'Noise' }).focus();
    await page.keyboard.press('ArrowRight');
    await page.waitForTimeout(500);
    expect(await requests(page)).toHaveLength(3);
  });

  test('the close control is at the right end of the first row, and closes the preview', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    const close = patchBar(page).getByRole('button', { name: 'Close preview' });
    await expect(close).toHaveAttribute('title', 'Close (Esc)');
    const where = await box(close);
    const well = await box(page.locator('.canvas-well'));
    expect(well.x + well.width - (where.x + where.width)).toBeLessThanOrEqual(16);
    await close.click();
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect(patchBar(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    expect(await hostCalls(page, 'set_preference')).toContainEqual(
      expect.objectContaining({ args: { name: 'preview_patch_shown', value: false } }),
    );
  });

  test('the host waits: Update preview asks again and forces the run', async ({ page }) => {
    await openApp(page, {
      ...patchScenario,
      settings: { ...patchScenario.settings, preview_patch: 'manual' },
    });
    await turnOn(page);
    const update = patchBar(page).getByRole('button', { name: /^Update preview/ });
    await expect(update).toHaveText('Update preview · about 10 s');
    // The frame is dashed while its picture is older than the settings.
    await expect(frame(page)).toHaveClass(/dashed/);
    expect((await requests(page)).at(-1)!.force).toBe(false);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(update).toHaveCount(0);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page)).not.toHaveClass(/dashed/);
  });

  test('a missing model shows Download and preview', async ({ page }) => {
    await openApp(page, {
      ...patchScenario,
      installed: [QUICK],
      patch: { missing: 0 },
    });
    await turnOn(page);
    const noise = chips(page).getByRole('button', { name: 'Noise' });
    await expect(noise).toHaveAttribute('title', 'RealPLKSR Denoise is not downloaded.');
    const download = patchBar(page).getByRole('button', { name: /^Download .* and preview$/ });
    await expect(download).toBeVisible();
    await download.click();
    await expect
      .poll(async () => (await hostCalls(page, 'download_model')).map((call) => call.args))
      .toEqual([expect.objectContaining({ modelId: NOISE })]);
  });

  test('a failed preview says so and Try again asks once more', async ({ page }) => {
    await openApp(page, { ...patchScenario, patch: { fail: 'Out of memory' } });
    await turnOn(page);
    const state = patchBar(page).getByRole('status');
    await expect(state).toContainText('Preview failed.');
    await expect(state.getByText('Preview failed.')).toHaveAttribute('title', 'Out of memory');
    const before = (await requests(page)).length;
    await state.getByRole('button', { name: 'Try again' }).click();
    await expect.poll(async () => (await requests(page)).length).toBeGreaterThan(before);
  });

  test('the Settings row writes its value and the preview stays available', async ({ page }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await emit(page, 'native-menu-action', 'app.settings');
    const dialog = page.getByRole('dialog', { name: 'Settings' });
    await expect(dialog).toBeVisible();
    const row = dialog.getByLabel('Preview on photo');
    await expect(row).toHaveValue('auto');
    await expect(row.locator('option')).toHaveText(['Automatic', 'When I click']);
    await row.selectOption('manual');
    expect(await hostCalls(page, 'set_preference')).toContainEqual(
      expect.objectContaining({ args: { name: 'preview_patch', value: 'manual' } }),
    );
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
  });

  test('See it on this photo from a fix popover turns the patch on at that fix', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const trigger = fix(page, 'Noise').locator('../..').locator('.fix-value');
    await trigger.click();
    const pop = page.getByRole('group', { name: 'Noise options' });
    await pop.getByRole('button', { name: 'See it on this photo' }).click();
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    await expect(patchBar(page)).toBeVisible();
    await expect(chips(page).getByRole('button', { name: 'Noise' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect.poll(async () => (await requests(page)).length).toBe(1);
  });

  test('the Model row hints at trying other models and opens the library', async ({ page }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    const hint = page.locator('.try-others');
    await expect(hint).toHaveText(/Every photo is different\.\s*Try others on this one/);
    await hint.getByRole('button', { name: 'Try others on this one' }).click();
    await expect(page.getByRole('dialog', { name: 'Model library' })).toBeVisible();
  });

  test('Try on this photo shows A and B; X flips; Use B applies it; Keep A drops B', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const openLibrary = async () => {
      await showPane(page, 'enhance');
      await fix(page, 'Noise').locator('../..').locator('.fix-value').click();
      await page
        .getByRole('group', { name: 'Noise options' })
        .getByRole('button', { name: /^(All \d+ models|Open in the library)…$/ })
        .click();
      return page.getByRole('dialog', { name: 'Model library' });
    };
    const tryB = async () => {
      const library = await openLibrary();
      await library.getByRole('button', { name: /^SCUNet Color/ }).click();
      await library.getByRole('button', { name: 'Try on this photo' }).click();
      await expect(library).toHaveCount(0);
    };
    await tryB();
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    const compare = patchBar(page).getByRole('group', { name: 'Compare models' });
    await expect(compare).toHaveAttribute('title', 'Press X to flip');
    const sides = compare.getByRole('button');
    await expect(sides).toHaveCount(2);
    await expect(sides.nth(0)).toHaveText(/^A\s*RealPLKSR Denoise/);
    await expect(sides.nth(1)).toHaveText(/^B\s*SCUNet Color/);
    await expect(sides.nth(1)).toHaveAttribute('aria-pressed', 'true');
    await expect
      .poll(async () => (await requests(page, 'b')).at(-1)?.replace)
      .toEqual({ slot: 'b', fix: 'noise', model_id: 'scunet_color_real_psnr' });
    expect(await requests(page, 'a')).not.toHaveLength(0);
    await expect(chips(page).getByRole('button', { name: 'Noise' })).toHaveAttribute(
      'title',
      /^After Noise · /,
    );
    await chips(page).getByRole('button', { name: 'Noise' }).click();
    await expect(chips(page).getByRole('button', { name: 'Noise' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page).locator('img')).toHaveCount(1);

    await page.keyboard.press('x');
    await expect(sides.nth(0)).toHaveAttribute('aria-pressed', 'true');
    await page.keyboard.press('x');
    await expect(sides.nth(1)).toHaveAttribute('aria-pressed', 'true');
    await sides.nth(0).click();
    await expect(sides.nth(0)).toHaveAttribute('aria-pressed', 'true');

    // Keep A drops the second row and keeps the preview.
    await patchBar(page).getByRole('button', { name: 'Keep A' }).click();
    await expect(compare).toHaveCount(0);
    await expect(patchBar(page)).toBeVisible();

    // Use B makes B the job's model for that fix.
    await tryB();
    await showPane(page, 'preview');
    await expect(compare).toBeVisible();
    await patchBar(page).getByRole('button', { name: 'Use B' }).click();
    await expect(compare).toHaveCount(0);
    await expect
      .poll(async () => {
        const saved = (await hostCalls(page, 'save_settings')).at(-1)?.args as
          { settings?: { fix_stages?: { fix: string; model_id: string }[] } } | undefined;
        return saved?.settings?.fix_stages;
      })
      .toEqual([{ fix: 'noise', model_id: 'scunet_color_real_psnr' }]);
  });
});

test.describe('preview patch, lifecycle', () => {
  const setPreferences = async (page: Page) =>
    (await hostCalls(page, 'set_preference')).map(
      (call) => call.args as { name: string; value: unknown },
    );

  test('a saved "shown" is written back to false at start and no preview opens', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      settings: { ...patchScenario.settings, preview_patch_shown: true },
    });
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect
      .poll(async () => await setPreferences(page))
      .toContainEqual({ name: 'preview_patch_shown', value: false });
    await page.waitForTimeout(700);
    await expect(patchBar(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    expect(await requests(page)).toHaveLength(0);
  });

  test('an answer that arrives after closing shows nothing', async ({ page }) => {
    await openApp(page, { ...patchScenario, patch: { delayMs: 500 } });
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    await previewButton(page).click();
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect
      .poll(async () => (await hostCalls(page, 'cancel_patch_preview')).map((call) => call.args))
      .toContainEqual({ slot: 'a' });
    // Longer than both steps take: nothing comes back onto the photo.
    await page.waitForTimeout(1500);
    await expect(frame(page)).toHaveCount(0);
    await expect(patchBar(page)).toHaveCount(0);
    expect(await requests(page)).toHaveLength(1);
    await expect
      .poll(async () => (await setPreferences(page)).at(-1))
      .toEqual({
        name: 'preview_patch_shown',
        value: false,
      });
  });

  test('a second photo has no square and no request', async ({ page }) => {
    await openApp(page, { ...patchScenario, photos: 2, patch: { delayMs: 500 } });
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    expect((await requests(page))[0].mediaId).toBe('photo-1');
    await showPane(page, 'media');
    await page.getByRole('button', { name: /^Alpine lake 2\.jpg/ }).click();
    await showPane(page, 'preview');
    // Another file ends the preview: no bar, no square, not pressed, and nothing is asked for.
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect(patchBar(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    await page.waitForTimeout(1200);
    expect(await requests(page)).toHaveLength(1);
    expect(await hostCalls(page, 'cancel_patch_preview')).not.toHaveLength(0);
    // The button opens it on the second photo, with a square of its own.
    await previewButton(page).click();
    await expect(frame(page)).toBeVisible();
    await expect.poll(async () => (await requests(page)).at(-1)?.mediaId).toBe('photo-2');
  });

  /** The frame is inside the canvas, below the bar, and the canvas is not scrolled away. */
  async function expectWholeFrameInView(page: Page) {
    const well = await box(page.locator('.canvas-well'));
    const square = await box(frame(page));
    const docked = await box(patchBar(page));
    expect(square.x).toBeGreaterThanOrEqual(well.x - 1);
    expect(square.y).toBeGreaterThanOrEqual(docked.y + docked.height - 1);
    expect(square.x + square.width).toBeLessThanOrEqual(well.x + well.width + 1);
    expect(square.y + square.height).toBeLessThanOrEqual(well.y + well.height + 1);
  }

  for (const [name, photoSize, viewport] of [
    ['1600 px photo', undefined, undefined],
    ['24 MP photo', { width: 6000, height: 4000 }, undefined],
    ['24 MP photo in a short window', { width: 6000, height: 4000 }, { width: 1024, height: 560 }],
  ] as const)
    test(`the whole frame is inside the canvas after opening: ${name}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await openApp(page, { ...patchScenario, photoSize });
      await turnOn(page);
      await expectWholeFrameInView(page);
      // One source pixel per screen pixel, or less when the canvas is short.
      const square = await box(frame(page));
      expect(square.width).toBeLessThanOrEqual(384 + 1);
      expect(square.width).toBeGreaterThan(200);
      // Show square gets it back after the photo was moved.
      await page.locator('.canvas-well').hover();
      await page.mouse.wheel(0, 300);
      await patchBar(page).getByRole('button', { name: 'Show square' }).click();
      await expectWholeFrameInView(page);
    });

  test('closing puts the view back', async ({ page }) => {
    await openApp(page, { ...patchScenario, photoSize: { width: 6000, height: 4000 } });
    await showPane(page, 'preview');
    const hud = page.getByRole('group', { name: 'Preview zoom' });
    const zoomText = () => hud.locator('span').textContent();
    await page.locator('.canvas-well').hover();
    expect(await zoomText()).toBe('100%');
    const fitted = await box(page.locator('.image-stage .source-image').first());
    await previewButton(page).click();
    await expect(frame(page)).toBeVisible();
    // Opened at 1:1: far above Fit.
    await expect.poll(async () => parseInt((await zoomText()) ?? '0')).toBeGreaterThan(500);
    await patchBar(page).getByRole('button', { name: 'Close preview' }).click();
    await expect(patchBar(page)).toHaveCount(0);
    await page.locator('.canvas-well').hover();
    await expect.poll(zoomText).toBe('100%');
    const back = await box(page.locator('.image-stage .source-image').first());
    expect(Math.abs(back.x - fitted.x)).toBeLessThan(1.5);
    expect(Math.abs(back.width - fitted.width)).toBeLessThan(1.5);
    // Focus is back on the head button, which opened it.
    await expect(previewButton(page)).toBeFocused();
    // A close by a job or another file puts nothing back.
    await previewButton(page).click();
    await expect(frame(page)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(patchBar(page)).toHaveCount(0);
    await expect.poll(zoomText).toBe('100%');
  });

  /** A point on the photo, clear of the bar at the top and the zoom bar at the bottom. */
  async function pointOnPhoto(page: Page, fractionX: number, fractionY: number) {
    const well = await box(page.locator('.canvas-well'));
    return { x: well.x + well.width * fractionX, y: well.y + well.height * fractionY };
  }

  /** The square the app should ask for when a click lands at `at`, from the photo's own box. */
  async function squareFor(page: Page, at: { x: number; y: number }) {
    const photo = await box(page.locator('.image-stage .source-image').first());
    const sx = ((at.x - photo.x) / photo.width) * 1600;
    const sy = ((at.y - photo.y) / photo.height) * 1067;
    const snap = (value: number, extent: number) =>
      Math.max(
        0,
        Math.min(Math.round((value - 192) / 16) * 16, Math.floor((extent - 384) / 16) * 16),
      );
    return { x: snap(sx, 1600), y: snap(sy, 1067) };
  }

  test('a click on the photo sends one request for the place of the click', async ({ page }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    await expect(patchBar(page)).toBeVisible();
    await expect(page.locator('.canvas-well')).toHaveAttribute(
      'title',
      'Click to move the preview here',
    );
    await expect(page.locator('.canvas-well')).toHaveCSS('cursor', 'crosshair');
    for (const [fx, fy] of [
      [0.3, 0.55],
      [0.7, 0.45],
    ]) {
      const before = (await requests(page)).length;
      const at = await pointOnPhoto(page, fx, fy);
      const want = await squareFor(page, at);
      await page.mouse.click(at.x, at.y);
      // The frame moved at once and shows the original until the answer.
      await expect(frame(page).locator('img')).toHaveCount(0);
      await expect.poll(async () => (await requests(page)).length).toBe(before + 1);
      await page.waitForTimeout(600);
      expect(await requests(page)).toHaveLength(before + 1);
      const got = (await requests(page)).at(-1)!.region;
      expect(Math.abs(got.x - want.x)).toBeLessThanOrEqual(16);
      expect(Math.abs(got.y - want.y)).toBeLessThanOrEqual(16);
      expect(got.x % 16).toBe(0);
      expect(got.y % 16).toBe(0);
      // The square sits where the click was.
      const square = await box(frame(page));
      expect(Math.abs(square.x + square.width / 2 - at.x)).toBeLessThanOrEqual(20);
      expect(Math.abs(square.y + square.height / 2 - at.y)).toBeLessThanOrEqual(20);
    }
    // A click inside the square moves it too.
    const inside = await box(frame(page));
    const before = (await requests(page)).length;
    await page.mouse.click(inside.x + inside.width * 0.25, inside.y + inside.height * 0.25);
    await expect.poll(async () => (await requests(page)).length).toBe(before + 1);
  });

  test('a drag sends none', async ({ page }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    const photo = page.locator('.image-stage .source-image').first();
    const start = await box(photo);
    const from = await pointOnPhoto(page, 0.5, 0.55);
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    await page.mouse.move(from.x - 60, from.y - 30, { steps: 5 });
    await page.mouse.up();
    // The photo moved under the pointer; the square rode along with it, and nothing was asked.
    const moved = await box(photo);
    // (The view stops at the photo's edge, so it may move less than the pointer did.)
    expect(Math.hypot(moved.x - start.x, moved.y - start.y)).toBeGreaterThan(20);
    expect(moved.x).toBeLessThanOrEqual(start.x + 1);
    expect(moved.y).toBeLessThanOrEqual(start.y + 1);
    await page.waitForTimeout(700);
    expect(await requests(page)).toHaveLength(1);
    // The picture of the square is still there.
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('a changed plan keeps the last picture, dashed, until the new one lands', async ({
    page,
  }) => {
    await openApp(page, { ...patchScenario, patch: { delayMs: 600 } });
    await turnOn(page);
    // The first run ends: the 4× picture is of the current settings, solid.
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(patchBar(page).getByRole('status')).toHaveText('');
    const first = await frame(page).locator('img').getAttribute('src');
    // 2× instead of 4×: the plan changes behind the square.
    await showPane(page, 'enhance');
    await page.getByRole('radio', { name: '2×', exact: true }).click();
    await showPane(page, 'preview');
    // While the new run works, the 4× picture of the earlier settings stays, dashed, and says so.
    await expect(frame(page)).toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).toHaveAttribute('src', first!);
    await expect(patchBar(page).getByRole('status')).toContainText('Out of date');
    // The new picture replaces it and the line turns solid.
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).not.toHaveAttribute('src', first!);
    await expect(patchBar(page).getByRole('status')).toHaveText('');
  });

  test('a changed setting dashes the picture and says Out of date at once, before the new run', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await showPane(page, 'enhance');
    await page.getByRole('radio', { name: '2×', exact: true }).click();
    await showPane(page, 'preview');
    // The request waits 400 ms for more changes; the picture is of the old size from now on.
    await expect(frame(page)).toHaveClass(/dashed/, { timeout: 250 });
    await expect(patchBar(page).getByRole('status')).toContainText('Out of date', {
      timeout: 250,
    });
    // The new picture lands and the square is solid again.
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(patchBar(page).getByRole('status')).toHaveText('');
  });

  test('the help text of the bar is as wide as a paragraph needs and stays inside the canvas', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await patchBar(page).getByRole('button', { name: 'About Preview on photo' }).hover();
    const tip = patchBar(page).getByRole('tooltip');
    await expect(tip).toBeVisible();
    const text = await box(tip);
    const canvas = await box(page.getByRole('application', { name: 'Media comparison canvas' }));
    expect(text.width).toBeGreaterThan(220);
    expect(text.x).toBeGreaterThanOrEqual(canvas.x);
    expect(text.x + text.width).toBeLessThanOrEqual(canvas.x + canvas.width);
    expect(text.y + text.height).toBeLessThanOrEqual(canvas.y + canvas.height);
  });

  /** The widest run of the frame's colour that a horizontal line across its left edge shows. */
  async function lineWidth(page: Page): Promise<number> {
    const square = await box(frame(page));
    const accent = await frame(page).evaluate(
      (element) => getComputedStyle(element, '::after').borderTopColor,
    );
    const shot = (await page.screenshot()).toString('base64');
    return await page.evaluate(
      async ({ shot, accent, left, top, height }) => {
        const [r, g, b] = (accent.match(/[\d.]+/g) ?? []).map(Number);
        const image = await createImageBitmap(
          await (await fetch(`data:image/png;base64,${shot}`)).blob(),
        );
        const canvas = new OffscreenCanvas(image.width, image.height);
        const context = canvas.getContext('2d')!;
        context.drawImage(image, 0, 0);
        let widest = 0;
        // Rows in the middle half of the left edge: a dashed line has gaps, a row may miss it.
        for (let y = Math.round(top + height * 0.25); y < top + height * 0.75; y += 1) {
          const row = context.getImageData(Math.round(left) - 8, y, 16, 1).data;
          let run = 0;
          let best = 0;
          for (let x = 0; x < 16; x += 1) {
            const near =
              Math.abs(row[4 * x] - r) +
                Math.abs(row[4 * x + 1] - g) +
                Math.abs(row[4 * x + 2] - b) <
              90;
            run = near ? run + 1 : 0;
            best = Math.max(best, run);
          }
          widest = Math.max(widest, best);
        }
        return widest;
      },
      { shot, accent, left: square.x, top: square.y, height: square.height },
    );
  }

  for (const [name, settings] of [
    ['solid', {}],
    ['dashed', { preview_patch: 'manual' }],
  ] as const)
    test(`the frame line is 1 px at the 24 MP opening zoom: ${name}`, async ({ page }) => {
      await openApp(page, {
        ...patchScenario,
        photoSize: { width: 6000, height: 4000 },
        settings: { ...patchScenario.settings, ...settings },
      });
      await turnOn(page);
      await expect(frame(page)).toBeVisible();
      if (name === 'dashed') await expect(frame(page)).toHaveClass(/dashed/);
      const hud = page.getByRole('group', { name: 'Preview zoom' });
      await page.locator('.canvas-well').hover();
      await expect
        .poll(async () => parseInt((await hud.locator('span').textContent()) ?? '0'))
        .toBeGreaterThan(500);
      await page.mouse.move(0, 0);
      const width = await lineWidth(page);
      expect(width).toBeGreaterThanOrEqual(1);
      expect(width).toBeLessThanOrEqual(3);
    });

  test('Back to Noise returns to the Enhance page with focus on the Noise row', async ({
    page,
  }) => {
    test.skip(!test.info().project.name.endsWith('-1024'), 'one page at a time below 1280 px');
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await fix(page, 'Noise').locator('../..').locator('.fix-value').click();
    await page
      .getByRole('group', { name: 'Noise options' })
      .getByRole('button', { name: 'See it on this photo' })
      .click();
    await expect(patchBar(page)).toBeVisible();
    const back = patchBar(page).getByRole('button', { name: 'Back to Noise' });
    await expect(back).toBeVisible();
    await back.click();
    await expect(fix(page, 'Noise')).toBeVisible();
    await expect(fix(page, 'Noise').locator('../..').locator('.fix-value')).toBeFocused();
    // The preview is still on when the viewer comes back.
    await showPane(page, 'preview');
    await expect(patchBar(page)).toBeVisible();
    // Opened with the button, it has no row to go back to.
    await previewButton(page).click();
    await previewButton(page).click();
    await expect(patchBar(page)).toBeVisible();
    await expect(patchBar(page).getByRole('button', { name: /^Back to/ })).toHaveCount(0);
  });

  test('the bar names the file a model needs, and leads to the panel when it is a page of its own', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      installed: [QUICK],
      needsFile: [NOISE],
      patch: { missing: 0 },
    });
    await turnOn(page);
    await expect(patchBar(page).getByRole('status')).toContainText('Noise needs your file');
    await expect(patchBar(page).getByRole('button', { name: /^Download/ })).toHaveCount(0);
    const open = patchBar(page).getByRole('button', { name: 'Open Enhance' });
    if (test.info().project.name.endsWith('-1024')) {
      await open.click();
      await expect(fix(page, 'Noise')).toBeVisible();
    } else {
      await expect(open).toHaveCount(0);
    }
  });

  test('Zoom to the result keeps the bar and the close control in place', async ({ page }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page).locator('img')).toHaveCount(1);
    const hud = page.getByRole('group', { name: 'Preview zoom' });
    const zoomText = () => hud.locator('span').textContent();
    await page.locator('.canvas-well').hover();
    const before = parseInt((await zoomText()) ?? '0');
    const close = patchBar(page).getByRole('button', { name: 'Close preview' });
    const closeBefore = await box(close);
    const barBefore = await box(patchBar(page));
    // Not inside the square at the opening zoom, and the button names where it goes.
    await expect(patchBar(page).getByText('Inside the square')).toHaveCount(0);
    const zoom = patchBar(page).getByRole('button', { name: /^Zoom to \d+%$/ });
    await expect(zoom).toBeVisible();
    const target = parseInt(((await zoom.textContent()) ?? '').replace(/\D/g, ''));
    expect(target).toBeGreaterThan(before);
    await zoom.click();
    await page.locator('.canvas-well').hover();
    await expect.poll(async () => parseInt((await zoomText()) ?? '0')).toBe(target);
    // The view lies inside the square, the button is gone, and the bar did not move.
    await expect(patchBar(page).getByText('Inside the square')).toBeVisible();
    await expect(zoom).toHaveCount(0);
    expect(await box(close)).toEqual(closeBefore);
    const barAfter = await box(patchBar(page));
    expect(barAfter.x).toBe(barBefore.x);
    expect(barAfter.y).toBe(barBefore.y);
    // Pressing the 1× chip has no result zoom to offer.
    await chips(page).getByRole('button', { name: 'Noise' }).click();
    await expect(patchBar(page).getByRole('button', { name: /^Zoom to/ })).toHaveCount(0);
    // Show square comes back out of the picture.
    await patchBar(page).getByRole('button', { name: 'Show square' }).click();
    await expect(patchBar(page).getByText('Inside the square')).toHaveCount(0);
  });

  test('P opens and closes the preview, and Esc closes it', async ({ page }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'preview');
    await page.locator('.canvas-well').hover();
    await page.keyboard.press('p');
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    await expect(frame(page)).toBeVisible();
    await page.keyboard.press('p');
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect(patchBar(page)).toHaveCount(0);
    await page.keyboard.press('p');
    await expect(patchBar(page)).toBeVisible();
    // The tip of the bar takes the first Esc.
    await patchBar(page).getByRole('button', { name: 'About Preview on photo' }).focus();
    await expect(page.getByRole('tooltip')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('tooltip')).toBeHidden();
    await expect(patchBar(page)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(patchBar(page)).toHaveCount(0);
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    // One request for each time it was opened, none for the time it was closed.
    await page.waitForTimeout(700);
    expect(await requests(page)).toHaveLength(2);
  });

  test('a job closes the preview and no request follows job_completed', async ({ page }) => {
    await openApp(page, { ...patchScenario, startRuns: true });
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    await showPane(page, 'enhance');
    await page.locator('.status-actions button.primary.start').click();
    await showPane(page, 'preview');
    await expect(patchBar(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    await expect(previewButton(page)).toBeDisabled();
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect(previewButton(page)).toHaveAttribute('title', 'Available when the job finishes.');
    expect(await setPreferences(page)).toContainEqual({
      name: 'preview_patch_shown',
      value: false,
    });
    await emit(page, 'worker-message', {
      type: 'job_completed',
      data: { job_id: 'job-photo-1', output_path: '/fixture/results/job-photo-1.png' },
    });
    await expect(previewButton(page)).toBeEnabled();
    // It does not come back by itself: not pressed, no tab, no frame, and no new request.
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await page.waitForTimeout(900);
    await expect(patchBar(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    expect(await requests(page)).toHaveLength(1);
  });

  test('after a job with a result one click opens the preview', async ({ page }) => {
    const job = 'job-photo-1';
    const steps = [
      { kind: 'restore', fix: 'jpeg', model_id: 'fbcnn_color' },
      { kind: 'restore', fix: 'colour', model_id: 'ddcolor_modelscope' },
      { kind: 'restore', fix: 'noise', model_id: 'scunet_color_real_gan' },
      { kind: 'upscale', fix: '', model_id: 'span_photo_x4' },
    ] as const;
    await openApp(page, {
      ...ready,
      photos: 1,
      running: true,
      pairs: true,
      features: [...FEATURES, 'stage_results'],
      settings: {
        ...ready.settings,
        output_scale: 4,
        fix_stages: steps
          .filter((step) => step.fix)
          .map((step) => ({ fix: step.fix, model_id: step.model_id })),
      },
      jobSteps: steps.map((step, index) => ({
        ...step,
        state: index === 0 ? ('running' as const) : ('waiting' as const),
      })),
    });
    await showPane(page, 'preview');
    for (const [index, step] of steps.entries()) {
      const data = { job_id: job, stage_index: index, stage_count: steps.length };
      await emit(page, 'worker-message', {
        type: 'stage_started',
        data: { ...data, step: step.kind, fix: step.fix },
      });
      await emit(page, 'worker-message', {
        type: 'stage_result',
        data: {
          ...data,
          step: step.kind,
          fix: step.fix,
          skipped: false,
          note: '',
          image_path: `/fixture/steps/${job}/${index}.png`,
        },
      });
      await emit(page, 'worker-message', { type: 'stage_completed', data });
    }
    await emit(page, 'worker-message', {
      type: 'job_completed',
      data: { job_id: job, output_path: `/fixture/results/${job}.png` },
    });
    // The result opens in Split with its steps and its view switch; nothing asks for a preview.
    const stepChips = page.getByRole('group', { name: 'Result after each step' });
    const views = page.getByRole('radiogroup', { name: 'Comparison view' });
    await expect(stepChips).toBeVisible();
    await expect(views.getByRole('radio', { name: 'Split' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    await expect(previewButton(page)).toBeEnabled();
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await page.waitForTimeout(500);
    expect(await requests(page)).toHaveLength(0);

    // One click: the square, on the Original, and the head keeps the file and the button only.
    await previewButton(page).click();
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    await expect(patchBar(page)).toBeVisible();
    await expect(frame(page)).toBeVisible();
    await expect(stepChips).toHaveCount(0);
    await expect(views).toHaveCount(0);
    await expect(page.getByRole('slider', { name: 'Before and after comparison' })).toHaveCount(0);
    await expect.poll(async () => (await requests(page)).length).toBe(1);

    // Esc: gone, with the result's own controls back.
    await page.locator('.canvas-well').hover();
    await page.keyboard.press('Escape');
    await expect(patchBar(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect(stepChips).toBeVisible();
    await expect(views).toBeVisible();
  });

  test('a request the host refuses shows as failed and Try again asks once more', async ({
    page,
  }) => {
    await openApp(page, { ...patchScenario, patch: { reject: 'That file has moved.' } });
    await turnOn(page);
    const state = patchBar(page).getByRole('status');
    await expect(state).toContainText('Preview failed.');
    await expect(state.getByText('Preview failed.')).toHaveAttribute(
      'title',
      /That file has moved\./,
    );
    await expect(chips(page).getByRole('button')).toHaveText(['Original']);
    const before = (await hostCalls(page, 'request_patch_preview')).length;
    await state.getByRole('button', { name: 'Try again' }).click();
    await expect
      .poll(async () => (await hostCalls(page, 'request_patch_preview')).length)
      .toBeGreaterThan(before);
  });

  test('a video has no Preview button and asks for nothing, with a working player', async ({
    page,
  }) => {
    await openApp(page, {
      ...video,
      videoSource: true,
      worker: 'ready',
      features: FEATURES,
      installed: [QUICK, NOISE],
      settings: {
        ...video.settings,
        task: 'video',
        video_task: 'denoise',
        selected_video_model_id: 'frame_by_frame',
        selected_model_id: NOISE,
        output_scale: 1,
        fix_stages: NOISE_STAGES,
        fixes: ['noise'],
        preview_patch_shown: true,
      },
    });
    await showPane(page, 'preview');
    // The source player is up, as the real host gives it.
    await expect(page.locator('video').first()).toBeAttached();
    await expect(previewButton(page)).toHaveCount(0);
    await page.waitForTimeout(700);
    await expect(patchBar(page)).toHaveCount(0);
    expect(await requests(page)).toHaveLength(0);
  });
});

const HVI = 'cidnet_lowlight';
const lowStage = (strength: number) => ({
  step: 'lowlight',
  model_id: HVI,
  params: { lowlight_strength: strength },
});

test.describe('preview patch, Low light', () => {
  test('Low light is a chip after Original, and a missing model offers its download', async ({
    page,
  }) => {
    await openApp(page, {
      ...dim,
      settings: { ...dim.settings, output_scale: 4, step_stages: [lowStage(0.5)] },
      patch: { missing: 0 },
    });
    await turnOn(page);
    await expect(chips(page).getByRole('button')).toHaveText(['Original', /^↓\s*Low light$/, '4×']);
    await expect(chips(page).getByRole('button', { name: 'Low light' })).toHaveAttribute(
      'title',
      'HVI-CIDNet is not downloaded.',
    );
    await expect(
      patchBar(page).getByRole('button', { name: 'Download 8 MB and preview' }),
    ).toBeVisible();
  });

  test('the patch follows the strength slider', async ({ page }) => {
    await openApp(page, {
      ...dim,
      installed: [...(dim.installed ?? []), HVI],
      settings: { ...dim.settings, output_scale: 4, step_stages: [lowStage(0.5)] },
    });
    await turnOn(page);
    await expect(chips(page).getByRole('button')).toHaveText(['Original', 'Low light', '4×']);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    const first = await frame(page).locator('img').getAttribute('src');
    const before = (await hostCalls(page, 'save_settings')).length;
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: /^Low light options/ }).click();
    const slider = page.getByRole('slider', { name: 'Strength' });
    await slider.evaluate((input: HTMLInputElement) => {
      input.value = '80';
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    // Within a moment the patch asks for the brightening alone, with the new strength.
    await expect
      .poll(async () => (await requests(page)).filter((r) => r.stageLimit === 1).length)
      .toBe(1);
    const drag = (await requests(page)).find((r) => r.stageLimit === 1)!;
    expect(drag.input.step_stages).toEqual([lowStage(0.8)]);
    // Nothing is saved while it moves.
    expect((await hostCalls(page, 'save_settings')).length).toBe(before);
    await showPane(page, 'preview');
    await expect(chips(page).getByRole('button', { name: 'Low light' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page).locator('img')).not.toHaveAttribute('src', first!);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
  });

  /** The patch on, every step shown, and the Low light popover open with its slider. */
  async function lowLightReady(page: Page, delayMs: number) {
    await openApp(page, {
      ...dim,
      installed: [...(dim.installed ?? []), HVI],
      settings: { ...dim.settings, output_scale: 4, step_stages: [lowStage(0.5)] },
      patch: { delayMs },
    });
    await turnOn(page);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: /^Low light options/ }).click();
    return page.getByRole('slider', { name: 'Strength' });
  }

  test('the Low light chip stays shown while dragging', async ({ page }) => {
    const slider = await lowLightReady(page, 600);
    const lowChip = chips(page).getByRole('button', { name: 'Low light' });
    let previous = '';
    for (const value of ['60', '70']) {
      await slider.evaluate((input: HTMLInputElement, next) => {
        input.value = next;
        input.dispatchEvent(new Event('input', { bubbles: true }));
      }, value);
      // While the new strength is mixed, the picture of the last one stays on the patch.
      await expect(lowChip.locator('.activity-dot')).toHaveCount(1);
      await expect(lowChip).toHaveAttribute('aria-pressed', 'true');
      await expect(frame(page).locator('img')).toHaveCount(1);
      const shown = (await frame(page).locator('img').getAttribute('src')) ?? '';
      expect(shown).not.toBe('');
      // From the second move on, that is the picture the move before it landed.
      if (previous) expect(shown).toBe(previous);
      await expect(lowChip.locator('.activity-dot')).toHaveCount(0);
      await expect(frame(page).locator('img')).not.toHaveAttribute('src', shown);
      previous = (await frame(page).locator('img').getAttribute('src')) ?? '';
    }
  });

  test('a drag back to the start value lets the later steps run again', async ({ page }) => {
    const slider = await lowLightReady(page, 0);
    const box = await slider.boundingBox();
    if (!box) throw new Error('missing slider');
    const y = box.y + box.height / 2;
    const before = (await hostCalls(page, 'save_settings')).length;
    await page.mouse.move(box.x + box.width * 0.45, y);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.85, y, { steps: 4 });
    await expect(slider).not.toHaveValue('50');
    await expect
      .poll(async () => (await requests(page)).filter((r) => r.stageLimit === 1).length)
      .toBeGreaterThan(0);
    // Back to where it started, found pixel by pixel: the browser fires no change there.
    for (let x = box.x + box.width * 0.85; x > box.x; x -= 2) {
      await page.mouse.move(x, y);
      if ((await slider.inputValue()) === '50') break;
    }
    await expect(slider).toHaveValue('50');
    await page.mouse.up();
    // The whole plan runs again: the upscale is shown, and nothing was saved.
    await expect
      .poll(async () => {
        const last = (await requests(page)).at(-1);
        return last ? (last.stageLimit ?? null) : 'none';
      })
      .toBeNull();
    await showPane(page, 'preview');
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect((await hostCalls(page, 'save_settings')).length).toBe(before);
    const last = (await requests(page)).at(-1)!;
    expect(last.input.step_stages).toEqual([lowStage(0.5)]);
  });
});

const WINDOWSEAT = 'windowseat_q3';
const glassPatch = {
  ...glass,
  settings: {
    ...glass.settings,
    output_scale: 4,
    step_stages: [{ step: 'dereflect', model_id: WINDOWSEAT }],
  },
};

test.describe('preview patch, Reflections', () => {
  test('waits for Update preview with the measured time, then runs and the later chips follow', async ({
    page,
  }) => {
    await openApp(page, {
      ...glassPatch,
      installed: [...(glass.installed ?? []), WINDOWSEAT],
      patch: { reflectionSeconds: 14 },
    });
    await turnOn(page);
    await expect(chips(page).getByRole('button')).toHaveText(['Original', 'Reflections', '4×']);
    const update = patchBar(page).getByRole('button', { name: /^Update preview/ });
    await expect(update).toHaveText('Update preview · about 15 s');
    await expect(frame(page)).toHaveClass(/dashed/);
    // The step never runs by itself under Automatic: the request waits and asks for no force.
    expect((await requests(page)).every((request) => !request.force)).toBe(true);
    await expect(frame(page).locator('img')).toHaveCount(0);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(update).toHaveCount(0);
    await expect(chips(page).getByRole('button', { name: 'Reflections' })).toHaveAttribute(
      'title',
      /^After Reflections · /,
    );
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('says no time before one is measured', async ({ page }) => {
    await openApp(page, { ...glassPatch, installed: [...(glass.installed ?? []), WINDOWSEAT] });
    await turnOn(page);
    await expect(patchBar(page).getByRole('button', { name: /^Update preview/ })).toHaveText(
      'Update preview',
    );
    await expect(frame(page)).toHaveClass(/dashed/);
  });

  test('a missing size offers its download', async ({ page }) => {
    await openApp(page, glassPatch);
    await turnOn(page);
    await expect(chips(page).getByRole('button')).toHaveText([
      'Original',
      /^↓\s*Reflections$/,
      '4×',
    ]);
    await expect(chips(page).getByRole('button', { name: 'Reflections' })).toHaveAttribute(
      'title',
      'WindowSeat is not downloaded.',
    );
    const download = patchBar(page).getByRole('button', { name: 'Download 10.2 GB and preview' });
    await expect(download).toBeVisible();
    await download.click();
    await expect
      .poll(async () => (await hostCalls(page, 'download_model')).map((call) => call.args))
      .toEqual([expect.objectContaining({ modelId: WINDOWSEAT })]);
  });
});

const KANDINSKY = 'kandinsky_imagesr_2_q8';
const kandinskyPatch = {
  ...kandinsky,
  installed: [...(kandinsky.installed ?? []), KANDINSKY],
};

test.describe('preview patch, Kandinsky ImageSR', () => {
  test('Try on this photo puts Kandinsky ImageSR in the square as B', async ({ page }) => {
    await openApp(page, {
      ...kandinskyPatch,
      installed: [...kandinskyPatch.installed, QUICK],
      settings: { ...kandinskyPatch.settings, selected_model_id: QUICK },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Choose others…' }).click();
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library
      .getByRole('button', { name: /^Kandinsky ImageSR/ })
      .first()
      .click();
    await library.getByRole('button', { name: 'Try on this photo' }).click();
    await expect(library).toHaveCount(0);
    await expect
      .poll(async () => (await requests(page, 'b')).at(-1)?.replace)
      .toEqual({ slot: 'b', fix: 'upscale', model_id: KANDINSKY });
    const sides = patchBar(page).getByRole('group', { name: 'Compare models' }).getByRole('button');
    await expect(sides.nth(1)).toHaveText(/^B\s*Kandinsky ImageSR/);
  });

  test('an untimed model waits for Update preview, then runs and shows a picture', async ({
    page,
  }) => {
    await openApp(page, kandinskyPatch);
    await turnOn(page);
    await expect(chips(page).getByRole('button')).toHaveText(['Original', '4×']);
    const update = patchBar(page).getByRole('button', { name: /^Update preview/ });
    // No time until this computer has timed the model: it would load 4 to 8 GB by itself.
    await expect(update).toHaveText('Update preview');
    await expect(frame(page)).toHaveClass(/dashed/);
    expect((await requests(page)).every((request) => !request.force)).toBe(true);
    await expect(frame(page).locator('img')).toHaveCount(0);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('a new creativity makes the patch wait again, now with the measured time', async ({
    page,
  }) => {
    await openApp(page, kandinskyPatch);
    await turnOn(page);
    await patchBar(page)
      .getByRole('button', { name: /^Update preview/ })
      .click();
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(frame(page)).not.toHaveClass(/dashed/);
    const before = (await requests(page)).length;
    await showPane(page, 'enhance');
    await page
      .getByRole('radiogroup', { name: 'Creativity' })
      .getByRole('radio', { name: 'Creative' })
      .click();
    await showPane(page, 'preview');
    await expect.poll(async () => (await requests(page)).length).toBeGreaterThan(before);
    const last = (await requests(page)).at(-1)!;
    expect(last.force).toBe(false);
    expect(
      (last.input as unknown as { primary_params?: { creativity: number } }).primary_params,
    ).toEqual({ creativity: 8 });
    await expect(frame(page)).toHaveClass(/dashed/);
    await expect(patchBar(page).getByRole('button', { name: /^Update preview/ })).toHaveText(
      'Update preview · about 35 s',
    );
  });

  test('a missing model offers its download', async ({ page }) => {
    await openApp(page, kandinsky);
    await turnOn(page);
    await expect(chips(page).getByRole('button')).toHaveText(['Original', /^↓\s*4×$/]);
    await expect(
      patchBar(page).getByRole('button', { name: 'Download 4.4 GB and preview' }),
    ).toBeVisible();
  });
});

const removePatch = {
  ...patchScenario,
  features: [
    ...FEATURES,
    'image_remove_objects',
    'image_remove_objects_model',
    'stage_params_and_masks',
    'patch_remove',
  ],
  installed: [...patchScenario.installed, 'migan'],
  removeMarks: { 1: [{ mode: 'paint' as const, size: 60, points: [400, 400, 500, 450] }] },
  settings: {
    ...patchScenario.settings,
    step_stages: [{ step: 'remove', params: { remove_method: 'auto' } }],
  },
};

test.describe('preview patch, Remove objects', () => {
  test('with patch_remove the chip is not struck through and shows its picture', async ({
    page,
  }) => {
    await openApp(page, { ...removePatch, patch: { delayMs: 250, removeWindows: 5 } });
    await turnOn(page);
    const row = chips(page).getByRole('button');
    await expect(row).toHaveText(['Original', 'Remove objects', 'Noise', '4×']);
    await expect(patchBar(page).getByRole('status')).toHaveText(/Remove objects 2\/5 · \d+ s/);
    const chip = chips(page).getByRole('button', { name: 'Remove objects' });
    await expect(chip).toBeEnabled();
    await expect(chip).not.toHaveCSS('text-decoration-line', 'line-through');
    await expect(chip).toHaveAttribute('title', /^After Remove objects · /);
    await chip.click();
    await expect(chip).toHaveAttribute('aria-pressed', 'true');
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('without it the chip is struck through as before', async ({ page }) => {
    await openApp(page, {
      ...removePatch,
      features: removePatch.features.filter((feature) => feature !== 'patch_remove'),
    });
    await turnOn(page);
    const chip = chips(page).getByRole('button', { name: 'Remove objects' });
    await expect(chip).toBeDisabled();
    await expect(chip).toHaveCSS('text-decoration-line', 'line-through');
    await expect(chip).toHaveAttribute(
      'title',
      'Remove objects shows in the result, not in the preview patch.',
    );
  });

  test('a fill that waits offers Update preview', async ({ page }) => {
    await openApp(page, { ...removePatch, patch: { removeSeconds: 20 } });
    await turnOn(page);
    const update = patchBar(page).getByRole('button', { name: /^Update preview/ });
    await expect(update).toHaveText('Update preview · about 20 s');
    await expect(frame(page)).toHaveClass(/dashed/);
    expect((await requests(page)).every((request) => !request.force)).toBe(true);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(update).toHaveCount(0);
    await expect(chips(page).getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(frame(page)).not.toHaveClass(/dashed/);
  });
});
