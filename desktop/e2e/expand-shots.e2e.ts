import { test, type Page } from '@playwright/test';
import { isCompactLayout, openApp, showPane } from './app';
import { qwenMac16 } from './fixtures';
import type { Scenario } from './fake-host';

// Screenshots of the Expand (Labs) states for review; nothing is compared. Run with
// EXPAND_SHOTS_DIR set (the folder the pictures go to), otherwise the file does nothing.
// Expand is Edit › Mode = Expand: the section in the Enhance panel, the frame on the viewer.
const dir = process.env.EXPAND_SHOTS_DIR;
test.skip(!dir, 'EXPAND_SHOTS_DIR not set');

const sizes = {
  '1024x700': { width: 1024, height: 700 },
  '1440x900': { width: 1440, height: 900 },
};
const themes = ['dark', 'light'] as const;
const languages = ['en', 'de', 'zh-CN'] as const;
type Lang = (typeof languages)[number];

const words = {
  en: { expand: 'Expand', width: 'Width in pixels', right: 'Right edge' },
  de: { expand: 'Erweitern', width: 'Breite in Pixeln', right: 'Rechte Kante' },
  'zh-CN': { expand: '扩展', width: '宽度（像素）', right: '右边缘' },
} as const;

const base = (
  lang: Lang,
  theme: 'dark' | 'light',
  extra: Partial<Scenario> = {},
  installed: string[] = ['flux2_klein_4b_q4_0', 'flux2_klein_4b_expand'],
  model = 'flux2_klein_4b_q4_0',
  labs = true,
): Scenario => ({
  ...qwenMac16,
  installed,
  features: [...(qwenMac16.features ?? []), 'edit_mask', 'edit_references', 'edit_expand'],
  settings: {
    edit_model_id: model,
    edit_max_dimension: 512,
    expand: labs,
    language: lang,
    appearance: theme,
  },
  ...extra,
});

async function shot(page: Page, combo: string, name: string): Promise<void> {
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${dir}/${combo}/${name}.png` });
}
/** Wide layout: one picture. Single-page layout: the panel and the viewer. */
async function both(page: Page, combo: string, name: string): Promise<void> {
  if (await isCompactLayout(page)) {
    await showPane(page, 'enhance');
    await shot(page, combo, `${name}-panel`);
    await showPane(page, 'preview');
    await shot(page, combo, `${name}-viewer`);
    await showPane(page, 'enhance');
  } else await shot(page, combo, name);
}

async function chooseExpand(page: Page, lang: Lang): Promise<void> {
  await showPane(page, 'enhance');
  await page
    .locator('.mode-row')
    .getByRole('radio', { name: words[lang].expand, exact: true })
    .click();
}

async function widen(page: Page, lang: Lang, factor: number): Promise<void> {
  const width = page.getByLabel(words[lang].width);
  const current = Number(await width.inputValue());
  await width.fill(String(Math.round(current * factor)));
  await width.press('Enter');
}

for (const [sizeName, viewport] of Object.entries(sizes)) {
  for (const theme of themes) {
    for (const lang of languages) {
      const combo = `${theme}-${lang}-${sizeName}`;
      test.describe(combo, () => {
        test.use({
          colorScheme: theme,
          locale: lang === 'de' ? 'de-CH' : lang === 'zh-CN' ? 'zh-CN' : 'en-US',
        });

        test('change, expand empty, set, at the cap', async ({ page }) => {
          await page.setViewportSize(viewport);
          await openApp(page, base(lang, theme));
          await both(page, combo, '0-edit-mode-change');
          await chooseExpand(page, lang);
          await both(page, combo, '1-expand-empty');
          await page.locator('.expand-shape').selectOption('16:9');
          await page.waitForTimeout(400);
          await both(page, combo, '2-expand-16-9');
          await widen(page, lang, 1.3);
          await page.waitForTimeout(400);
          await both(page, combo, '3-expand-wide');
          if (await isCompactLayout(page)) await showPane(page, 'preview');
          await page.getByRole('slider', { name: words[lang].right }).focus();
          await page.keyboard.press('End');
          await both(page, combo, '4-at-the-cap');
        });

        test('add-on missing', async ({ page }) => {
          await page.setViewportSize(viewport);
          await openApp(page, base(lang, theme, {}, ['flux2_klein_4b_q4_0']));
          await chooseExpand(page, lang);
          await widen(page, lang, 1.25);
          await both(page, combo, '6-download-76-mb-then-expand');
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
          await chooseExpand(page, lang);
          await widen(page, lang, 1.25);
          await both(page, combo, '7-model-cannot-expand');
        });

        test('labs off', async ({ page }) => {
          await page.setViewportSize(viewport);
          await openApp(page, base(lang, theme, {}, undefined, undefined, false));
          await both(page, combo, '8-labs-off');
        });

        test('three photos in Expand mode', async ({ page }) => {
          await page.setViewportSize(viewport);
          await openApp(
            page,
            base(lang, theme, {
              photos: 3,
              settings: {
                edit_model_id: 'flux2_klein_4b_q4_0',
                edit_max_dimension: 512,
                expand: true,
                language: lang,
                appearance: theme,
                batch_mode: true,
              },
            }),
          );
          await both(page, combo, '9-three-photos-change');
          await chooseExpand(page, lang);
          await page.locator('.expand-shape').selectOption('4:3');
          await both(page, combo, '10-three-photos-expand');
        });
      });
    }
  }
}
