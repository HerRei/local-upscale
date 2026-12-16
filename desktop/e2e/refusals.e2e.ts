import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { answer, hostCalls, refuse } from './fake-host';
import { webpTooBig, withOutputs } from './fixtures';

// The host refuses a command (an unsupported file, a queue that just became busy). The
// window says so in a dialog instead of doing nothing.
test.describe('a refused host call', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, { ...withOutputs, photos: 3 });
    await showPane(page, 'media');
  });

  test('Add files… names the problem', async ({ page }) => {
    await answer(page, 'choose_media_files', ['/fixture/photo.heic']);
    await refuse(page, 'add_media', 'unsupported media file type');
    await page.getByRole('button', { name: 'Add files…' }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not add files');
    await expect(page.getByRole('dialog')).toContainText('unsupported media file type');
  });

  test('Add folder… names the problem', async ({ page }) => {
    await answer(page, 'choose_media_folder', '/fixture/folder');
    await refuse(page, 'add_folder', 'Permission denied (os error 13)');
    await page.getByRole('button', { name: 'Add folder…' }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not add the folder');
    await expect(page.getByRole('dialog')).toContainText('Permission denied');
  });

  test('clicking an item names the problem', async ({ page }) => {
    await refuse(page, 'select_media', 'media item not found');
    await page.getByRole('button', { name: /^Alpine lake 3\.jpg/ }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not select the item');
  });

  test('Remove names the problem and keeps the item', async ({ page }) => {
    await refuse(page, 'remove_media', 'wait for the current queue to finish');
    await page.getByRole('button', { name: 'Remove Alpine lake 3.jpg' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('Could not remove the item');
    await dialog.getByRole('button', { name: 'OK', exact: true }).click();
    await expect(page.getByRole('button', { name: /^Alpine lake 3\.jpg/ })).toBeVisible();
  });
});

test.describe('an engine the host gave up on', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, { engineGivenUp: true });
    await expect(page.locator('footer.status-bar')).toContainText('Try again, or restart LocalSR.');
  });

  test('Try again starts the engine and the button goes away', async ({ page }) => {
    const bar = page.locator('footer.status-bar');
    await bar.getByRole('button', { name: 'Try again' }).click();
    await expect(bar).toContainText('Starting engine');
    await expect(bar.getByRole('button', { name: 'Try again' })).toHaveCount(0);
  });

  test('a refusal is shown in a dialog', async ({ page }) => {
    await refuse(page, 'retry_engine', 'the inference engine is not waiting to be tried again');
    await page.getByRole('button', { name: 'Try again' }).click();
    await expect(page.getByRole('dialog')).toContainText('Could not restart the engine');
    await expect(page.getByRole('dialog')).toContainText('not waiting to be tried again');
  });
});

// A size the output format cannot store is refused where it is typed, before the host is asked.
test.describe('a size the output format cannot store', () => {
  const limit = 'A WebP image holds at most 16383 pixels on a side.';

  test('is refused in the Custom popover and never reaches the host', async ({ page }) => {
    await openApp(page, webpTooBig);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('radio', { name: 'Custom' }).click();
    const field = page.getByRole('textbox', { name: 'Long edge' });
    await field.fill('20000');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('status').filter({ hasText: limit })).toHaveText(
      `${limit} Choose a smaller size or another format.`,
    );
    await expect(field).toHaveAttribute('aria-invalid', 'true');
    await expect(field).toHaveValue('20000');
    const saved = await hostCalls(page, 'save_settings');
    expect(
      saved.some(
        (call) =>
          (call.args as { settings: { target_size?: { pixels?: number } } }).settings.target_size
            ?.pixels === 20_000,
      ),
    ).toBe(false);
    // The first press wrote what the format can store, and a number it can store is taken.
    await field.fill('16000');
    await page.keyboard.press('Enter');
    await expect(field).not.toHaveAttribute('aria-invalid', 'true');
  });

  test('a factor that makes the photo too large says so in the foot and refuses to start', async ({
    page,
  }) => {
    await openApp(page, webpTooBig);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const start = page.locator('.status-actions button.primary.start');
    await expect(page.locator('.panel-foot .inline-warning')).toHaveText(
      '4× makes this photo 24000 px wide. A WebP image holds at most 16383 pixels on a side.',
    );
    await expect(start).toBeDisabled();
    await expect(start).toHaveAttribute(
      'title',
      'A WebP image holds at most 16383 pixels on a side, and this one would be 24000 × 16000 px. Choose a smaller size or another format.',
    );
    await page.getByRole('radio', { name: '2×' }).click();
    await expect(page.locator('.panel-foot .inline-warning')).toHaveCount(0);
    await expect(start).toBeEnabled();
  });

  test('the Format list disables WebP and reads its limit', async ({ page }) => {
    await openApp(page, {
      ...webpTooBig,
      settings: { ...webpTooBig.settings, output_format: 'png' },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-output').click();
    const webp = page.locator('#format option[value="webp"]');
    await expect(webp).toHaveText('WebP · up to 16383 px');
    await expect(webp).toBeDisabled();
    await expect(page.locator('#format option[value="jpg"]')).toBeEnabled();
  });
});

test.describe('generative size limit', () => {
  const baseFeatures = [
    ...(withOutputs.features ?? []),
    'image_remove_objects',
    'image_remove_objects_model',
    'image_remove_objects_generative',
    'image_repair',
    'stage_params_and_masks',
  ];

  test('generative size limit', async ({ page }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      photos: 1,
      features: baseFeatures,
      installed: ['localsr_quick_x4_v1', 'migan'],
      removeGenerativeInstalled: true,
      removeMarks: { 1: [{ mode: 'paint', size: 200, points: [400, 400, 900, 800] }] },
      removeGenerative: { 1: { share: 0.231, limit: 0.159 } },
      settings: {
        ...withOutputs.settings,
        task: 'upscale',
        output_scale: 2,
        step_stages: [{ step: 'remove', params: { remove_method: 'generative' } }],
      },
    });
    await showPane(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();

    const expectedTitle =
      'One painted object covers 24 % of the photo. Generative fills up to 15 %; above that it tends to invent something new. Paint less, or use MI-GAN.';
    const footWarning = page.locator('.panel-foot .inline-warning').filter({
      hasText: 'Remove objects: the painted area is too large for Generative.',
    });
    await expect(footWarning).toBeVisible();
    const useMigan = footWarning.getByRole('button', { name: 'Use MI-GAN' });
    await expect(useMigan).toBeVisible();

    const start = page.locator('.status-actions button.primary.start');
    await expect(start).toBeDisabled();
    await expect(start).toHaveAttribute('title', expectedTitle);

    // Open the Remove paint bar to verify the Fill option and its `?` help text.
    await page.locator('.fix-value[data-paints="remove"]').click();
    await showPane(page, 'preview');
    const bar = page.getByRole('toolbar', { name: 'Remove objects' });
    await expect(bar).toBeVisible();
    const generativeOption = bar.locator('select.paint-fill option[value="generative"]');
    await expect(generativeOption).toHaveText('Generative · area too large');
    await expect(generativeOption).toHaveAttribute('title', expectedTitle);
    await expect(bar.locator('#help-remove-objects')).toContainText(
      'Generative is for small objects: up to 15 % of the photo each.',
    );

    // Clicking Use MI-GAN switches the method and enables Start.
    await showPane(page, 'enhance');
    await useMigan.click();
    await expect(footWarning).toHaveCount(0);
    await expect(start).toBeEnabled();
  });
});

test('WebP 4× of a 24 MP photo in a batch of three: two run, one is skipped with its reason', async ({
  page,
}) => {
  const reason = 'A WebP image holds at most 16383 pixels on a side.';
  await openApp(page, {
    ...webpTooBig,
    photos: 3,
    sizes: {
      1: { width: 1000, height: 1000 },
      2: { width: 1000, height: 1000 },
      3: { width: 6000, height: 4000 },
    },
    startRuns: true,
    settings: {
      ...webpTooBig.settings,
      task: 'upscale',
      output_scale: 4,
      output_format: 'webp',
      target_size: null,
    },
  });
  await showPane(page, 'enhance');
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();

  const allBtn = page.getByRole('button', { name: 'Upscale all 3' });
  await expect(allBtn).toBeEnabled();
  await expect(allBtn).toHaveAttribute('title', new RegExp(`1 photo is skipped: ${reason.replace('.', '\\.')}`));

  await allBtn.click();
  await expect(page.locator('.status-bar .status-detail')).toContainText(
    `1 photo is skipped: ${reason}`,
  );
  await showPane(page, 'media');
  const skippedState = page.locator('.media-row').nth(2).locator('.queue-state.skipped');
  await expect(skippedState).toHaveText('Skipped');
  await expect(skippedState).toHaveAttribute('title', reason);
  // The other two photos were started (not skipped).
  await expect(page.locator('.media-row').nth(0).locator('.queue-state.skipped')).toHaveCount(0);
  await expect(page.locator('.media-row').nth(1).locator('.queue-state.skipped')).toHaveCount(0);
});
