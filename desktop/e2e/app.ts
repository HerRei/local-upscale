import { expect, type Locator, type Page } from '@playwright/test';
import { layoutFor } from '../src/lib/layoutMode';
import { installFakeHost, type Scenario } from './fake-host';

export type Pane = 'media' | 'preview' | 'enhance';

/**
 * Give the page scrollbars that take 15 px of width, as on Windows and Linux (macOS overlays
 * them). Set CLASSIC_SCROLLBARS=1 to run any suite this way on a Mac.
 */
export async function classicScrollbars(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const style = document.createElement('style');
    style.textContent =
      '::-webkit-scrollbar{width:15px;height:15px}::-webkit-scrollbar-thumb{background:#888}';
    document.addEventListener('DOMContentLoaded', () => document.head.append(style));
  });
}

/** Open the app against the fake host and wait until it has booted. */
export async function openApp(page: Page, scenario: Scenario): Promise<void> {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(String(error)));
  const forcedFont = process.env.E2E_FORCE_FONT as
    NonNullable<Scenario['settings']>['interface_font'] | undefined;
  const effectiveScenario: Scenario =
    forcedFont && !scenario.settings?.interface_font
      ? { ...scenario, settings: { ...scenario.settings, interface_font: forcedFont } }
      : scenario;
  await installFakeHost(page, effectiveScenario);
  if (process.env.CLASSIC_SCROLLBARS) await classicScrollbars(page);
  await page.goto('/');
  await expect(page.locator('.app-shell')).not.toHaveClass(/booting/);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(errors).toEqual([]);
}

/** True when the shell is in compact layout (Enhance drawer or single-page mode). */
export async function isCompactLayout(page: Page): Promise<boolean> {
  return page.evaluate(() => document.documentElement.getAttribute('data-layout') !== 'wide');
}

/** Wait until root `data-layout` reflects the current viewport width and UI scale. */
export async function waitForLayout(page: Page): Promise<void> {
  const { width, scale } = await page.evaluate(() => {
    const raw = getComputedStyle(document.querySelector('.app-shell') ?? document.documentElement)
      .getPropertyValue('--ui-scale')
      .trim();
    return { width: window.innerWidth, scale: Math.round((Number.parseFloat(raw) || 1) * 100) };
  });
  const expectedMode = layoutFor(width, scale).mode;
  await expect
    .poll(() => page.evaluate(() => document.documentElement.getAttribute('data-layout')))
    .toBe(expectedMode);
}

/** In compact layouts the panes switch behind the Workspace navigation. */
export async function showPane(page: Page, pane: Pane): Promise<void> {
  const label = { media: 'Media', preview: 'Viewer', enhance: 'Enhance' }[pane];
  await waitForLayout(page);
  const button = page
    .getByRole('navigation', { name: 'Workspace' })
    .getByRole('button', { name: label, exact: true });
  if (await button.isVisible()) await button.click();
}

/** The start buttons: the open file's under the viewer, the one for all under the file list. */
export const startOne = (page: Page) => page.locator('.start.scope-one');
export const startAll = (page: Page) => page.locator('.start.scope-all');

/** What stands beside a start button: a download that comes first. */
export const startNote = (page: Page, scope: 'one' | 'all' = 'one') =>
  page.locator(`.start.scope-${scope} ~ .start-note`);

/** The start button once its note names the download (of `size`). */
export async function startWithDownload(
  page: Page,
  size = '',
  scope: 'one' | 'all' = 'one',
): Promise<Locator> {
  // The bottom bar has room for the size alone.
  const amount = size ? size.replace(/\./g, '\\.') : '.+';
  await expect(startNote(page, scope)).toHaveText(
    new RegExp(`^(Downloads ${amount} first\\.|↓ ${amount})$`),
  );
  return scope === 'all' ? startAll(page) : startOne(page);
}

/**
 * The plan line, e.g. `Upscale 4× → Noise`. The foot's Advanced settings row shows only the
 * number of steps and carries the plan in its title.
 */
export const planText = (page: Page) => page.locator('.foot-plan').getAttribute('title');

/** The Content row's button; it opens the app's own Content menu (GUI check 18 Dec, item 1). */
export const contentButton = (page: Page | Locator) =>
  page.getByRole('button', { name: /^Content,/ });

/** Chooses a Content value (`Photo`, `Illustration`, …) from its menu. */
export async function chooseContent(page: Page, name: RegExp): Promise<void> {
  await contentButton(page).click();
  await page.getByRole('menu', { name: 'Content' }).getByRole('menuitemradio', { name }).click();
}

/** WCAG contrast of an element's text against the backgrounds it is drawn on. */
export const contrastOnPage = (locator: Locator) =>
  locator.evaluate((element) => {
    const rgba = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
    const layers: number[][] = [];
    for (let node: Element | null = element; node; node = node.parentElement) {
      const [r, g, b, a = 1] = rgba(getComputedStyle(node).backgroundColor);
      if (a > 0) layers.push([r, g, b, a]);
      if (a >= 1) break;
    }
    let back = [0, 0, 0];
    for (const [r, g, b, a] of layers.reverse())
      back = [r * a + back[0] * (1 - a), g * a + back[1] * (1 - a), b * a + back[2] * (1 - a)];
    const style = getComputedStyle(element);
    const [fr, fg, fb, fa = 1] = rgba(style.color);
    const alpha = fa * Number(style.opacity);
    const fore = [fr, fg, fb].map((c, i) => c * alpha + back[i] * (1 - alpha));
    const lum = (rgb: number[]) =>
      rgb
        .map((c) => c / 255)
        .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
        .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    const [hi, lo] = [lum(fore), lum(back)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  });

/**
 * Opens the Model library from the Upscaler row: opens its shared ModelPicker popover
 * and clicks `All N models…`.
 */
export async function openUpscalerLibrary(page: Page): Promise<void> {
  const trigger = page
    .getByRole('region', { name: 'Upscale' })
    .getByRole('button', { name: /^Upscale model/ });
  await trigger.click();
  const all = page
    .getByRole('group', { name: 'Upscale model options' })
    .getByRole('button', { name: /^All \d+ models…$/ });
  await all.click();
}
