import { expect, test, type Locator, type Page } from '@playwright/test';
import { layoutFor } from '../src/lib/layoutMode';
import { openApp, showPane } from './app';
import { emit, finishDownload, hostCalls, progressDownload } from './fake-host';
import { dim, glass, kandinsky, ready, scratchedModel, video } from './fixtures';

// The preview patch against the fake host: the Preview button, the request the app sends,
// the floating square controls and status pills (both single-square and model comparison),
// moving via the handle, host states, Settings, the inline fix tray link, and model/creativity/step
// previews.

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

const isCompact = (page: Page) => layoutFor(page.viewportSize()?.width ?? 1024, 100).compact;
const previewButton = (page: Page) =>
  isCompact(page) ? page.locator('.patch-toggle') : page.locator('.foot-preview-btn');
const squareControls = (page: Page) => page.getByRole('group', { name: 'Preview square controls' });
const moveHandle = (page: Page) =>
  squareControls(page).getByRole('button', { name: 'Drag handle to move preview square' });
const toggleSwitch = (page: Page) => squareControls(page).getByRole('radio', { name: 'Result' });
const originalRadio = (page: Page) => squareControls(page).getByRole('radio', { name: 'Original' });
const frame = (page: Page) => page.getByTestId('patch-frame');
const fix = (page: Page, name: string) =>
  page.getByRole('group', { name: 'Clean up' }).getByRole('checkbox', { name, exact: true });

async function expandTray(checkbox: Locator): Promise<void> {
  const trigger = checkbox.locator('../..').locator('.fix-value');
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click();
  }
}

async function dismissBanner(page: Page): Promise<void> {
  const later = page.getByRole('button', { name: 'Not now' });
  if (await later.isVisible()) await later.click();
}

/** Opens two-model comparison by choosing SCUNet Color as candidate B on Noise. */
async function openNoiseCompareB(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  await dismissBanner(page);
  await expandTray(fix(page, 'Noise'));
  await page
    .getByRole('group', { name: 'Noise options' })
    .getByRole('button', { name: /^(All \d+ models|Open in library)…$/ })
    .click();
  const library = page.getByRole('dialog', { name: 'Model library' });
  await library.getByRole('button', { name: /^SCUNet Color/ }).click();
  await library.getByRole('button', { name: 'Try on this photo' }).click();
  await expect(library).toHaveCount(0);
  await showPane(page, 'preview');
  await expect(squareControls(page).getByRole('group', { name: 'Compare models' })).toBeVisible();
}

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
    await expect(button).toHaveAttribute('title', /place one square on this photo/i);
    await expect(squareControls(page)).toHaveCount(0);
    await button.click();
    await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(button).toHaveAttribute('title', /^Close the .*preview \(P or Esc\)$/);
    await expect(squareControls(page)).toBeVisible();
    await expect(frame(page)).toBeVisible();
    expect(await hostCalls(page, 'set_preference')).toContainEqual(
      expect.objectContaining({ args: { name: 'preview_patch_shown', value: true } }),
    );
    // The floating comparison pill stays in place, disabled while the square is open.
    await expect(
      page
        .getByRole('radiogroup', { name: 'Comparison view' })
        .getByRole('radio', { name: 'Split' }),
    ).toBeDisabled();
    // Other work in the app does not turn it off.
    await showPane(page, 'enhance');
    await fix(page, 'Blur').check();
    await fix(page, 'Blur').uncheck();
    await showPane(page, 'preview');
    await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(squareControls(page)).toBeVisible();
    await button.click();
    await expect(button).toHaveAttribute('aria-pressed', 'false');
    await expect(squareControls(page)).toHaveCount(0);
  });

  test('the frame lies over the photo at the region and the controls stay on the canvas', async ({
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
    const controls = await box(squareControls(page));
    expect(controls.x).toBeGreaterThanOrEqual(well.x - 1);
    expect(controls.y).toBeGreaterThanOrEqual(well.y - 1);
    expect(controls.x + controls.width).toBeLessThanOrEqual(well.x + well.width + 1);
    expect(controls.y + controls.height).toBeLessThanOrEqual(well.y + well.height + 1);
    expect(controls.y).toBeLessThanOrEqual(square.y + 12);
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

  test('shows progress while computing, reveals the final step when done, and toggles On/Off without recomputing', async ({
    page,
  }) => {
    await openApp(page, { ...patchScenario, patch: { delayMs: 250 } });
    await turnOn(page);
    const loading = page.getByRole('status', { name: 'Previewing' });
    await expect(loading).toBeVisible();
    await expect(loading.locator('[role="progressbar"].patch-progress')).toHaveCount(1);
    await expect(toggleSwitch(page)).toBeDisabled();
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'false');
    await expect(loading).toHaveCount(0);
    await expect(frame(page).locator('img')).toHaveCount(1);
    const upscaled = await frame(page).locator('img').getAttribute('src');
    const before = (await requests(page)).length;
    await originalRadio(page).click();
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'false');
    await expect(frame(page).locator('img')).toHaveCount(0);
    await toggleSwitch(page).click();
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveAttribute('src', upscaled!);
    expect(await requests(page)).toHaveLength(before);
  });

  test('Space shows the original and the result, once per press, without a permanent keycap on the switch', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    const toggle = toggleSwitch(page);
    const orig = originalRadio(page);
    await expect(toggle).toBeEnabled({ timeout: 10_000 });
    await expect(toggle).toHaveAttribute('aria-checked', 'true');
    await expect(toggle).toHaveAttribute('aria-keyshortcuts', 'Space');
    await expect(orig).toHaveAttribute('title', 'Show the original · Space, or hold M to peek');
    await expect(toggle).toHaveAttribute('title', 'Show the result · Space, or hold M to peek');
    await expect(toggle.locator('kbd.patch-key')).toHaveCount(0);
    const before = (await requests(page)).length;

    // Focus on nothing: Space flips the square to the original.
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await page.keyboard.press('Space');
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await expect(orig).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveCount(0);

    // A held Space repeats; it flips once.
    await page.keyboard.down('Space');
    await page.keyboard.down('Space');
    await page.keyboard.down('Space');
    await page.keyboard.up('Space');
    await expect(toggle).toHaveAttribute('aria-checked', 'true');
    await expect(orig).toHaveAttribute('aria-checked', 'false');
    await expect(frame(page).locator('img')).toHaveCount(1);

    // From the Move handle too; on the focused radio Space triggers its own click without double-toggling.
    await moveHandle(page).focus();
    await page.keyboard.press('Space');
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await toggle.focus();
    await page.keyboard.press('Space');
    await expect(toggle).toHaveAttribute('aria-checked', 'true');
    await expect(orig).toHaveAttribute('title', 'Show the original · Space, or hold M to peek');

    // Flipping shows what is there; it asks for nothing.
    expect(await requests(page)).toHaveLength(before);
  });

  test('a removed background still shows the final preview, also in a comparison', async ({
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
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveCount(1);

    await openNoiseCompareB(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('Dust & scratches without its model shows Download then preview and no in-square pill, also in a comparison', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      photos: 2,
      features: [...FEATURES, ...scratchedModel.features!],
      marks: scratchedModel.marks,
      settings: { ...patchScenario.settings, step_stages: [{ step: 'repair' }] },
      concurrentDownloads: true,
    });
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveText(/^Download .+, then preview$/);
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);

    await openNoiseCompareB(page);
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
    await expect(page.locator('.patch-status-pill[role="status"]')).toContainText(
      'is not downloaded.',
    );
    await expect(previewButton(page)).toHaveText(/^Download .+, then preview$/);
    await expect(previewButton(page)).not.toHaveAttribute('aria-pressed');
    await expect(squareControls(page).getByRole('button', { name: 'Use B' })).toBeDisabled();
  });

  test('arrow keys on the Move handle move the square by 32 and with Shift by 128', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    const handle = moveHandle(page);
    await handle.focus();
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
    await expect(handle).toBeFocused();
    // Arrow keys belong to the Move handle: on the toggle switch they do nothing.
    await toggleSwitch(page).focus();
    await page.keyboard.press('ArrowRight');
    await page.waitForTimeout(500);
    expect(await requests(page)).toHaveLength(3);
  });

  test('the close control is at the right end of the handle bar, and closes the preview', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    const close = squareControls(page).getByRole('button', { name: 'Close preview' });
    await expect(close).toHaveAttribute('title', 'Close preview (P or Esc)');
    const where = await box(close);
    const bar = await box(squareControls(page));
    expect(bar.x + bar.width - (where.x + where.width)).toBeLessThanOrEqual(6);
    await close.click();
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect(squareControls(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    expect(await hostCalls(page, 'set_preference')).toContainEqual(
      expect.objectContaining({ args: { name: 'preview_patch_shown', value: false } }),
    );
  });

  test('the host waits on a setting change under manual: Update preview asks again and forces the run', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      settings: { ...patchScenario.settings, preview_patch: 'manual' },
    });
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await fix(page, 'Blur').check();
    await showPane(page, 'preview');
    const update = page
      .getByRole('group', { name: 'Preview update' })
      .getByRole('button', { name: /^Update preview/ });
    await expect(update).toHaveText('Update preview (~12s)');
    // The frame is dashed while its picture is older than the settings.
    await expect(frame(page)).toHaveClass(/dashed/);
    expect((await requests(page)).at(-1)!.force).toBe(false);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(update).toHaveCount(0);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page)).not.toHaveClass(/dashed/);
  });

  test('clicking Download N, then preview once downloads and finishes the preview (even in manual mode)', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      installed: [QUICK],
      settings: { ...patchScenario.settings, preview_patch: 'manual' },
      concurrentDownloads: true,
    });
    await showPane(page, 'preview');
    const btn = previewButton(page);
    await expect(btn).toHaveText(/^Download .+, then preview$/);
    await expect(btn).not.toHaveAttribute('aria-pressed');

    await btn.click();
    await expect(squareControls(page)).toBeVisible();
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
    await expect(toggleSwitch(page)).toBeDisabled();

    await progressDownload(page, NOISE, 40);
    await expect(page.locator('.patch-status-pill[role="status"]')).toContainText(
      'Downloading · 40%',
    );
    await expect(frame(page).locator('img')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Cancel download' })).toBeVisible();

    await finishDownload(page, NOISE);
    await expect
      .poll(async () => (await hostCalls(page, 'download_model')).map((call) => call.args))
      .toEqual([expect.objectContaining({ modelId: NOISE })]);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(frame(page)).not.toHaveClass(/dashed/);
    if (!isCompact(page)) {
      await expect(previewButton(page)).toHaveText('Preview on');
      await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    }
  });

  test('cancelling mid-download disarms auto-run, keeps resumable bytes, and resumes on next click', async ({
    page,
  }) => {
    await openApp(page, {
      ...patchScenario,
      installed: [QUICK],
      concurrentDownloads: true,
    });
    await showPane(page, 'preview');
    const btn = previewButton(page);
    const initialLabel = (await btn.textContent())?.trim() ?? '';
    expect(initialLabel).toMatch(/^Download .+, then preview$/);

    await btn.click();
    await progressDownload(page, NOISE, 50);
    await expect(page.locator('.patch-status-pill[role="status"]')).toContainText(
      'Downloading · 50%',
    );

    await page.getByRole('button', { name: 'Cancel download' }).click();
    await expect(page.getByRole('button', { name: 'Cancel download' })).toHaveCount(0);
    // Square stays open with status text (no download pill), foot button returns with remaining size.
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
    await expect(page.locator('.patch-status-pill[role="status"]')).toContainText(
      'is not downloaded.',
    );
    await expect(btn).toHaveText(/^Download .+, then preview$/);
    await expect(btn).not.toHaveAttribute('aria-pressed');
    const resumedLabel = (await btn.textContent())?.trim() ?? '';
    expect(resumedLabel).not.toBe(initialLabel);
    await expect(frame(page).locator('img')).toHaveCount(0);

    // Clicking the button again resumes the download and runs the preview to completion.
    await btn.click();
    await progressDownload(page, NOISE, 80);
    await expect(page.locator('.patch-status-pill[role="status"]')).toContainText(
      'Downloading · 80%',
    );
    await finishDownload(page, NOISE);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(frame(page)).not.toHaveClass(/dashed/);
  });

  test('a failed preview says so and Retry asks once more', async ({ page }) => {
    await openApp(page, { ...patchScenario, patch: { fail: 'Out of memory' } });
    await turnOn(page);
    const state = page.locator('.patch-status-pill.error[role="alert"]');
    await expect(state).toContainText('Out of memory');
    const before = (await requests(page)).length;
    await state.getByRole('button', { name: 'Retry' }).click();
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

  test('See it on this photo from a fix popover turns the patch on', async ({ page }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await expandTray(fix(page, 'Noise'));
    const tray = page.getByRole('group', { name: 'Noise options' });
    await tray.getByRole('button', { name: 'See it on this photo' }).click();
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    await expect(squareControls(page)).toBeVisible();
    await expect(frame(page)).toBeVisible();
    await expect.poll(async () => (await requests(page)).length).toBe(1);
  });

  test('the Model row hints at trying other models and opens the library', async ({ page }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    const hint = page.locator('.try-others');
    await expect(hint).toHaveText('Try others on this photo');
    await hint.getByRole('button', { name: 'Try others on this photo' }).click();
    await expect(page.getByRole('dialog', { name: 'Model library' })).toBeVisible();
  });

  test('Try on this photo shows A and B in the pill; X flips; Use B applies it; Close ends it', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await openNoiseCompareB(page);
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('.patch-bar')).toHaveCount(0);
    const compare = squareControls(page).getByRole('group', { name: 'Compare models' });
    await expect(compare).toHaveAttribute('title', 'Press X to flip');
    const sides = compare.getByRole('button');
    await expect(sides).toHaveCount(2);
    await expect(sides.nth(0)).toHaveText(/^A\s*RealPLKSR Denoise/);
    await expect(sides.nth(1)).toHaveText(/^B\s*SCUNet Color/);
    await expect(sides.nth(1)).toHaveAttribute('aria-pressed', 'true');
    await expect(squareControls(page).getByRole('button', { name: 'Keep A' })).toHaveCount(0);
    await expect
      .poll(async () => (await requests(page, 'b')).at(-1)?.replace)
      .toEqual({ slot: 'b', fix: 'noise', model_id: 'scunet_color_real_psnr' });
    expect(await requests(page, 'a')).not.toHaveLength(0);
    await expect(frame(page).locator('img')).toHaveCount(1);

    await page.keyboard.press('x');
    await expect(sides.nth(0)).toHaveAttribute('aria-pressed', 'true');
    await page.keyboard.press('x');
    await expect(sides.nth(1)).toHaveAttribute('aria-pressed', 'true');
    await sides.nth(0).click();
    await expect(sides.nth(0)).toHaveAttribute('aria-pressed', 'true');

    // Close ends the comparison and closes the preview without changing the model.
    const savesBefore = (await hostCalls(page, 'save_settings')).length;
    await squareControls(page).getByRole('button', { name: 'Close preview' }).click();
    await expect(squareControls(page)).toHaveCount(0);
    expect(await hostCalls(page, 'save_settings')).toHaveLength(savesBefore);

    // Use B makes B the job's model for that fix and keeps the single-square preview open.
    await openNoiseCompareB(page);
    await expect(compare).toBeVisible();
    await expect(squareControls(page).getByRole('button', { name: 'Use B' })).toBeEnabled();
    await squareControls(page).getByRole('button', { name: 'Use B' }).click();
    await expect(compare).toHaveCount(0);
    await expect(squareControls(page)).toBeVisible();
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
    await expect(squareControls(page)).toHaveCount(0);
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
    await expect(squareControls(page)).toHaveCount(0);
    expect(await requests(page)).toHaveLength(1);
    await expect
      .poll(async () => (await setPreferences(page)).at(-1))
      .toEqual({
        name: 'preview_patch_shown',
        value: false,
      });
  });

  test('browsing a second photo keeps the first photo’s preview running', async ({ page }) => {
    await openApp(page, { ...patchScenario, photos: 2, patch: { delayMs: 1500 } });
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    expect((await requests(page))[0].mediaId).toBe('photo-1');
    await showPane(page, 'media');
    await page.getByRole('button', { name: /^Alpine lake 2\.jpg/ }).click();
    await showPane(page, 'media');
    const progress = page.getByRole('progressbar', { name: 'Progress of Alpine lake 1.jpg' });
    await expect(progress).toBeVisible();
    await expect(
      page.getByRole('progressbar', { name: 'Progress of Alpine lake 2.jpg' }),
    ).toHaveCount(0);
    await showPane(page, 'preview');
    // The second photo has no controls, square, or request of its own.
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    await expect(squareControls(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    await showPane(page, 'media');
    await expect(progress).toHaveCount(0);
    expect(await requests(page)).toHaveLength(1);
    expect(await hostCalls(page, 'cancel_patch_preview')).toHaveLength(0);
    await page.getByRole('button', { name: /^Alpine lake 1\.jpg/ }).click();
    await showPane(page, 'preview');
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'true');
    expect(await requests(page)).toHaveLength(1);
    await showPane(page, 'media');
    await page.getByRole('button', { name: /^Alpine lake 2\.jpg/ }).click();
    await showPane(page, 'preview');
    // Explicitly opening a preview on another photo replaces the first one.
    await previewButton(page).click();
    await expect(frame(page)).toBeVisible();
    await expect.poll(async () => (await requests(page)).at(-1)?.mediaId).toBe('photo-2');
    expect(await hostCalls(page, 'cancel_patch_preview')).toContainEqual(
      expect.objectContaining({ args: { slot: 'a' } }),
    );
  });

  /** The frame and its handle bar are inside the canvas. */
  async function expectWholeFrameInView(page: Page) {
    const well = await box(page.locator('.canvas-well'));
    const square = await box(frame(page));
    const controls = await box(squareControls(page));
    expect(square.x).toBeGreaterThanOrEqual(well.x - 1);
    expect(square.y).toBeGreaterThanOrEqual(well.y - 1);
    expect(square.x + square.width).toBeLessThanOrEqual(well.x + well.width + 1);
    expect(square.y + square.height).toBeLessThanOrEqual(well.y + well.height + 1);
    expect(controls.x).toBeGreaterThanOrEqual(well.x - 1);
    expect(controls.y).toBeGreaterThanOrEqual(well.y - 1);
    expect(controls.x + controls.width).toBeLessThanOrEqual(well.x + well.width + 1);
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
      // Opening never zooms in; the square stays inside the canvas.
      const square = await box(frame(page));
      expect(square.width).toBeLessThanOrEqual(384 + 1);
      expect(square.width).toBeGreaterThan(20);
      // Re-opening brings the square back into view after the canvas was zoomed.
      await page.locator('.canvas-well').hover();
      await page.mouse.wheel(0, 300);
      await previewButton(page).click();
      await previewButton(page).click();
      await expect(frame(page)).toBeVisible();
      await expectWholeFrameInView(page);
    });

  test('closing puts the view back', async ({ page }) => {
    await openApp(page, { ...patchScenario, photoSize: { width: 6000, height: 4000 } });
    await showPane(page, 'preview');
    const zoomText = () =>
      page.locator('.preview-pane .zoom-readout:visible').first().textContent();
    const oneToOne = () =>
      page.locator('.preview-pane button:visible', { hasText: /^1:1$/ }).first();
    await page.locator('.canvas-well').hover();
    expect(await zoomText()).toBe('100%');
    const fitted = await box(page.locator('.image-stage .source-image').first());
    await previewButton(page).click();
    await expect(frame(page)).toBeVisible();
    // Opening never zooms in (stays at 100 % Fit).
    await page.locator('.canvas-well').hover();
    expect(await zoomText()).toBe('100%');
    // Zooming to 1:1 while open goes far above Fit, and closing restores the Fit view.
    await oneToOne().click();
    await expect.poll(async () => parseInt((await zoomText()) ?? '0')).toBeGreaterThan(500);
    await squareControls(page).getByRole('button', { name: 'Close preview' }).click();
    await expect(squareControls(page)).toHaveCount(0);
    await page.locator('.canvas-well').hover();
    await expect.poll(zoomText).toBe('100%');
    const back = await box(page.locator('.image-stage .source-image').first());
    expect(Math.abs(back.x - fitted.x)).toBeLessThan(1.5);
    expect(Math.abs(back.width - fitted.width)).toBeLessThan(1.5);
    // Focus is back on the button which opened it.
    await expect(previewButton(page)).toBeFocused();
    await previewButton(page).click();
    await expect(frame(page)).toBeVisible();
    await page.locator('.canvas-well').hover();
    await oneToOne().click();
    await expect.poll(async () => parseInt((await zoomText()) ?? '0')).toBeGreaterThan(500);
    await page.keyboard.press('Escape');
    await expect(squareControls(page)).toHaveCount(0);
    await expect.poll(zoomText).toBe('100%');
  });

  /** A point on the photo, clear of the handle bar at the top and the zoom bar at the bottom. */
  async function pointOnPhoto(page: Page, fractionX: number, fractionY: number) {
    const well = await box(page.locator('.canvas-well'));
    return { x: well.x + well.width * fractionX, y: well.y + well.height * fractionY };
  }

  test('stray clicks on the photo send no request; dragging the Move handle sends one request per drop', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    await expect(squareControls(page)).toBeVisible();

    // Clicking on the photo does not move the square or trigger recompute.
    const stray = await pointOnPhoto(page, 0.25, 0.55);
    await page.mouse.click(stray.x, stray.y);
    await page.waitForTimeout(400);
    expect(await requests(page)).toHaveLength(1);

    // Dragging the Move handle moves the square and sends exactly one request on drop.
    for (const [dx, dy] of [
      [80, 48],
      [-64, -32],
    ]) {
      const before = (await requests(page)).length;
      const startRegion = (await requests(page)).at(-1)!.region;
      const handleBox = await box(moveHandle(page));
      const hx = handleBox.x + handleBox.width / 2;
      const hy = handleBox.y + handleBox.height / 2;
      await page.mouse.move(hx, hy);
      await page.mouse.down();
      await page.mouse.move(hx + dx, hy + dy, { steps: 5 });
      await expect(frame(page).locator('img')).toHaveCount(0);
      await page.mouse.up();
      await expect.poll(async () => (await requests(page)).length).toBe(before + 1);
      await page.waitForTimeout(400);
      expect(await requests(page)).toHaveLength(before + 1);
      const got = (await requests(page)).at(-1)!.region;
      expect(got.x % 16).toBe(0);
      expect(got.y % 16).toBe(0);
      expect(got.x !== startRegion.x || got.y !== startRegion.y).toBe(true);
    }
  });

  test('a drag sends none', async ({ page }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect.poll(async () => (await requests(page)).length).toBe(1);
    // Zoom in to 1:1 so the photo has room to pan (opening stays at Fit).
    await page.locator('.canvas-well').hover();
    await page.locator('.preview-pane button:visible', { hasText: /^1:1$/ }).first().click();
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
    await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(0);
    const first = await frame(page).locator('img').getAttribute('src');
    // 2× instead of 4×: the plan changes behind the square.
    await showPane(page, 'enhance');
    await page.getByRole('radio', { name: '2×', exact: true }).click();
    await showPane(page, 'preview');
    // While the new run works, the 4× picture of the earlier settings stays, dashed, with progress.
    await expect(frame(page)).toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).toHaveAttribute('src', first!);
    await expect(page.getByRole('status', { name: 'Previewing' })).toBeVisible();
    // The new picture replaces it and the line turns solid.
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).not.toHaveAttribute('src', first!);
    await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(0);
  });

  test('a changed setting dashes the picture and shows Previewing at once, before the new run', async ({
    page,
  }) => {
    await openApp(page, patchScenario);
    await turnOn(page);
    await expect(frame(page).locator('img')).toHaveCount(1);
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await showPane(page, 'enhance');
    await page.getByRole('radio', { name: '2×', exact: true }).click();
    await showPane(page, 'preview');
    // The request waits 400 ms for more changes; the picture is dashed immediately.
    await expect(frame(page)).toHaveClass(/dashed/, { timeout: 250 });
    await expect(page.getByRole('status', { name: 'Previewing' })).toBeVisible({ timeout: 250 });
    // The new picture lands and the square is solid again.
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(0);
  });

  /** The widest run of the frame's colour that a horizontal line across its left edge shows. */
  async function lineWidth(page: Page): Promise<number> {
    const outline = page.locator('.patch-frame-outline');
    const square = await box(outline);
    const accent = await outline.evaluate((element) => getComputedStyle(element).borderTopColor);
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
      await showPane(page, 'preview');
      // Zoom to 1:1 first (>= 240 px square): opening keeps 1:1 and scrolls the square into view.
      await page.locator('.canvas-well').hover();
      await page.locator('.preview-pane button:visible', { hasText: /^1:1$/ }).first().click();
      await turnOn(page);
      await expect(frame(page)).toBeVisible();
      if (name === 'dashed') {
        await showPane(page, 'enhance');
        await dismissBanner(page);
        await fix(page, 'Blur').check();
        await showPane(page, 'preview');
        await expect(frame(page)).toHaveClass(/dashed/);
      } else {
        await expect(frame(page)).not.toHaveClass(/dashed/);
      }
      const readout = page.locator('.preview-pane .zoom-readout:visible').first();
      await page.locator('.canvas-well').hover();
      await expect
        .poll(async () => parseInt((await readout.textContent()) ?? '0'))
        .toBeGreaterThan(500);
      await page.mouse.move(0, 0);
      const width = await lineWidth(page);
      expect(width).toBeGreaterThanOrEqual(1);
      expect(width).toBeLessThanOrEqual(3);
    });

  test('Back to Noise returns to the Enhance page with focus on the Noise row', async ({
    page,
  }) => {
    test.skip(!test.info().project.name.endsWith('-1024'), 'compact drawer layout test');
    await page.setViewportSize({ width: 960, height: 700 });
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await expandTray(fix(page, 'Noise'));
    await page
      .getByRole('group', { name: 'Noise options' })
      .getByRole('button', { name: 'See it on this photo' })
      .click();
    await expect(squareControls(page)).toBeVisible();
    const back = squareControls(page).getByRole('button', { name: 'Back to Noise' });
    await expect(back).toBeVisible();
    await back.click();
    await expect(fix(page, 'Noise')).toBeVisible();
    await expect(fix(page, 'Noise').locator('../..').locator('.fix-value')).toBeFocused();
    // The preview is still on when the viewer comes back.
    await showPane(page, 'preview');
    await expect(squareControls(page)).toBeVisible();
    // Opened with the button, it has no row to go back to.
    await previewButton(page).click();
    await previewButton(page).click();
    await expect(squareControls(page)).toBeVisible();
    await expect(squareControls(page).getByRole('button', { name: /^Back to/ })).toHaveCount(0);
  });

  test('the status pill names the file a model needs, and leads to the panel when it is a page of its own', async ({
    page,
  }) => {
    const compactCase = test.info().project.name.endsWith('-1024');
    if (compactCase) await page.setViewportSize({ width: 960, height: 700 });
    await openApp(page, {
      ...patchScenario,
      installed: [QUICK],
      needsFile: [NOISE],
      patch: { missing: 0 },
    });
    await turnOn(page);
    const pill = page.locator('.patch-status-pill[role="status"]');
    await expect(pill).toContainText('Noise needs your model file');
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
    const open = pill.getByRole('button', { name: 'Open Enhance' });
    if (compactCase) {
      await open.click();
      await expect(fix(page, 'Noise')).toBeVisible();
    } else {
      await expect(open).toHaveCount(0);
    }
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
    await expect(squareControls(page)).toHaveCount(0);
    await page.keyboard.press('p');
    await expect(squareControls(page)).toBeVisible();
    // An open tooltip takes the first Esc.
    await page.getByRole('button', { name: 'About Preview', exact: true }).click();
    await expect(page.getByRole('tooltip').filter({ visible: true })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveCount(0);
    await expect(squareControls(page)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(squareControls(page)).toHaveCount(0);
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
    await page.getByRole('button', { name: 'Upscale', exact: true }).click();
    await showPane(page, 'preview');
    await expect(squareControls(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    if (isCompact(page)) {
      await expect(previewButton(page)).toBeDisabled();
      await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
      await expect(previewButton(page)).toHaveAttribute(
        'title',
        'Available when the job finishes.',
      );
    } else {
      await expect(previewButton(page)).toHaveCount(0);
    }
    expect(await setPreferences(page)).toContainEqual({
      name: 'preview_patch_shown',
      value: false,
    });
    await emit(page, 'worker-message', {
      type: 'job_completed',
      data: { job_id: 'job-photo-1', output_path: '/fixture/results/job-photo-1.png' },
    });
    if (isCompact(page)) {
      await expect(previewButton(page)).toBeEnabled();
      await expect(previewButton(page)).toHaveAttribute('aria-pressed', 'false');
    } else {
      // Wide layout moves Preview into More while a finished result is shown (B-6).
      const more = page.getByRole('button', { name: 'More actions' });
      await expect(more).toBeEnabled();
      await more.click();
      await expect(page.getByRole('menuitem', { name: /^Preview\b/ })).toBeVisible();
      await expect(page.getByRole('menuitem', { name: /^Preview on\b/ })).toHaveCount(0);
      await page.keyboard.press('Escape');
    }
    // It does not come back by itself: no controls, no frame, and no new request.
    await page.waitForTimeout(900);
    await expect(squareControls(page)).toHaveCount(0);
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
      installed: [
        ...(ready.installed ?? []),
        QUICK,
        'fbcnn_color',
        'ddcolor_modelscope',
        'span_photo_x4',
      ],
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
    // While a result is shown, Preview lives in the status bar's More menu (B-6).
    const more = page.getByRole('button', { name: 'More actions' });
    await expect(more).toBeEnabled();
    await page.waitForTimeout(500);
    expect(await requests(page)).toHaveLength(0);

    // Opening Preview from More shows the square on Original and disables the floating view pill.
    await more.click();
    await page.getByRole('menuitem', { name: /^Preview\b/ }).click();
    await expect(squareControls(page)).toBeVisible();
    await expect(frame(page)).toBeVisible();
    await expect(stepChips).toHaveCount(0);
    await expect(views.getByRole('radio', { name: 'Split' })).toBeDisabled();
    await expect(page.getByRole('slider', { name: 'Before and after comparison' })).toHaveCount(0);
    await expect.poll(async () => (await requests(page)).length).toBe(1);

    // Esc: gone, with the result's own controls back.
    await page.locator('.canvas-well').hover();
    await page.keyboard.press('Escape');
    await expect(squareControls(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
    await expect(stepChips).toBeVisible();
    await expect(views).toBeVisible();
  });

  test('a request the host refuses shows as failed and Retry asks once more', async ({ page }) => {
    await openApp(page, { ...patchScenario, patch: { reject: 'That file has moved.' } });
    await turnOn(page);
    const state = page.locator('.patch-status-pill.error[role="alert"]');
    await expect(state).toContainText('That file has moved.');
    await expect(frame(page).locator('img')).toHaveCount(0);
    const before = (await hostCalls(page, 'request_patch_preview')).length;
    await state.getByRole('button', { name: 'Retry' }).click();
    await expect
      .poll(async () => (await hostCalls(page, 'request_patch_preview')).length)
      .toBeGreaterThan(before);
  });

  test('a video has no Preview on photo button and asks for nothing at start, with a working player', async ({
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
    await expect(page.getByRole('button', { name: 'Preview on photo', exact: true })).toHaveCount(
      0,
    );
    await page.waitForTimeout(700);
    await expect(squareControls(page)).toHaveCount(0);
    await expect(frame(page)).toHaveCount(0);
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
  test('Low light with a missing model shows Download 8 MB, then preview', async ({ page }) => {
    await openApp(page, {
      ...dim,
      settings: { ...dim.settings, output_scale: 4, step_stages: [lowStage(0.5)] },
      concurrentDownloads: true,
    });
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveText('Download 8 MB, then preview');
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
  });

  test('the patch follows the strength slider', async ({ page }) => {
    await openApp(page, {
      ...dim,
      installed: [...(dim.installed ?? []), HVI],
      settings: { ...dim.settings, output_scale: 4, step_stages: [lowStage(0.5)] },
    });
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    const first = await frame(page).locator('img').getAttribute('src');
    const before = (await hostCalls(page, 'save_settings')).length;
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await expandTray(fix(page, 'Low light'));
    const slider = page
      .getByRole('group', { name: 'Low light options' })
      .getByRole('slider', { name: 'Strength' });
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
    // Nothing is saved while it moves; the live patch updates while the popover stays open.
    expect((await hostCalls(page, 'save_settings')).length).toBe(before);
    await expect(frame(page).locator('img')).not.toHaveAttribute('src', first!);
    await showPane(page, 'preview');
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
  });

  /** The patch on, finished, and the Low light inline tray open with its slider. */
  async function lowLightReady(page: Page, delayMs: number) {
    await openApp(page, {
      ...dim,
      installed: [...(dim.installed ?? []), HVI],
      settings: { ...dim.settings, output_scale: 4, step_stages: [lowStage(0.5)] },
      patch: { delayMs },
    });
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await expandTray(fix(page, 'Low light'));
    return page
      .getByRole('group', { name: 'Low light options' })
      .getByRole('slider', { name: 'Strength' });
  }

  test('the Low light preview keeps its picture while dragging', async ({ page }) => {
    const slider = await lowLightReady(page, 600);
    let previous = '';
    for (const value of ['60', '70']) {
      await slider.evaluate((input: HTMLInputElement, next) => {
        input.value = next;
        input.dispatchEvent(new Event('input', { bubbles: true }));
      }, value);
      // While the new strength is mixed, the picture of the last one stays on the patch.
      await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(1);
      await expect(frame(page).locator('img')).toHaveCount(1);
      const shown = (await frame(page).locator('img').getAttribute('src')) ?? '';
      expect(shown).not.toBe('');
      if (previous) expect(shown).toBe(previous);
      await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(0);
      await expect(frame(page).locator('img')).not.toHaveAttribute('src', shown);
      previous = (await frame(page).locator('img').getAttribute('src')) ?? '';
    }
  });

  test('a drag back to the start value lets the later steps run again', async ({ page }) => {
    const slider = await lowLightReady(page, 0);
    await slider.scrollIntoViewIfNeeded();
    const sliderBox = await slider.boundingBox();
    if (!sliderBox) throw new Error('missing slider');
    const y = sliderBox.y + sliderBox.height / 2;
    const before = (await hostCalls(page, 'save_settings')).length;
    await page.mouse.move(sliderBox.x + sliderBox.width * 0.45, y);
    await page.mouse.down();
    await page.mouse.move(sliderBox.x + sliderBox.width * 0.85, y, { steps: 4 });
    await expect(slider).not.toHaveValue('50');
    await expect
      .poll(async () => (await requests(page)).filter((r) => r.stageLimit === 1).length)
      .toBeGreaterThan(0);
    // Back to where it started, found pixel by pixel: the browser fires no change there.
    for (let x = sliderBox.x + sliderBox.width * 0.85; x > sliderBox.x; x -= 2) {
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
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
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
  test('waits for Update preview with the measured time, then runs and shows the result', async ({
    page,
  }) => {
    await openApp(page, {
      ...glassPatch,
      installed: [...(glass.installed ?? []), WINDOWSEAT],
      settings: { ...glassPatch.settings, step_stages: [] },
      patch: { reflectionSeconds: 14 },
    });
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await fix(page, 'Reflections').check();
    await showPane(page, 'preview');
    const update = page
      .getByRole('group', { name: 'Preview update' })
      .getByRole('button', { name: /^Update preview/ });
    await expect(update).toHaveText('Update preview (~14s)');
    await expect(frame(page)).toHaveClass(/dashed/);
    expect((await requests(page)).at(-1)!.force).toBe(false);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(update).toHaveCount(0);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('says no time before one is measured', async ({ page }) => {
    await openApp(page, {
      ...glassPatch,
      installed: [...(glass.installed ?? []), WINDOWSEAT],
      settings: { ...glassPatch.settings, step_stages: [] },
    });
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await fix(page, 'Reflections').check();
    await showPane(page, 'preview');
    await expect(
      page
        .getByRole('group', { name: 'Preview update' })
        .getByRole('button', { name: /^Update preview/ }),
    ).toHaveText('Update preview');
    await expect(frame(page)).toHaveClass(/dashed/);
  });

  test('a missing size offers Download 10.2 GB, then preview and downloads on click', async ({
    page,
  }) => {
    await openApp(page, { ...glassPatch, concurrentDownloads: true });
    await showPane(page, 'preview');
    const btn = previewButton(page);
    await expect(btn).toHaveText('Download 10.2 GB, then preview');
    await btn.click();
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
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
    await page
      .getByRole('region', { name: 'Upscale' })
      .getByRole('button', { name: /^Upscale model,/ })
      .click();
    await page
      .getByRole('group', { name: 'Upscale model options' })
      .getByRole('button', { name: /^All \d+ models…$/ })
      .click();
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
    const sides = squareControls(page)
      .getByRole('group', { name: 'Compare models' })
      .getByRole('button');
    await expect(sides.nth(1)).toHaveText(/^B\s*Kandinsky ImageSR/);
  });

  test('an untimed model waits for Update preview, then runs and shows a picture', async ({
    page,
  }) => {
    await openApp(page, {
      ...kandinskyPatch,
      installed: [...kandinskyPatch.installed, QUICK],
      settings: { ...ready.settings },
    });
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await page
      .getByRole('radiogroup', { name: 'Method' })
      .getByRole('radio', { name: 'Redraw' })
      .click();
    await showPane(page, 'preview');
    const update = page
      .getByRole('group', { name: 'Preview update' })
      .getByRole('button', { name: /^Update preview/ });
    // No time until this computer has timed the model: it would load 4 to 8 GB by itself.
    await expect(update).toHaveText('Update preview');
    await expect(frame(page)).toHaveClass(/dashed/);
    expect((await requests(page)).at(-1)!.force).toBe(false);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('a new creativity makes the patch wait again, now with the measured time', async ({
    page,
  }) => {
    await openApp(page, kandinskyPatch);
    await turnOn(page);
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
    await expect(
      page
        .getByRole('group', { name: 'Preview update' })
        .getByRole('button', { name: /^Update preview/ }),
    ).toHaveText(/^Update preview \(~\d+s\)$/);
  });

  test('a missing model offers Download 4.4 GB, then preview', async ({ page }) => {
    await openApp(page, { ...kandinsky, concurrentDownloads: true });
    await showPane(page, 'preview');
    await expect(previewButton(page)).toHaveText('Download 4.4 GB, then preview');
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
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
  test('with patch_remove the preview runs, also in a comparison', async ({ page }) => {
    await openApp(page, { ...removePatch, patch: { delayMs: 250, removeWindows: 5 } });
    await turnOn(page);
    await expect(page.getByRole('status', { name: 'Previewing' })).toBeVisible();
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveCount(1);

    await openNoiseCompareB(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page).locator('img')).toHaveCount(1);
  });

  test('a fill that waits offers Update preview', async ({ page }) => {
    await openApp(page, {
      ...removePatch,
      settings: { ...removePatch.settings, step_stages: [] },
      patch: { removeSeconds: 20 },
    });
    await turnOn(page);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await fix(page, 'Remove objects').check();
    await showPane(page, 'preview');
    const update = page
      .getByRole('group', { name: 'Preview update' })
      .getByRole('button', { name: /^Update preview/ });
    await expect(update).toHaveText('Update preview (~20s)');
    await expect(frame(page)).toHaveClass(/dashed/);
    expect((await requests(page)).at(-1)!.force).toBe(false);
    await update.click();
    await expect.poll(async () => (await requests(page)).at(-1)!.force).toBe(true);
    await expect(update).toHaveCount(0);
    await expect(toggleSwitch(page)).toHaveAttribute('aria-checked', 'true');
    await expect(frame(page)).not.toHaveClass(/dashed/);
  });
});

test.describe('preview square U4 and 1024 px pill', () => {
  test('opening the square never zooms in and paints the source crop in under 100 ms', async ({
    page,
  }) => {
    await openApp(page, { ...patchScenario, patch: { delayMs: 1200 } });
    await showPane(page, 'preview');
    const zoomText = () => page.locator('.preview-pane .zoom-readout').first().textContent();
    await page.locator('.canvas-well').hover();
    expect(await zoomText()).toBe('100%');

    // Measure browser click-to-paint latency from clicking Preview until the framed source crop paints.
    const paintPromise = previewButton(page).evaluate(
      (btn) =>
        new Promise<number>((resolve) => {
          let clickedAt = 0;
          const waitPaint = () => {
            const frameEl = document.querySelector('[data-testid="patch-frame"]');
            const outlineEl = document.querySelector('.patch-frame-outline');
            if (frameEl && outlineEl) {
              // Sample after this frame renders without waiting for a second display interval.
              setTimeout(() => resolve(performance.now() - clickedAt), 0);
            } else {
              requestAnimationFrame(waitPaint);
            }
          };
          btn.addEventListener(
            'click',
            () => {
              clickedAt = performance.now();
              requestAnimationFrame(waitPaint);
            },
            { once: true, capture: true },
          );
        }),
    );
    await previewButton(page).click();
    const paintMs = await paintPromise;
    await expect(frame(page)).toBeVisible();
    await expect(page.locator('.patch-frame-outline')).toBeVisible();

    // Source crop paints first well under 100 ms, before the delayed 1200 ms host result.
    expect(paintMs).toBeLessThan(100);
    await expect(frame(page).locator('img')).toHaveCount(0);
    // Opening the square never zooms in (stays at 100 %, never jumps to 226 %).
    await page.locator('.canvas-well').hover();
    expect(await zoomText()).toBe('100%');
  });

  test('@visual preview-pill-1024', async ({ page }) => {
    test.skip(!test.info().project.name.endsWith('-1024'), '1024 px pill visual');
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    await dismissBanner(page);
    await expandTray(fix(page, 'Noise'));
    await page
      .getByRole('group', { name: 'Noise options' })
      .getByRole('button', { name: 'See it on this photo' })
      .click();
    const controls = squareControls(page);
    await expect(controls).toBeVisible();
    await expect(frame(page)).not.toHaveClass(/dashed/);
    await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(0);
    await page.mouse.move(0, 0);
    await page.evaluate(() => document.fonts.ready);
    await expect(controls).toHaveScreenshot('preview-pill-1024.png');
  });
});
