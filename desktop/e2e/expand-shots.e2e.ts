import { test, type Page } from '@playwright/test';
import { isCompactLayout, openApp, showPane } from './app';
import { qwenMac16 } from './fixtures';
import type { Scenario } from './fake-host';

// Screenshots of the Expand (Labs) states for review; nothing is compared. Run with
// EXPAND_SHOTS_DIR set (the folder the pictures go to), otherwise the file does nothing.
const dir = process.env.EXPAND_SHOTS_DIR;
test.skip(!dir, 'EXPAND_SHOTS_DIR not set');

const sizes = {
  '1280x800': { width: 1280, height: 800 },
  '1024x700': { width: 1024, height: 700 },
};
const themes = ['dark', 'light'] as const;
const languages = ['en', 'de'] as const;

const base = (
  lang: 'en' | 'de',
  theme: 'dark' | 'light',
  extra: Partial<Scenario> = {},
  installed: string[] = ['flux2_klein_4b_q4_0', 'flux2_klein_4b_expand'],
  model = 'flux2_klein_4b_q4_0',
): Scenario => ({
  ...qwenMac16,
  installed,
  features: [...(qwenMac16.features ?? []), 'edit_mask', 'edit_references', 'edit_expand'],
  settings: {
    edit_model_id: model,
    edit_max_dimension: 512,
    expand: true,
    language: lang,
    appearance: theme,
  },
  ...extra,
});

async function shot(page: Page, combo: string, name: string): Promise<void> {
  await page.waitForTimeout(250);
  await page.screenshot({ path: `${dir}/${combo}/${name}.png` });
}

const expandLabel = (lang: string) => (lang === 'de' ? 'Erweitern…' : 'Expand…');

async function openBar(page: Page, lang: string): Promise<void> {
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: expandLabel(lang) }).click();
  if (await isCompactLayout(page)) await showPane(page, 'preview');
}

async function widen(page: Page, lang: string, factor: number): Promise<void> {
  const width = page.getByLabel(lang === 'de' ? 'Breite in Pixeln' : 'Width in pixels');
  const current = Number(await width.inputValue());
  await width.fill(String(Math.round(current * factor)));
  await width.press('Enter');
}

for (const [sizeName, viewport] of Object.entries(sizes)) {
  for (const theme of themes) {
    for (const lang of languages) {
      const combo = `${theme}-${lang}-${sizeName}`;
      test.describe(combo, () => {
        test.use({ colorScheme: theme, locale: lang === 'de' ? 'de-CH' : 'en-US' });

        test('bar, handles, chip, ready, running', async ({ page }) => {
          await page.setViewportSize(viewport);
          await openApp(page, base(lang, theme));
          if (await isCompactLayout(page)) await showPane(page, 'preview');
          await shot(page, combo, '0-photo-without-expand');
          await openBar(page, lang);
          await shot(page, combo, '1-bar-empty-hint');
          await widen(page, lang, 1.2);
          await page.waitForTimeout(400);
          await shot(page, combo, '2-bar-set-small');
          await widen(page, lang, 1.4);
          await page.waitForTimeout(400);
          await shot(page, combo, '3-bar-set-wide-view-half');
          await page
            .getByRole('slider', { name: lang === 'de' ? 'Rechte Kante' : 'Right edge' })
            .focus();
          await page.keyboard.press('ArrowRight');
          await shot(page, combo, '4-edge-readout');
          await page.getByRole('button', { name: lang === 'de' ? 'Fertig' : 'Done' }).click();
          await shot(page, combo, '5-chip-and-planned-result');
          await showPane(page, 'enhance');
          await shot(page, combo, '6-panel-chip-ready-status-bar');
          await page
            .getByRole('button', { name: lang === 'de' ? 'Erweitern' : 'Expand', exact: true })
            .last()
            .click();
          await page.waitForTimeout(600);
          await shot(page, combo, '7-running-or-done');
        });

        test('add-on missing', async ({ page }) => {
          await page.setViewportSize(viewport);
          await openApp(page, base(lang, theme, {}, ['flux2_klein_4b_q4_0']));
          await openBar(page, lang);
          await widen(page, lang, 1.25);
          await page.getByRole('button', { name: lang === 'de' ? 'Fertig' : 'Done' }).click();
          await showPane(page, 'enhance');
          await shot(page, combo, '8-download-76-mb-then-expand');
        });

        test('model cannot expand', async ({ page }) => {
          await page.setViewportSize(viewport);
          await openApp(
            page,
            base(
              lang,
              theme,
              {},
              ['qwen_edit_2511_q2_k', 'flux2_klein_4b_expand'],
              'qwen_edit_2511_q2_k',
            ),
          );
          await openBar(page, lang);
          await widen(page, lang, 1.25);
          await page.getByRole('button', { name: lang === 'de' ? 'Fertig' : 'Done' }).click();
          await showPane(page, 'enhance');
          await shot(page, combo, '9-model-cannot-expand-foot-line');
        });
      });
    }
  }
}
