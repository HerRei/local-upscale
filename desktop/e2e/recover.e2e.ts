import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { emit, hostCalls, type Scenario } from './fake-host';
import { ready } from './fixtures';
import type { Estimate } from '../src/lib/types';

// Recover (Labs): SeedVR2-3B Q4 on single photos. Off until the user turns it on in
// Settings › Labs; then it is a photo model with its own plan line and a cautious time.
// Screenshots for review are written only when LOCALSR_E2E_SHOTS_DIR names a folder.

const SHOTS = process.env.LOCALSR_E2E_SHOTS_DIR;
const RECOVER = 'seedvr2_recover_3b_q4';
const LABS = 'image_seedvr2_recover_labs';
const FEATURE = 'image_seedvr2_recover';

/** 1600 × 1067 at 2× on an M1 Pro: 25 s load + 6.8 MP at 50 s per MP, as the host guesses it. */
const rough: Estimate = {
  seconds: 365,
  low: 183,
  high: 730,
  source: 'catalog',
  measured_at: null,
  parts: [],
  device_name: 'Apple GPU',
  class_name: 'Apple M1 Pro class',
};

const text = {
  en: {
    settings: 'Settings',
    switch: 'Recover damaged photos',
    notNow: 'Not now',
    run: 'Process this image',
    // The note Macs had before Recover was timed on an M1 Pro (lane 441); it must stay gone.
    macNote: 'Time not measured on a Mac yet',
  },
  de: {
    settings: 'Einstellungen',
    switch: 'Beschädigte Fotos wiederherstellen',
    notNow: 'Nicht jetzt',
    run: 'Dieses Bild verarbeiten',
    macNote: 'Zeit auf dem Mac noch nicht gemessen',
  },
} as const;
type Lang = keyof typeof text;

function scene(lang: Lang, on: boolean, extra: Partial<Scenario> = {}): Scenario {
  return {
    ...ready,
    features: [...(ready.features ?? []), 'stage_params_and_masks', LABS, ...(on ? [FEATURE] : [])],
    videoEngines: ['seedvr2'],
    devices: 'mac',
    memoryGb: 16,
    installed: [...(ready.installed ?? []), RECOVER],
    startEstimate: rough,
    settings: {
      ...ready.settings,
      language: lang,
      appearance: 'dark',
      photo_recover: on,
      quality: 'custom',
      selected_model_id: on ? RECOVER : ready.settings.selected_model_id,
      output_scale: 2,
      output_directory: '/Users/test/Desktop',
    },
    ...extra,
  };
}

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

async function panel(page: Page, lang: Lang): Promise<void> {
  if (lang === 'en') await showPane(page, 'enhance');
  else {
    const button = page
      .getByRole('navigation', { name: 'Arbeitsbereich' })
      .getByRole('button', { name: 'Verbessern', exact: true });
    if (await button.isVisible()) await button.click();
  }
  const later = page.getByRole('button', { name: text[lang].notNow });
  if (await later.isVisible()) await later.click();
}

for (const lang of ['en', 'de'] as const) {
  test.describe(`Recover (${lang})`, () => {
    test('the Labs switch is off by default and turns Recover on', async ({ page }) => {
      await openApp(page, scene(lang, false));
      await panel(page, lang);
      await emit(page, 'native-menu-action', 'app.settings');
      const settings = page.getByRole('dialog', { name: text[lang].settings });
      await settings.getByRole('tab', { name: 'Labs' }).click();
      const row = settings.getByRole('switch', { name: text[lang].switch });
      await expect(row).not.toBeChecked();
      await row.check();
      await expect(row).toBeChecked();
      await shot(page, `1-labs-switch-${lang}`);
      expect((await hostCalls(page, 'set_preference')).map((call) => call.args)).toContainEqual({
        name: 'photo_recover',
        value: true,
      });
    });

    test('the plan names Recover, has no untimed note on a Mac and starts the job', async ({
      page,
    }) => {
      await openApp(page, scene(lang, true));
      await panel(page, lang);
      await expect(page.locator('.upscale-model-name-text')).toContainText('Recover');
      await expect(page.locator('.upscale-model-row')).not.toContainText(text[lang].macNote);
      await expect(page.locator('.foot-cost')).toBeVisible();
      await shot(page, `2-plan-${lang}`);
      await page.getByRole('button', { name: text[lang].run, exact: true }).click();
      await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
      const input = (
        (await hostCalls(page, 'start_jobs'))[0].args as {
          input: { model_id: string; output_scale: number };
        }
      ).input;
      expect(input).toMatchObject({ model_id: RECOVER, output_scale: 2 });
    });

    test('a running and a finished Recover job', async ({ page }) => {
      const job = {
        running: true,
        jobKind: 'upscale' as const,
        jobModelName: 'Recover (SeedVR2-3B Q4)',
      };
      await openApp(
        page,
        scene(lang, true, {
          ...job,
          jobPhotos: 1,
          rows: { 1: { status: 'running', progress: 38 } },
        }),
      );
      await panel(page, lang);
      await expect(page.locator('.status-copy')).toBeVisible();
      await shot(page, `3-running-${lang}`);

      await openApp(
        page,
        scene(lang, true, {
          worker: 'ready',
          finished: true,
          photos: 1,
          outputs: {
            1: [
              {
                id: 'recover',
                label: 'Recover ×2',
                quality: 'Custom',
                seconds: 231,
                stages: [RECOVER],
              },
            ],
          },
        }),
      );
      await panel(page, lang);
      await page.getByRole('tab', { name: lang === 'en' ? /^Outputs/ : /^Ausgaben/ }).click();
      await shot(page, `4-done-${lang}`);
    });
  });
}
