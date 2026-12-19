import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { answer, hostCalls, refuse } from './fake-host';
import { ready, webpTooBig, withOutputs } from './fixtures';

// The host refuses a command (an unsupported file, a queue that just became busy). The
// window says so in a Level 2 status-bar alert with Details on demand instead of an OK-only modal.
test.describe('a refused host call', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, { ...withOutputs, photos: 3 });
    await showPane(page, 'media');
  });

  test('Add files… names the problem', async ({ page }) => {
    await answer(page, 'choose_media_files', ['/fixture/photo.heic']);
    await refuse(page, 'add_media', 'unsupported media file type');
    await page.getByRole('button', { name: 'Add files…' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    const bar = page.locator('.status-bar');
    const alert = bar.getByRole('alert');
    await expect(alert).toContainText('Could not add files');
    await expect(alert).toContainText('unsupported media file type');
    await bar.getByRole('button', { name: 'Details', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Could not add files' });
    await expect(dialog).toContainText('unsupported media file type');
    await expect(dialog.getByRole('button', { name: 'Copy details' })).toBeVisible();
    await dialog.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(dialog).toHaveCount(0);
  });

  test('Add folder… names the problem', async ({ page }) => {
    await answer(page, 'choose_media_folder', '/fixture/folder');
    await refuse(page, 'add_folder', 'Permission denied (os error 13)');
    await page.getByRole('button', { name: 'Add folder…' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    const alert = page.locator('.status-bar').getByRole('alert');
    await expect(alert).toContainText('Could not add the folder');
    await expect(alert).toContainText('Permission denied');
  });

  test('clicking an item names the problem', async ({ page }) => {
    await refuse(page, 'select_media', 'media item not found');
    await page.getByRole('button', { name: /^Alpine lake 3\.jpg/ }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('.status-bar').getByRole('alert')).toContainText(
      'Could not select the item',
    );
  });

  test('Remove names the problem and keeps the item', async ({ page }) => {
    await refuse(page, 'remove_media', 'wait for the current queue to finish');
    await page.getByRole('button', { name: 'Remove Alpine lake 3.jpg' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('.status-bar').getByRole('alert')).toContainText(
      'Could not remove the item',
    );
    await expect(page.getByRole('button', { name: /^Alpine lake 3\.jpg/ })).toBeVisible();
  });
});

test.describe('an engine the host gave up on', () => {
  test.beforeEach(async ({ page }) => {
    await openApp(page, { engineGivenUp: true });
    await expect(page.locator('.status-bar')).toContainText('Try again, or restart LocalSR.');
  });

  test('Try again starts the engine and the button goes away', async ({ page }) => {
    const bar = page.locator('.status-bar');
    await bar.getByRole('button', { name: 'Try again' }).click();
    await expect(bar).toContainText('Starting engine');
    await expect(bar.getByRole('button', { name: 'Try again' })).toHaveCount(0);
  });

  test('a refusal is shown in the status bar with Details on demand', async ({ page }) => {
    await refuse(page, 'retry_engine', 'the inference engine is not waiting to be tried again');
    await page.getByRole('button', { name: 'Try again' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    const bar = page.locator('.status-bar');
    const alert = bar.getByRole('alert');
    await expect(alert).toContainText('Could not restart the engine');
    await expect(alert).toContainText('not waiting to be tried again');
    await bar.getByRole('button', { name: 'Details', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Could not restart the engine' });
    await expect(dialog).toContainText('not waiting to be tried again');
    await expect(dialog.getByRole('button', { name: 'Copy details' })).toBeVisible();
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
  await expect(allBtn).toHaveAttribute(
    'title',
    new RegExp(`1 photo is skipped: ${reason.replace('.', '\\.')}`),
  );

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

test.describe('inline errors, row badges, and single-file retry fixes (G-2, G-3b, G-8, R2-7)', () => {
  test('viewer image box is identical with and without an inline error overlay', async ({
    page,
  }) => {
    const sentence =
      'This DNG has 200 megapixels, which is more than Compare shows at full size (179).';
    await openApp(page, { ...withOutputs, worker: 'ready', pairs: true });
    await showPane(page, 'preview');

    const stage = page.locator('.image-stage');
    await expect(stage).toBeVisible();
    const beforeBox = await stage.boundingBox();
    expect(beforeBox).not.toBeNull();

    await refuse(page, 'request_image_comparison', sentence);
    await showPane(page, 'media');
    await page.getByRole('button', { name: /^Alpine lake 2\.jpg/ }).click();
    await page.getByRole('button', { name: /^Alpine lake 1\.jpg/ }).click();
    await showPane(page, 'preview');

    const inlineErr = page.locator('.comparison-error.inline-message');
    await expect(inlineErr).toBeVisible();
    await expect(inlineErr).toHaveAttribute('role', 'alert');
    await expect(inlineErr).toContainText(sentence);
    await expect(inlineErr.getByRole('button', { name: 'Copy details' })).toBeVisible();

    const afterBox = await stage.boundingBox();
    expect(afterBox).toEqual(beforeBox);
  });

  test('Try again with Safe memory and Upscale at 2× rerun only the failed file', async ({
    page,
  }) => {
    const oomScenario = {
      ...withOutputs,
      worker: 'ready' as const,
      photos: 2,
      outputs: undefined,
      settings: {
        ...withOutputs.settings,
        task: 'upscale' as const,
        output_scale: 4,
        safe_memory: false,
      },
      failedJobs: [
        {
          media: 1,
          id: 'job-oom-1',
          kind: 'upscale' as const,
          scale: 4,
          error: 'CUDA out of memory while upscaling at 4×.',
        },
      ],
    };

    // 1. Safe memory fix button
    await openApp(page, oomScenario);
    await showPane(page, 'enhance');
    const failureAlert = page.getByRole('alert', { name: 'Last error' });
    await expect(failureAlert).toBeVisible();
    const safeMemBtn = failureAlert.getByRole('button', { name: 'Try again with Safe memory' });
    const scale2xBtn = failureAlert.getByRole('button', { name: 'Upscale at 2×' });
    await expect(safeMemBtn).toBeVisible();
    await expect(scale2xBtn).toBeVisible();

    await safeMemBtn.click();
    await expect.poll(async () => (await hostCalls(page, 'retry_job_with')).length).toBe(1);
    const safeCalls = await hostCalls(page, 'retry_job_with');
    expect(safeCalls[0].args).toEqual({
      jobId: 'job-oom-1',
      options: { safe_memory: true },
    });
    const savedAfterSafe = await hostCalls(page, 'save_settings');
    expect(
      savedAfterSafe.some(
        (call) => (call.args as { settings?: { safe_memory?: boolean } }).settings?.safe_memory,
      ),
    ).toBe(false);

    // 2. Upscale at 2× fix button
    await openApp(page, oomScenario);
    await showPane(page, 'enhance');
    const failureAlert2 = page.getByRole('alert', { name: 'Last error' });
    await failureAlert2.getByRole('button', { name: 'Upscale at 2×' }).click();
    await expect.poll(async () => (await hostCalls(page, 'retry_job_with')).length).toBe(1);
    const scaleCalls = await hostCalls(page, 'retry_job_with');
    expect(scaleCalls[0].args).toEqual({
      jobId: 'job-oom-1',
      options: { scale: 2 },
    });
    const savedAfter2x = await hostCalls(page, 'save_settings');
    expect(
      savedAfter2x.some(
        (call) =>
          (call.args as { settings?: { output_scale?: number } }).settings?.output_scale === 2,
      ),
    ).toBe(false);
  });

  test('failed queue rows show icon + Failed badge and Try again only for the three retryable codes', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      photos: 5,
      outputs: undefined,
      failedJobs: [
        {
          media: 1,
          id: 'job-src',
          error: 'Source changed',
          error_code: 'source_changed',
        },
        {
          media: 2,
          id: 'job-path',
          error: 'Path not allowed',
          error_code: 'path_not_allowed',
        },
        {
          media: 3,
          id: 'job-cannot',
          error: 'Cannot run',
          error_code: 'cannot_run',
        },
        {
          media: 4,
          id: 'job-model',
          error: 'Model missing',
          error_code: 'model_missing',
        },
        {
          media: 5,
          id: 'job-folder',
          error: 'Folder not writable',
          error_code: 'folder_not_writable',
        },
      ],
    });
    await showPane(page, 'media');
    const rows = page.locator('.media-row');

    // Every failed row has compact icon + Failed badge with full plain reason in title.
    for (let i = 0; i < 5; i += 1) {
      const badge = rows.nth(i).locator('.queue-state.failed');
      await expect(badge).toHaveText('Failed');
      await expect(badge.locator('svg')).toHaveCount(1);
      await expect(badge).toHaveAttribute('title', /.+/);
    }

    // Three retryable codes show Try again; non-retryable codes stay plain.
    for (const idx of [0, 1, 2]) {
      await expect(rows.nth(idx).getByRole('button', { name: 'Try again' })).toBeVisible();
    }
    for (const idx of [3, 4]) {
      await expect(rows.nth(idx).getByRole('button', { name: 'Try again' })).toHaveCount(0);
    }

    // Clicking Try again on row 1 retries only that single job.
    await rows.nth(0).getByRole('button', { name: 'Try again' }).click();
    await expect.poll(async () => (await hostCalls(page, 'retry_job')).length).toBe(1);
    expect((await hostCalls(page, 'retry_job'))[0].args).toEqual({ jobId: 'job-src' });
  });
});

// GUI round 2, #26: an unreadable file says one thing, in the viewer and in the panel foot,
// and the Upscale heading shows no size for it.
test('an unreadable file with a coded failure says the same sentence everywhere', async ({
  page,
}) => {
  await openApp(page, {
    ...ready,
    unreadable: { name: 'corrupt_scan.tif', error: 'Could not decode TIFF header.' },
    probeErrorCode: 'video_as_image',
  });
  const sentence =
    "corrupt_scan.tif is a video with a picture's ending. Rename it to .mp4 or .mov and add it again.";
  await showPane(page, 'preview');
  await expect(page.locator('.preview-error')).toContainText(sentence);
  await showPane(page, 'enhance');
  await expect(page.locator('.panel-foot')).toContainText(sentence);
  await expect(page.locator('body')).not.toContainText('Could not decode TIFF header.');
  await expect(
    page.getByRole('region', { name: 'Upscale' }).locator('.panel-head-value'),
  ).toHaveCount(0);
});
