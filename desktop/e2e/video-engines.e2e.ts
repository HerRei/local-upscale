import { expect, test, type Locator, type Page } from '@playwright/test';
import { contentButton, openApp, openUpscalerLibrary as openFromRow, showPane } from './app';
import { hostCalls, type Scenario } from './fake-host';
import { video as videoScenario } from './fixtures';

// A 16 GB Apple silicon Mac whose worker runs both Labs video engines.
const mac: Scenario = {
  photos: 0,
  video: true,
  worker: 'ready',
  features: ['image_multi_fix', 'video_interpolation'],
  videoEngines: ['spandrel_image', 'seedvr2', 'flashvsr'],
  installed: ['span_photo_x4', 'flashvsr_v11'],
  settings: {
    task: 'video',
    video_task: 'upscale',
    selected_video_model_id: 'frame_by_frame',
    selected_model_id: 'span_photo_x4',
    output_scale: 4,
  },
};

async function openPlanSheet(page: Page): Promise<void> {
  const trigger = page.locator('.foot-plan');
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click();
  }
  await expect(page.getByRole('group', { name: 'Advanced settings' })).toBeVisible();
}

async function openUpscalerLibrary(page: Page): Promise<Locator> {
  if ((await page.locator('.foot-plan').getAttribute('aria-expanded')) === 'true')
    await page.keyboard.press('Escape');
  await openFromRow(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  await expect(library).toBeVisible();
  return library;
}

test('FlashVSR is chosen from the library on a Mac that can run it, with its own memory panel', async ({
  page,
}) => {
  // FlashVSR has finished jobs on this Mac, SeedVR2-3B none.
  await openApp(page, {
    ...mac,
    modelSpeeds: {
      runs: [
        {
          model_id: 'flashvsr_v11',
          unit: 'frame',
          seconds: 1.4,
          detail: { width: 480, height: 270, target_resolution: 1080 },
        },
      ],
    },
  });
  await showPane(page, 'enhance');
  await expect(page.locator('#video-engine')).toHaveCount(0);
  await expect(page.locator('.model-output-note')).toHaveCount(0);

  await openFromRow(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  await expect(library).toBeVisible();
  await expect(library.locator('.list-head').first()).toContainText('Frame by frame');
  await expect(library.locator('.list-head').first()).toContainText('sorted by quality');
  const multiFrameHead = library
    .locator('.list-head')
    .filter({ hasText: 'Several frames at once · Labs' });
  await expect(multiFrameHead).toBeVisible();
  await expect(multiFrameHead).toContainText('use neighbouring frames · much slower');

  const flashRow = library.getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ });
  await flashRow.click();
  await expect(flashRow).toHaveAttribute('aria-pressed', 'true');
  await expect(flashRow).toBeInViewport();
  await expect(flashRow.locator('.time b')).toHaveText('≈ 1.4 s');
  await expect(flashRow.locator('.time span').first()).toHaveText('per frame · measured');
  await expect(flashRow).not.toContainText(/Quality|Speed/);

  const seedRow = library.getByRole('button', { name: /^SeedVR2-3B/ });
  await expect(seedRow.locator('.time span').first()).toHaveText('per frame · estimate');
  await expect(seedRow).not.toContainText(/Quality|Speed/);

  await library.getByRole('button', { name: 'About Frame by frame' }).click();
  await expect(library.getByRole('tooltip').filter({ visible: true })).toContainText(
    'Frame by frame: upscales each frame on its own.',
  );
  await library.getByRole('button', { name: 'About Several frames at once' }).click();
  await expect(library.getByRole('tooltip').filter({ visible: true })).toContainText(
    'Several frames at once: reads neighbouring frames together so detail stays steadier in motion.',
  );

  await flashRow.click();
  await library.getByRole('button', { name: 'Use for this job' }).click();
  await expect(library).toHaveCount(0);

  const memory = page.getByLabel('FlashVSR memory');
  await expect(memory).toContainText('Apple GPU · automatic memory management');
  await expect(memory).toContainText('windows of 37 frames');
  await expect(memory).not.toContainText(/SeedVR2|VAE|per clip|offload/);
  await expect(page.getByLabel('Reduce GPU memory')).toHaveCount(0);
  const sizeGroup = page.getByRole('radiogroup', { name: 'Size' });
  await expect(sizeGroup).toBeVisible();
  await expect(sizeGroup.getByRole('radio')).toHaveText(['2×', '3×', '4×', 'Target']);
  await sizeGroup.getByRole('radio', { name: 'Target', exact: true }).click();
  const targetPop = page.getByRole('group', { name: 'Target resolution' });
  await expect(targetPop.getByRole('button')).toHaveText([
    '256p',
    '512p',
    '720p',
    '1080p',
    '1440p',
    '2160p',
  ]);
  await page.keyboard.press('Escape');
  await sizeGroup.getByRole('radio', { name: '3×' }).click();
  await expect(sizeGroup.getByRole('radio', { name: '3×' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(page.getByRole('button', { name: 'Advanced', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'About Size' }).click();
  await expect(page.getByRole('tooltip').filter({ visible: true })).toContainText(
    'Above 4×, FlashVSR runs at 4× and resizes the rest.',
  );

  await page.getByRole('button', { name: 'Upscale', exact: true }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  const { input } = (await hostCalls(page, 'start_jobs'))[0].args as {
    input: { video_model_id: string; output_scale: number; video_target_resolution: number };
  };
  expect(input.video_model_id).toBe('flashvsr_v11');
  expect(input.output_scale).toBe(3);
  expect(input.video_target_resolution).toBe(0);
});

test('on the CPU of the same Mac the library marks both FlashVSR and SeedVR2 unavailable', async ({
  page,
}) => {
  await openApp(page, { ...mac, settings: { ...mac.settings, device_id: 'cpu' } });
  await showPane(page, 'enhance');
  await openPlanSheet(page);
  await expect(page.locator('.video-models-link')).toHaveCount(0);
  const library = await openUpscalerLibrary(page);
  const flashRow = library.getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ });
  await expect(flashRow.locator('.pill.bad')).toHaveText('Unavailable');
  await flashRow.click();
  await expect(library.getByRole('button', { name: 'Use for this job' })).toBeDisabled();

  const seedRow = library.getByRole('button', { name: /^SeedVR2-3B/ });
  await expect(seedRow.locator('.pill.bad')).toHaveText('Unavailable');
  await seedRow.click();
  await expect(library.getByRole('button', { name: 'Use for this job' })).toBeDisabled();

  await library.getByRole('button', { name: 'Close model library' }).click();
  await expect(page.locator('.inline-warning')).toHaveCount(0);
  await expect(page.locator('.model-output-note')).toHaveCount(0);
});

test('a saved FlashVSR choice that cannot run here says why and cannot start', async ({ page }) => {
  await openApp(page, {
    ...mac,
    settings: { ...mac.settings, device_id: 'cpu', selected_video_model_id: 'flashvsr_v11' },
  });
  await showPane(page, 'enhance');
  await openPlanSheet(page);
  await expect(page.locator('.video-models-link')).toHaveCount(0);
  await expect(
    page.locator('.plan-note').getByRole('button', { name: 'About Video models' }),
  ).toBeVisible();
  await page.locator('.plan-note').getByRole('button', { name: 'About Video models' }).click();
  await expect(page.getByRole('tooltip').filter({ visible: true })).toContainText(
    'Several frames at once:',
  );
  await expect(page.locator('.inline-warning')).toHaveText(
    'FlashVSR cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.',
  );
  await expect(page.getByLabel('FlashVSR memory')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Upscale', exact: true })).toBeDisabled();
});

test('on a Windows PC each video model is judged by its own rule in the library', async ({
  page,
}) => {
  await openApp(page, {
    ...mac,
    devices: 'windows',
    platform: 'Win32',
    videoEngines: ['spandrel_image', 'seedvr2'],
    installed: ['span_photo_x4'],
  });
  await showPane(page, 'enhance');
  await openPlanSheet(page);
  await expect(page.locator('.video-models-link')).toHaveCount(0);
  await expect(page.locator('.model-output-note')).toHaveCount(0);

  const library = await openUpscalerLibrary(page);
  const flashRow = library.getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ });
  await expect(flashRow.locator('.pill.bad')).toHaveText('Unavailable');
  await flashRow.click();
  await expect(library.locator('.detail .fit')).toHaveText(
    'This installation supports frame-by-frame models. FlashVSR requires a compatible CUDA, ROCm or Metal engine.',
  );

  const seedFamily = library.getByRole('button', { name: /^SeedVR2-3B/ });
  await expect(seedFamily.locator('.pill.bad')).toHaveText('Unavailable');
  await seedFamily.click();
  for (const quant of [/FP8/, /^Full detail/]) {
    await library
      .getByRole('list', { name: 'Sizes of this model' })
      .getByRole('button', { name: quant })
      .click();
    await expect(library.locator('.detail .fit')).toHaveText(
      'SeedVR2 cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.',
    );
  }
});

test('in Photo upscale the library shows no video rows in For this job', async ({ page }) => {
  await openApp(page, {
    ...mac,
    photos: 1,
    video: false,
    task: 'upscale',
    settings: {
      task: 'upscale',
      selected_model_id: 'span_photo_x4',
      output_scale: 4,
    },
  });
  await showPane(page, 'enhance');
  await openPlanSheet(page);
  await expect(page.locator('.video-models-link')).toHaveCount(0);
  const library = await openUpscalerLibrary(page);
  await expect(library.getByText('Several frames at once · Labs')).toHaveCount(0);
  await expect(library.getByRole('button', { name: /^FlashVSR v1\.1 — Labs/ })).toHaveCount(0);
});

test.describe('Bit depth', () => {
  const sheetRow = (page: Page) => page.getByRole('radiogroup', { name: 'Bit depth' });

  test('10-bit locks De-flicker, Colour and the added frames, and the Output line says it', async ({
    page,
  }) => {
    await openApp(page, {
      ...videoScenario,
      worker: 'ready',
      settings: { ...videoScenario.settings, video_interpolation: 'off' },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-output').click();
    await expect(sheetRow(page).getByRole('radio', { name: '8-bit' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    await sheetRow(page).getByRole('radio', { name: '10-bit' }).click();
    await expect(sheetRow(page).getByRole('radio', { name: '10-bit' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
      settings: { video_bit_depth: number };
    };
    expect(saved.settings.video_bit_depth).toBe(10);
    await page.keyboard.press('Escape');
    const motion = page.getByRole('group', { name: 'Motion & timing' });
    const cleanup = page.getByRole('group', { name: 'Clean up & detail' });
    for (const [group, name] of [
      [motion, 'De-flicker'],
      [cleanup, 'Colour'],
    ] as const) {
      const box = group.getByRole('checkbox', { name, exact: true });
      await expect(box).toBeDisabled();
      await expect(box.locator('../..')).toHaveAttribute(
        'title',
        'Not available with 10-bit output.',
      );
    }
    await expect(page.locator('#frame-rate')).toHaveAttribute(
      'title',
      'Not available with 10-bit output.',
    );
    await expect(page.locator('#frame-rate option[value="x2:after_upscale"]')).toBeDisabled();
    await expect(page.locator('.foot-output')).toContainText('10-bit');
  });

  test('H.264 afterwards goes back to 8-bit in the same save', async ({ page }) => {
    await openApp(page, {
      ...videoScenario,
      worker: 'ready',
      settings: { ...videoScenario.settings, video_interpolation: 'off', video_bit_depth: 10 },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-output').click();
    await page.locator('#video-codec').selectOption('h264');
    const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
      settings: { video_codec: string; video_bit_depth: number };
    };
    expect(saved.settings.video_codec).toBe('h264');
    expect(saved.settings.video_bit_depth).toBe(8);
    const ten = sheetRow(page).getByRole('radio', { name: '10-bit' });
    await expect(ten).toBeDisabled();
    await expect(ten).toHaveAttribute(
      'title',
      'H.264 is written in 8-bit here. Choose HEVC, AV1, VP9 or FFV1.',
    );
  });
});

test.describe('Image sequence output', () => {
  test('choosing it writes PNG 16-bit, drops the quality slider and the Output line names it', async ({
    page,
  }) => {
    await openApp(page, {
      ...videoScenario,
      worker: 'ready',
      settings: { ...videoScenario.settings, video_interpolation: 'off' },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-output').click();
    await expect(page.locator('#crf')).toHaveCount(1);
    await page.locator('#container').selectOption('sequence');
    const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
      settings: { video_container: string; video_codec: string };
    };
    expect(saved.settings.video_container).toBe('sequence');
    expect(saved.settings.video_codec).toBe('png16');
    await expect(page.locator('#video-codec option')).toHaveText(['PNG 16-bit', 'TIFF 16-bit']);
    await expect(page.locator('#crf')).toHaveCount(0);
    // 16-bit by its name: the Bit depth row is not shown, and the line has no CRF.
    await expect(page.getByRole('radiogroup', { name: 'Bit depth' })).toHaveCount(0);
    await expect(page.locator('.foot-output')).toContainText('Image sequence · PNG 16-bit');
    await expect(page.locator('.foot-output')).not.toContainText('CRF');
    // Leaving it goes back to Automatic.
    await page.locator('#container').selectOption('mp4');
    const back = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
      settings: { video_container: string; video_codec: string };
    };
    expect(back.settings.video_codec).toBe('auto');
    await expect(page.locator('#crf')).toHaveCount(1);
  });
});

test.describe('SDR to HDR', () => {
  test('HDR10 shows the strength, fixes 10-bit, disables the SDR-only formats and joins the plan line', async ({
    page,
  }) => {
    await openApp(page, {
      ...videoScenario,
      worker: 'ready',
      settings: { ...videoScenario.settings, video_interpolation: 'off' },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-output').click();
    const colour = page.locator('#hdr-output');
    await expect(colour.locator('option')).toHaveText([
      'SDR',
      'HDR10 (PQ) · 10-bit · Labs',
      'HLG · 10-bit · Labs',
    ]);
    await expect(page.getByRole('slider', { name: 'HDR strength' })).toHaveCount(0);
    await colour.selectOption('pq');
    const saved = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
      settings: { step_stages: unknown[] };
    };
    expect(saved.settings.step_stages).toEqual([
      { step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } },
    ]);
    await expect(page.getByRole('slider', { name: 'HDR strength' })).toHaveValue('50');
    await expect(page.getByRole('radio', { name: '8-bit' })).toBeDisabled();
    await expect(page.getByRole('radio', { name: '10-bit' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    await expect(page.locator('#video-codec option[value="h264"]')).toBeDisabled();
    await expect(page.locator('#video-codec option[value="h264"]')).toContainText('SDR only');
    await expect(page.locator('#container option[value="sequence"]')).toBeDisabled();
    await page.getByRole('slider', { name: 'HDR strength' }).evaluate((input: HTMLInputElement) => {
      input.value = '80';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    });
    const stronger = (await hostCalls(page, 'save_settings')).at(-1)!.args as {
      settings: { step_stages: { params: { strength: number } }[] };
    };
    expect(stronger.settings.step_stages[0].params.strength).toBe(0.8);
    await expect(page.locator('.foot-output')).toContainText('HDR10');
    await page.keyboard.press('Escape');
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /SDR to HDR/);
  });
});

test('the view switch enables with the first result', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, { ...videoScenario, worker: 'ready', videoSource: true });
  await showPane(page, 'preview');
  // Before the video has any output or finished section preview, the floating pill stays visible but disabled.
  const beforeViews = page.getByRole('radiogroup', { name: 'Comparison view' });
  await expect(beforeViews).toBeVisible();
  for (const label of ['Original', 'Split', 'Result']) {
    await expect(beforeViews.getByRole('radio', { name: label })).toBeDisabled();
  }

  // With a completed video result, Original | Split | Result enables on the floating pill.
  await openApp(page, {
    photos: 0,
    video: true,
    videoCompare: true,
    videoResultSeconds: 4,
    task: 'video',
  });
  await showPane(page, 'preview');
  const views = page.getByRole('radiogroup', { name: 'Comparison view' });
  await expect(views).toBeVisible();
  await expect(views.getByRole('radio')).toHaveText(['Original', 'Split', 'Result']);
  await expect(views.getByRole('radio', { name: 'Split' })).toBeEnabled();
});

test('a multi-frame upscaler with tuning keeps Scan and Frames', async ({ page }) => {
  await openApp(page, {
    photos: 0,
    video: true,
    videoFieldOrder: 'tff',
    worker: 'ready',
    features: [
      'image_multi_fix',
      'video_deinterlace',
      'video_interpolation',
      'video_temporal_denoise',
      'fix_strength',
    ],
    videoEngines: ['spandrel_image', 'localsr_vsr', 'flashvsr'],
    extraModels: [
      {
        model_id: 'localsr_deint_clean',
        name: 'Deint Clean',
        display_name: 'Deint Clean',
        native_scale: 1,
        purposes: ['deinterlace'],
        availability: 'coming_soon',
        installed: false,
        size_bytes: 0,
      },
      {
        model_id: 'localsr_analog_vhs',
        name: 'Analog VHS-DVD',
        display_name: 'Analog VHS-DVD',
        native_scale: 1,
        purposes: ['analog_cleanup'],
        availability: 'available',
        installed: true,
        size_bytes: 48_000_000,
      },
    ],
    extraVideoModels: [
      {
        model_id: 'localsr_vsr_2x',
        name: 'LocalSR Video Upscale 2× — Labs',
        engine_kind: 'localsr_vsr',
        keeps_steps: true,
        scales: [2],
        parameters: ['vsr_tuning'],
        installed: true,
        min_unified_memory_gb: 8,
        min_vram_gb: 6,
      },
    ],
    settings: {
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'localsr_vsr_2x',
      output_scale: 2,
    },
  });
  await showPane(page, 'enhance');
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();

  // Content is hidden under Video AI, while Size is limited to the model's scales (2×).
  await expect(contentButton(page)).toHaveCount(0);
  const sizeGroup = page.getByRole('radiogroup', { name: 'Size' });
  await expect(sizeGroup.getByRole('radio', { name: '2×' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(sizeGroup.getByRole('radio', { name: '4×' })).toBeDisabled();

  // Motion & timing (Scan, Deinterlacer, Frames) and Clean up & detail (VHS clean-up) stay visible.
  await expect(page.locator('#scan')).toBeVisible();
  await expect(page.locator('#frame-rate')).toBeVisible();
  const deintBtn = page.getByRole('button', { name: /^Deinterlacer/ });
  await expect(deintBtn).toHaveText('Standard');
  await deintBtn.click();
  const deintMenu = page.getByRole('menu', { name: 'Deinterlacer' });
  await expect(deintMenu.locator('.picker-name')).toHaveText(['Standard', 'Deint Clean · soon']);
  await expect(deintMenu.getByRole('menuitemradio', { name: /Deint Clean/ })).toBeDisabled();
  await page.keyboard.press('Escape');

  // VHS clean-up row is shown and saves Light / Medium / Full strength.
  const vhsCheck = page.getByRole('checkbox', { name: 'VHS clean-up' });
  await expect(vhsCheck).toBeVisible();
  await vhsCheck.check();
  const vhsTrigger = page.getByRole('button', { name: /^VHS clean-up options/ });
  await expect(vhsTrigger).toHaveText('Medium');
  await vhsTrigger.click();
  await page
    .getByRole('group', { name: 'VHS clean-up options' })
    .getByRole('radio', { name: 'Light' })
    .click();
  await expect(vhsTrigger).toHaveText('Light');
  await page.keyboard.press('Escape');

  // VideoTuning: Automatic hides sliders; By hand shows 4 sliders and writes vsr_auto: false.
  const tuning = page.getByRole('radiogroup', { name: 'Tuning' });
  await expect(tuning.getByRole('radio', { name: 'Automatic' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(page.getByRole('slider', { name: 'Compression' })).toHaveCount(0);

  await tuning.getByRole('radio', { name: 'By hand' }).click();
  const compSlider = page.getByRole('slider', { name: 'Compression' });
  await expect(compSlider).toHaveValue('40');
  await expect(page.getByRole('slider', { name: 'Detail' })).toHaveValue('50');
  await expect(page.getByRole('slider', { name: 'Sharpen' })).toHaveValue('30');
  await expect(page.getByRole('slider', { name: 'Noise' })).toHaveValue('20');

  await compSlider.evaluate((input: HTMLInputElement) => {
    input.value = '70';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await expect
    .poll(
      async () =>
        (
          (await hostCalls(page, 'save_settings')).at(-1)?.args as {
            settings?: { primary_params?: Record<string, unknown> };
          }
        )?.settings?.primary_params,
    )
    .toMatchObject({ vsr_auto: false, vsr_compression: 0.7 });

  // Automatic writes vsr_auto: true while keeping stored amounts.
  await tuning.getByRole('radio', { name: 'Automatic' }).click();
  await expect(page.getByRole('slider', { name: 'Compression' })).toHaveCount(0);
  await expect
    .poll(
      async () =>
        (
          (await hostCalls(page, 'save_settings')).at(-1)?.args as {
            settings?: { primary_params?: Record<string, unknown> };
          }
        )?.settings?.primary_params,
    )
    .toMatchObject({ vsr_auto: true, vsr_compression: 0.7 });
});
