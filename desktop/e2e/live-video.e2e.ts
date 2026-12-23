import { expect, test, type Page } from '@playwright/test';
import { openApp, openUpscalerLibrary as openFromRow, showPane } from './app';
import { emit, hostCalls, type Scenario } from './fake-host';

// Live ×2 (Labs): a small ×2 model on the Neural Engine of Apple silicon Macs. The host lists it
// only while its switch in Settings › Labs is on, with the engine marker `video_live_ane_labs`.

const LABS = 'video_live_ane_labs';

const text = {
  en: { settings: 'Settings', switch: 'Live ×2 for videos' },
  de: { settings: 'Einstellungen', switch: 'Live ×2 für Videos' },
} as const;
const HEAD = 'Live ×2 · Labs';
const DETAILS = 'Model details';
const COMMERCIAL = 'Allowed, except in a product that competes with LocalSR';
type Lang = keyof typeof text;

function scene(lang: Lang, on: boolean, extra: Partial<Scenario> = {}): Scenario {
  return {
    photos: 0,
    video: true,
    worker: 'ready',
    devices: 'mac',
    memoryGb: 16,
    features: ['image_multi_fix', 'video_interpolation', LABS],
    videoEngines: ['spandrel_image', 'seedvr2', 'flashvsr', ...(on ? ['live_ane'] : [])],
    installed: ['span_photo_x4'],
    settings: {
      language: lang,
      task: 'video',
      video_task: 'upscale',
      selected_video_model_id: 'frame_by_frame',
      selected_model_id: 'span_photo_x4',
      output_scale: 2,
      live_video: on,
    },
    ...extra,
  };
}

async function openLibrary(page: Page) {
  await showPane(page, 'enhance');
  await openFromRow(page);
  const library = page.getByRole('dialog', { name: 'Model library' });
  await expect(library).toBeVisible();
  return library;
}

async function openSettingsLabs(page: Page, lang: Lang) {
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: text[lang].settings });
  await settings.getByRole('tab', { name: 'Labs' }).click();
  return settings;
}

for (const lang of ['en', 'de'] as const) {
  test.describe(`Live ×2 (${lang})`, () => {
    test('the Labs switch is off by default and saves Live ×2 on', async ({ page }) => {
      await openApp(page, scene(lang, false));
      const settings = await openSettingsLabs(page, lang);
      const row = settings.getByRole('switch', { name: text[lang].switch });
      await expect(row).not.toBeChecked();
      await row.check();
      await expect(row).toBeChecked();
      expect((await hostCalls(page, 'set_preference')).map((call) => call.args)).toContainEqual({
        name: 'live_video',
        value: true,
      });
    });
  });
}

test('the library lists Live ×2 only while its switch is on', async ({ page }) => {
  await openApp(page, scene('en', false));
  let library = await openLibrary(page);
  await expect(library.locator('.list-head', { hasText: HEAD })).toHaveCount(0);
  await expect(library.getByRole('button', { name: /^LocalSR Live ×2/ })).toHaveCount(0);

  await openApp(page, scene('en', true));
  library = await openLibrary(page);
  const head = library.locator('.list-head', { hasText: HEAD });
  await expect(head).toBeVisible();
  await expect(head).toContainText('fast 2× on the Neural Engine');
  const row = library.getByRole('button', { name: /^LocalSR Live ×2/ });
  await row.click();
  const detail = library.getByLabel(DETAILS);
  await expect(detail.getByRole('button', { name: 'PolyForm-Shield-1.0.0 ↗' })).toBeVisible();
  await expect(detail.getByText(COMMERCIAL)).toBeVisible();
  await expect(detail.getByText(/REDS \(Nah et al\., CC BY 4\.0\)/)).toBeVisible();
  await expect(detail.getByRole('button', { name: /^Download/ })).toBeEnabled();
});

test('Live ×2 is not offered on a Mac whose engine does not run it', async ({ page }) => {
  await openApp(page, scene('en', false, { features: ['image_multi_fix', 'video_interpolation'] }));
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: text.en.settings });
  await expect(settings).toBeVisible();
  const labs = settings.getByRole('tab', { name: 'Labs' });
  if (await labs.isVisible()) await labs.click();
  await expect(settings.getByRole('switch', { name: text.en.switch })).toHaveCount(0);
});

test('Live ×2 Labs switch @visual', async ({ page }) => {
  await openApp(
    page,
    scene('en', false, { settings: { ...scene('en', false).settings, appearance: 'light' } }),
  );
  const settings = await openSettingsLabs(page, 'en');
  const row = settings.getByRole('switch', { name: text.en.switch });
  await row.scrollIntoViewIfNeeded();
  await page.mouse.move(0, 0);
  await page.evaluate(async () => {
    await document.fonts.ready;
  });
  await expect(page).toHaveScreenshot('settings-labs-live-video.png');
});

test('Live ×2 in the library @visual', async ({ page }) => {
  await openApp(
    page,
    scene('en', true, { settings: { ...scene('en', true).settings, appearance: 'light' } }),
  );
  const library = await openLibrary(page);
  const row = library.getByRole('button', { name: /^LocalSR Live ×2/ });
  await row.scrollIntoViewIfNeeded();
  await row.click();
  await expect(
    library.getByLabel(DETAILS).getByRole('heading', { name: /LocalSR Live ×2/ }),
  ).toBeVisible();
  await page.mouse.move(0, 0);
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.all([...document.images].map((img) => img.decode().catch(() => {})));
  });
  await expect(page).toHaveScreenshot('library-live-video.png');
});
