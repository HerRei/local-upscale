import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls } from './fake-host';
import { noisyClip, ntsc, sequence, tape } from './fixtures';

const fix = (page: Page, name: string) =>
  page
    .getByRole('group', { name: 'Clean up & detail' })
    .getByRole('checkbox', { name, exact: true });

test('video Same size, Fix rows and video recipes', async ({ page }) => {
  await openApp(page, {
    photos: 0,
    video: true,
    worker: 'ready',
    features: ['image_multi_fix', 'video_interpolation'],
    installed: [
      'localsr_quick_x4_v1',
      'denoise_realplksr_1x',
      'scunet_color_real_psnr',
      'fbcnn_color',
      'nafnet_gopro_deblur',
    ],
    settings: {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'localsr_quick_x4_v1',
      output_scale: 4,
    },
    recipes: [
      {
        id: 'saved-video-restore',
        name: 'Saved Video Clean',
        task: 'video',
        video_task: 'denoise',
        quality: 'custom',
        model_id: 'scunet_color_real_psnr',
        video_model_id: 'frame_by_frame',
        output_scale: 1,
        tile_size: 256,
        halo: 16,
        precision: 'fp32',
        safe_memory: true,
        fixes: ['jpeg', 'noise'],
        stages: [
          { kind: 'deblock', model_id: 'fbcnn_color', fix: 'jpeg' },
          { kind: 'restore', model_id: 'scunet_color_real_psnr', fix: 'noise' },
        ],
      },
    ],
  });
  await showPane(page, 'enhance');

  // Switching a video to Same size leaves Fix rows unticked; tick Noise and Compression.
  await page.getByRole('radio', { name: 'Same size' }).click();
  await expect(fix(page, 'Noise')).not.toBeChecked();
  await fix(page, 'Noise').click();
  await fix(page, 'Compression').click();
  await page.locator('.foot-plan').click();
  const stages = page.getByRole('list', { name: 'Stages' });
  await expect(stages.getByRole('listitem')).toHaveCount(2);
  await expect(stages).toContainText('FBCNN');
  await page.keyboard.press('Escape');

  // Inline Advanced disclosure is gone for video, and Output scale is not offered.
  await expect(page.getByRole('button', { name: 'Advanced', exact: true })).toHaveCount(0);
  await expect(page.getByLabel('Output scale', { exact: true })).toHaveCount(0);

  // Save a video Same size recipe and check what is sent to the host.
  await page.getByRole('button', { name: 'Recipes' }).click();
  await page
    .getByRole('group', { name: 'Recipes' })
    .getByRole('button', { name: 'Save current as recipe…' })
    .click();
  await page.getByRole('textbox', { name: 'Recipe name' }).fill('Video Clean');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(async () => (await hostCalls(page, 'save_recipe')).length).toBe(1);
  const { recipe: savedRecipe } = (await hostCalls(page, 'save_recipe'))[0].args as {
    recipe: {
      name: string;
      task: string;
      video_task: string;
      output_scale: number;
      fixes: string[];
      stages: { kind: string; fix?: string }[];
    };
  };
  expect(savedRecipe.name).toBe('Video Clean');
  expect(savedRecipe.task).toBe('video');
  expect(savedRecipe.video_task).toBe('denoise');
  expect(savedRecipe.output_scale).toBe(1);
  expect([...savedRecipe.fixes].sort()).toEqual(['jpeg', 'noise']);
  expect(savedRecipe.stages.map((s) => s.fix).sort()).toEqual(['jpeg', 'noise']);

  await page.getByRole('button', { name: 'Start selected video' }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  const { input: restoreCall } = (await hostCalls(page, 'start_jobs'))[0].args as {
    input: {
      task: string;
      video_task: string;
      fix_stages: { fix: string; model_id: string }[];
    };
  };
  expect(restoreCall.task).toBe('video');
  expect(restoreCall.video_task).toBe('denoise');
  expect(restoreCall.fix_stages.map((s) => s.fix).sort()).toEqual(['jpeg', 'noise']);

  // Switch back to 4× via Size; add Blur under Fix and start.
  await showPane(page, 'enhance');
  await page.getByRole('radio', { name: '4×' }).click();
  await fix(page, 'Blur').click();
  await page.locator('.foot-plan').click();
  await expect(stages).toContainText('LocalSR Photo S');
  await page.keyboard.press('Escape');

  await page.getByRole('button', { name: 'Start selected video' }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(2);
  const { input: upscaleCall } = (await hostCalls(page, 'start_jobs'))[1].args as {
    input: {
      task: string;
      video_task: string;
      output_scale: number;
      fix_stages: { fix: string; model_id: string }[];
    };
  };
  expect(upscaleCall.task).toBe('video');
  expect(upscaleCall.video_task).toBe('upscale');
  expect(upscaleCall.output_scale).toBeGreaterThanOrEqual(2);
  expect(upscaleCall.fix_stages.map((s) => s.fix)).toContain('blur');

  // Re-apply saved video Same size recipe and confirm it switches back to Same size.
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Recipes' }).click();
  await page.getByRole('button', { name: /^Saved Video Clean/ }).click();
  await expect(page.getByRole('radio', { name: 'Same size' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
});

test('video Same size with nothing picked disables Start until a fix or video option is on', async ({
  page,
}) => {
  await openApp(page, {
    photos: 0,
    video: true,
    worker: 'ready',
    features: ['image_multi_fix', 'video_interpolation'],
    installed: ['localsr_quick_x4_v1', 'scunet_color_real_psnr', 'nafnet_gopro_deblur'],
    settings: {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'localsr_quick_x4_v1',
      output_scale: 4,
    },
  });
  await showPane(page, 'enhance');
  await page.getByRole('radio', { name: 'Same size' }).click();
  const noise = fix(page, 'Noise');
  await expect(noise).not.toBeChecked();
  await expect(page.getByText(/Nothing to run\. Pick what to fix/).first()).toBeVisible();
  await expect(page.getByRole('button', { name: 'Start selected video' })).toBeDisabled();

  await fix(page, 'Blur').click();
  await expect(page.getByText(/Nothing to run\. Pick what to fix/)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Start selected video' })).toBeEnabled();
});

test('Temporal denoise: ticking stores 75, fills the plan and the inline tray fits inside the window', async ({
  page,
}) => {
  await openApp(page, noisyClip);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const group = page.getByRole('group', { name: 'Clean up & detail' });
  await expect(group.getByRole('button', { name: /^More fixes/ })).toHaveCount(0);
  const row = group.getByRole('checkbox', { name: 'Temporal denoise' });
  await expect(row).toBeVisible();
  await row.check();
  const value = row.locator('../..').locator('.fix-value');
  await expect(value).toHaveText('75%');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /Temporal denoise/);
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(saved.settings.step_stages).toEqual([
    { step: 'temporal_denoise', params: { strength: 75 } },
  ]);
  // It can be ticked together with Noise; re-open Temporal denoise's inline tray.
  await fix(page, 'Noise').check();
  await expect(row).toBeChecked();
  await value.click();
  const tray = group.getByRole('group', { name: 'Temporal denoise options' });
  await expect(tray).toBeVisible();
  const pop = (await tray.boundingBox())!;
  const view = page.viewportSize()!;
  expect(pop.x).toBeGreaterThanOrEqual(0);
  expect(pop.y).toBeGreaterThanOrEqual(0);
  expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
  expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
  // The arrow keys move the amount by 5, and nothing is asked of a preview.
  const slider = tray.getByRole('slider', { name: 'Strength' });
  await slider.focus();
  await page.keyboard.press('ArrowLeft');
  await expect(value).toHaveText('70%');
  await value.click();
  await expect(tray).toHaveCount(0);
  expect(await hostCalls(page, 'request_patch_preview')).toHaveLength(0);
});

const scan = (page: Page) => page.getByRole('combobox', { name: 'Scan' });

test('Scan: Film is listed for 29.97 fps and not for 25, and it changes the head and the plan line', async ({
  page,
}) => {
  await openApp(page, ntsc);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(scan(page).locator('option')).toHaveText([
    'Automatic · interlaced',
    'Double rate · 59.94 fps',
    'Film · 23.976 fps',
    'Find out when it starts',
    'Top field first · 29.97 fps',
    'Top field first · 59.94 fps',
    'Bottom field first · 29.97 fps',
    'Bottom field first · 59.94 fps',
  ]);
  await scan(page).selectOption({ label: 'Film · 23.976 fps' });
  const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(saved.settings.step_stages).toEqual([
    { step: 'deinterlace', params: { mode: 'film', parity: 'auto' } },
  ]);
  await expect(page.locator('.panel-head-value.field-value')).toContainText('· 23.976 fps');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Inverse telecine/);
  await scan(page).selectOption({ label: 'Find out when it starts' });
  const detect = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
    settings: { step_stages: unknown[] };
  };
  expect(detect.settings.step_stages).toEqual([
    { step: 'deinterlace', params: { mode: 'detect', parity: 'auto' } },
  ]);
  const body = page.locator('.inspector-scroll');
  expect(await body.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await scan(page).evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
});

test('Scan: a PAL tape at 25 fps has no Film', async ({ page }) => {
  await openApp(page, tape);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(scan(page).locator('option').filter({ hasText: /^Film/ })).toHaveCount(0);
  await expect(
    scan(page).locator('option').filter({ hasText: 'Find out when it starts' }),
  ).toHaveCount(1);
});

test('Image sequence: Source rate sits in Upscale and sets the rate', async ({ page }) => {
  await openApp(page, sequence);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const section = page.getByRole('region', { name: 'Upscale' });
  const rate = section.getByRole('combobox', { name: 'Source rate' });
  await expect(rate).toBeVisible();
  await expect(rate.locator('option:checked')).toHaveText('From the sequence · 24 fps');
  // It sits below Content inside the Upscale section.
  const rateBox = (await rate.boundingBox())!;
  const contentBox = (await section.getByRole('combobox', { name: 'Content' }).boundingBox())!;
  expect(rateBox.y).toBeGreaterThan(contentBox.y);
  await rate.selectOption({ label: '25 fps' });
  await expect
    .poll(async () => (await hostCalls(page, 'set_image_sequence_fps')).at(-1)?.args)
    .toEqual({ mediaId: 'video-1', fps: 25 });
  await expect(rate.locator('option:checked')).toHaveText('25 fps');
  await rate.selectOption('');
  await expect
    .poll(async () => (await hostCalls(page, 'set_image_sequence_fps')).at(-1)?.args)
    .toEqual({ mediaId: 'video-1', fps: null });
  const column = (await page.locator('.inspector-scroll').boundingBox())!;
  const box = (await rate.boundingBox())!;
  expect(box.x + box.width).toBeLessThanOrEqual(column.x + column.width + 0.5);
  // The label stays on one line, and the row is no taller than a select.
  const label = section.locator('.source-rate-row .panel-label');
  expect((await label.boundingBox())!.height).toBeLessThan(20);
  expect((await section.locator('.source-rate-row').boundingBox())!.height).toBeLessThan(40);
});

test('a video file has no Source rate', async ({ page }) => {
  await openApp(page, tape);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(page.getByRole('combobox', { name: 'Source rate' })).toHaveCount(0);
});
