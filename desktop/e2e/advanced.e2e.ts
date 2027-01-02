import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { answer, emit, hostCalls } from './fake-host';
import { upscale, video, windows } from './fixtures';

async function openPlanSheet(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  const trigger = page.locator('.foot-plan');
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click();
  }
  await expect(page.locator('#device')).toBeVisible();
}

async function openOutputSheet(page: Page): Promise<void> {
  await showPane(page, 'enhance');
  const trigger = page.locator('.foot-output');
  if ((await trigger.getAttribute('aria-expanded')) !== 'true') {
    await trigger.click();
  }
  await expect(page.getByRole('group', { name: 'Output' })).toBeVisible();
}

// Settings holds the default hardware; the Plan sheet chooses it for this session.
// External FFmpeg is app-wide too: its Output sheet row opens Settings at Storage.
async function openFfmpegSettings(page: Page): Promise<void> {
  await openOutputSheet(page);
  await page
    .locator('.field-row', { hasText: 'External FFmpeg' })
    .getByRole('button', { name: 'Change…' })
    .click();
  await expect(page.getByRole('dialog', { name: 'Settings' })).toBeVisible();
}

async function openHardwareSettings(page: Page): Promise<void> {
  await openPlanSheet(page);
  await emit(page, 'native-menu-action', 'app.settings');
  await page
    .getByRole('dialog', { name: 'Settings' })
    .getByRole('tab', { name: 'Performance' })
    .click();
  await expect(page.locator('#settings-device')).toBeVisible();
}

const optionTexts = (page: Page, selector: string) =>
  page.locator(`${selector} option`).evaluateAll((nodes) => nodes.map((node) => node.textContent));

async function lastSaved(page: Page): Promise<Record<string, unknown>> {
  const call = (await hostCalls(page, 'save_settings')).at(-1);
  return (call?.args as { settings: Record<string, unknown> }).settings;
}

test.describe('Engine waiting for its file list', () => {
  test('the status bar and the Engine dialog say it waits, and Check again reads the feed', async ({
    page,
  }) => {
    await openApp(page, { ...windows, engineAwaitingFileList: true });
    await expect(page.locator('.status-bar')).toContainText("Waiting for the engine's file list");
    await openHardwareSettings(page);
    await page
      .getByRole('dialog', { name: 'Settings' })
      .locator('.setting-row', { hasText: 'Engine' })
      .getByRole('button', { name: 'Change…' })
      .click();
    const dialog = page.getByRole('dialog', { name: 'Engine' });
    const row = dialog.locator('.engine-item', { hasText: 'NVIDIA CUDA' });
    await expect(row).toContainText('Waiting for its file list');
    await expect(row).not.toContainText('Needs reinstall');
    await expect(row).toContainText(
      "Offline, import this version's engine package with its .engine-files.json (Import engine from file…).",
    );
    await expect(row.getByText('Active', { exact: true })).toHaveCount(0);
    await expect(row.getByRole('button', { name: 'Use' })).toHaveCount(0);
    await row.getByRole('button', { name: 'Check again' }).click();
    await expect.poll(async () => (await hostCalls(page, 'refresh_engine_catalog')).length).toBe(1);
  });
});

test.describe('Settings: hardware', () => {
  test('a Mac lists the Neural Engine, the Apple GPU and the CPU', async ({ page }) => {
    await openApp(page, upscale);
    await openHardwareSettings(page);
    expect(await optionTexts(page, '#settings-device')).toEqual([
      'Neural Engine',
      'Apple GPU',
      'CPU',
    ]);
    await expect(page.locator('#settings-device optgroup')).toHaveCount(0);
  });

  test('Run at low priority and Safe memory mode share one checkbox box style', async ({
    page,
  }) => {
    await openApp(page, upscale);
    await openPlanSheet(page);
    const lowPriorityBox = page.locator('#low-priority .live-checkbox');
    const safeMemoryRow = page.locator('.check-row', { hasText: 'Safe memory mode' });
    const safeMemoryBox = safeMemoryRow.locator('input[type="checkbox"]');

    const measure = async () => {
      const [low, safe] = await Promise.all([
        lowPriorityBox.evaluate((el) => {
          const rect = el.getBoundingClientRect();
          const style = getComputedStyle(el);
          return {
            width: rect.width,
            height: rect.height,
            x: rect.x,
            borderRadius: style.borderRadius,
            borderTopColor: style.borderTopColor,
            backgroundColor: style.backgroundColor,
          };
        }),
        safeMemoryBox.evaluate((el) => {
          const rect = el.getBoundingClientRect();
          const style = getComputedStyle(el);
          return {
            width: rect.width,
            height: rect.height,
            x: rect.x,
            borderRadius: style.borderRadius,
            borderTopColor: style.borderTopColor,
            backgroundColor: style.backgroundColor,
          };
        }),
      ]);
      expect(low).toEqual(safe);
    };

    await measure();
    await page.locator('#low-priority').click();
    await safeMemoryBox.check();
    await measure();
  });

  test('a saved GPU that is gone shows as the CPU, and Start sends the CPU', async ({ page }) => {
    await openApp(page, {
      ...upscale,
      worker: 'ready',
      installed: [...(upscale.installed ?? []), 'realesrgan_x4plus_anime_6b'],
      settings: { ...upscale.settings, device_id: 'cuda:7' },
    });
    await openHardwareSettings(page);
    await expect(page.locator('#settings-device')).toHaveValue('cpu');
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog', { name: 'Settings' })).toHaveCount(0);
    await page.getByRole('button', { name: 'Upscale', exact: true }).click();
    await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
    const start = (await hostCalls(page, 'start_jobs')).at(-1);
    expect((start?.args as { input: { device: string } }).input.device).toBe('cpu');
  });

  test('one GPU reached by two routes is grouped under its name', async ({ page }) => {
    await openApp(page, windows);
    await openHardwareSettings(page);
    const groups = await page.locator('#settings-device').evaluate((select) =>
      [...select.children].map((child) => ({
        tag: child.tagName,
        label: child.getAttribute('label') ?? child.textContent,
        options: [...child.querySelectorAll('option')].map((option) => option.textContent),
      })),
    );
    expect(groups).toEqual([
      { tag: 'OPTION', label: 'Intel Core i7-8550U', options: [] },
      {
        tag: 'OPTGROUP',
        label: 'Intel UHD Graphics 620',
        options: ['Intel UHD Graphics 620 · DirectML', 'Intel UHD Graphics 620 · OpenVINO'],
      },
      { tag: 'OPTION', label: 'NVIDIA GeForce RTX 3060', options: [] },
    ]);
    await expect(page.locator('#settings-device')).toHaveValue('directml:0');
  });

  test('choosing a route saves that device', async ({ page }) => {
    await openApp(page, windows);
    await openHardwareSettings(page);
    await page.locator('#settings-device').selectOption('openvino:GPU');
    await expect.poll(async () => (await lastSaved(page)).device_id).toBe('openvino:GPU');
    await expect(page.locator('#settings-device')).toHaveValue('openvino:GPU');
  });

  test('a Snapdragon PC labels the NPU without its route and lists its models in the note', async ({
    page,
  }) => {
    await openApp(page, {
      ...upscale,
      devices: 'arm_qnn',
      npuArchitectures: ['SPAN', 'PULSE', 'ESRGAN', 'NAFNet'],
    });
    await openPlanSheet(page);
    expect(await optionTexts(page, '#device')).toEqual([
      'Automatic',
      'Snapdragon X Elite (CPU)',
      'Hexagon NPU',
    ]);
    await expect(page.locator('#precision')).toHaveValue('fp16');
    await emit(page, 'native-menu-action', 'app.settings');
    const dialog = page.getByRole('dialog', { name: 'Settings' });
    await dialog.getByRole('tab', { name: 'Performance' }).click();
    await expect(dialog.locator('#settings-device')).toHaveValue('qnn:0');
    await expect(dialog.locator('.settings-note')).toHaveText(
      "The NPU runs SPAN, PULSE, Real-ESRGAN and NAFNet models; others run on the CPU. LocalSR prepares a model once for the NPU, which can take a few minutes, and checks once that its result matches the CPU's.",
    );
  });

  test('a slower GPU explains the automatic CPU pick until the user picks a device', async ({
    page,
  }) => {
    const note = 'LocalSR uses the CPU: it was faster than the GT 1030 in the speed check.';
    await openApp(page, {
      ...windows,
      settings: { ...windows.settings, device_id: 'cpu' },
      deviceChoice: { device_id: 'cpu', code: 'cpu_faster', slower_name: 'GT 1030' },
    });
    await openPlanSheet(page);
    await expect(page.locator('#device')).toHaveAttribute('title', note);
    await emit(page, 'native-menu-action', 'app.settings');
    const dialog = page.getByRole('dialog', { name: 'Settings' });
    await dialog.getByRole('tab', { name: 'Performance' }).click();
    await expect(dialog.locator('.settings-note')).toHaveText(note);
    await dialog.locator('#settings-device').selectOption('directml:0');
    await expect(dialog.locator('.settings-note')).not.toContainText(note);
  });
});

test.describe('Advanced settings: frame interpolation', () => {
  test('lists the frame rates and shows the order only when interpolating', async ({ page }) => {
    await openApp(page, video);
    await showPane(page, 'enhance');
    expect(await optionTexts(page, '#frame-rate')).toEqual([
      'Original',
      '2× · 48 fps',
      '4× · 96 fps',
      '60 fps',
      '120 fps',
      '2× · 48 fps · before upscaling',
      '4× · 96 fps · before upscaling',
      '60 fps · before upscaling',
      '120 fps · before upscaling',
    ]);
    await expect(page.locator('#frame-rate')).toHaveValue('x2:after_upscale');
    await expect(page.locator('#interpolation-order')).toHaveCount(0);
    await page.locator('#frame-rate').selectOption('off');
    await page.locator('#frame-rate').selectOption('fps60:before_upscale');
    await expect
      .poll(async () => {
        const settings = await lastSaved(page);
        return [settings.video_interpolation, settings.video_interpolation_order];
      })
      .toEqual(['fps60', 'before_upscale']);
  });

  test('an engine without interpolation leaves the frame rate disabled', async ({ page }) => {
    await openApp(page, { ...video, features: [] });
    await showPane(page, 'enhance');
    await expect(page.locator('#frame-rate')).toBeDisabled();
  });
});

test('chooses an external FFmpeg through the host and displays the chosen path', async ({
  page,
}) => {
  await openApp(page, {
    ...video,
    settings: { ...video.settings, external_ffmpeg_path: '/old/ffmpeg' },
  });
  await openFfmpegSettings(page);
  await answer(page, 'choose_external_ffmpeg', '/chosen/ffmpeg');
  // The path is text inside the field, as in Save to; it cannot be typed.
  const choose = page.getByRole('button', { name: 'Choose FFmpeg', exact: true });
  const field = choose.locator('xpath=..');
  await expect(field).toContainText('/old/ffmpeg');
  await expect(field.locator('input')).toHaveCount(0);
  await choose.click();
  await expect(field).toContainText('/chosen/ffmpeg');
  expect((await hostCalls(page, 'choose_external_ffmpeg')).at(-1)?.args).toEqual({
    current: '/old/ffmpeg',
  });
  await expect
    .poll(async () => (await lastSaved(page)).external_ffmpeg_path)
    .toBe('/chosen/ffmpeg');

  await answer(page, 'choose_external_ffmpeg', '/videos/clip.mp4');
  await answer(page, 'check_external_ffmpeg', {
    ok: false,
    path: '/videos/clip.mp4',
    version: '',
    h264: false,
    hevc: false,
    prores: false,
    error: 'The selected file is not a valid Windows FFmpeg program (/videos/clip.mp4).',
  });
  await choose.click();
  await expect(page.locator('.settings-note[role="status"]')).toContainText(
    'not a valid Windows FFmpeg program',
  );
  await expect(field).toContainText('/chosen/ffmpeg');
  expect((await lastSaved(page)).external_ffmpeg_path).toBe('/chosen/ffmpeg');
});

test('chooses the editing runtime through the host and sends that path to Start Edit', async ({
  page,
}) => {
  await openApp(page, {
    ...upscale,
    task: 'edit',
    worker: 'ready',
    features: ['image_edit'],
    settings: { edit_model_id: 'flux2_klein_4b_q4_0' },
    installed: ['flux2_klein_4b_q4_0'],
  });
  await showPane(page, 'enhance');
  await answer(page, 'choose_edit_runtime', '/chosen/sd-cli');
  await page.getByRole('button', { name: 'Choose runtime…' }).click();
  await expect(page.getByRole('button', { name: 'Choose runtime…' })).toHaveCount(0);
  expect((await hostCalls(page, 'choose_edit_runtime')).length).toBe(1);
  await page.getByLabel('What to change', { exact: true }).fill('Add snow');
  await page.getByRole('button', { name: 'Edit', exact: true }).click();
  await expect.poll(async () => (await hostCalls(page, 'start_edit')).length).toBe(1);
  const start = (await hostCalls(page, 'start_edit')).at(-1);
  expect((start?.args as { input: { runtime_path: string } }).input.runtime_path).toBe(
    '/chosen/sd-cli',
  );
});

test('Run at low priority stays clickable while a job runs and uses set_preference', async ({
  page,
}) => {
  await openApp(page, { ...upscale, running: true });
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await settings.getByRole('tab', { name: 'Performance' }).click();
  const lowPriority = settings.getByRole('switch', { name: 'Run at low priority' });
  await expect(lowPriority).not.toBeChecked();
  await expect(lowPriority).toBeEnabled();
  await lowPriority.click();
  await expect(lowPriority).toBeChecked();
  expect((await hostCalls(page, 'set_preference')).at(-1)?.args).toEqual({
    name: 'low_priority',
    value: true,
  });
  expect((await hostCalls(page, 'save_settings')).length).toBe(0);
});

test.describe('Video audio cleanup', () => {
  test('toggles Audio noise, shows its help tip, and starts the job with it enabled', async ({
    page,
  }) => {
    await openApp(page, {
      ...video,
      worker: 'ready',
      installed: [
        ...(video.installed ?? []),
        'realesrgan_x4plus_anime_6b',
        'deepfilternet3',
        'dpdfnet8_48khz_hr',
      ],
      settings: { ...video.settings, video_interpolation: 'off' },
    });
    await showPane(page, 'enhance');
    const row = page.locator('[data-step="audio_denoise"]');
    const checkbox = row.getByRole('checkbox', { name: 'Audio noise' });
    await expect(checkbox).not.toBeChecked();
    await expect(checkbox).toBeEnabled();

    await row.getByRole('button', { name: 'About Audio noise' }).click();
    await expect(
      page.getByText(
        /Removes background hum, wind, and hiss from speech\. Music can sound worse\./i,
      ),
    ).toBeVisible();

    await checkbox.check();
    await expect.poll(async () => (await lastSaved(page)).video_clean_audio).toBe(true);
    await openPlanSheet(page);
    await expect(page.getByRole('list', { name: 'Stages' })).toContainText('DeepFilterNet3');
    await page.keyboard.press('Escape');

    await row.locator('.fix-value').click();
    const group = page.getByRole('radiogroup', { name: 'Audio model' });
    await expect(group).toContainText('Speech noise removal');
    await group.getByRole('radio', { name: /DPDFNet/ }).click();
    await expect
      .poll(async () => (await lastSaved(page)).video_audio_model)
      .toBe('dpdfnet8_48khz_hr');
    await expect(group).toContainText('Stronger speech noise removal');
    await page.keyboard.press('Escape');
    await openPlanSheet(page);
    await expect(page.getByRole('list', { name: 'Stages' })).toContainText('DPDFNet');
    await page.keyboard.press('Escape');

    await page.getByRole('button', { name: 'Upscale', exact: true }).click();
    await expect
      .poll(
        async () =>
          (
            (await hostCalls(page, 'start_jobs')).at(-1)?.args as {
              input: { video_clean_audio?: boolean; video_audio_model?: string };
            }
          )?.input,
      )
      .toMatchObject({ video_clean_audio: true, video_audio_model: 'dpdfnet8_48khz_hr' });
  });

  test('downloads the selected audio model on Start when missing', async ({ page }) => {
    await openApp(page, {
      ...video,
      worker: 'ready',
      installed: [...(video.installed ?? []), 'realesrgan_x4plus_anime_6b', 'deepfilternet3'],
      settings: { ...video.settings, video_interpolation: 'off' },
    });
    await showPane(page, 'enhance');
    const audioRow = page.locator('[data-step="audio_denoise"]');
    await audioRow.getByRole('checkbox', { name: 'Audio noise' }).check();
    await audioRow.locator('.fix-value').click();
    await page
      .getByRole('radiogroup', { name: 'Audio model' })
      .getByRole('radio', { name: /DPDFNet/ })
      .click();
    await page.keyboard.press('Escape');

    await page.getByRole('button', { name: /Download .* upscale/i }).click();
    await expect
      .poll(
        async () =>
          (
            (await hostCalls(page, 'download_model')).at(-1)?.args as {
              modelId?: string;
            }
          )?.modelId,
      )
      .toBe('dpdfnet8_48khz_hr');
  });

  test('disables Audio noise with value text when a video has no audio track', async ({ page }) => {
    await openApp(page, { ...video, videoHasAudio: false });
    await showPane(page, 'enhance');
    const row = page.locator('[data-step="audio_denoise"]');
    const checkbox = row.getByRole('checkbox', { name: 'Audio noise' });
    await expect(checkbox).toBeDisabled();
    await expect(row).toContainText('No audio track');
  });
});
