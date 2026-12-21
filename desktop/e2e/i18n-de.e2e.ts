import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { openApp } from './app';
import { emit, type Scenario } from './fake-host';
import { empty, faced, firstRun, objects, tape, withEdit, withOutputs } from './fixtures';

const AUDIT_DIR = process.env.DE_AUDIT_DIR ?? '';

interface LayoutIssue {
  state: string;
  kind: 'clipped-x' | 'clipped-y' | 'clipped-parent' | 'wrapped-control' | 'overlap';
  selector: string;
  text: string;
  detail: string;
}

function withGerman(scenario: Scenario, appearance: 'light' | 'dark'): Scenario {
  return {
    ...scenario,
    settings: {
      ...scenario.settings,
      language: 'de',
      appearance,
    },
  };
}

async function showPaneDe(page: Page, pane: 'media' | 'preview' | 'enhance'): Promise<void> {
  const label = { media: 'Medien', preview: 'Ansicht', enhance: 'Verbessern' }[pane];
  const button = page
    .getByRole('navigation', { name: 'Arbeitsbereich' })
    .getByRole('button', { name: label, exact: true });
  if (await button.isVisible()) await button.click();
}

async function scanLayout(page: Page, state: string): Promise<LayoutIssue[]> {
  return page.evaluate((stateName) => {
    const issues: LayoutIssue[] = [];
    const seen = new Set<string>();

    const describeEl = (el: Element): string => {
      const tag = el.tagName.toLowerCase();
      const cls =
        typeof el.className === 'string' && el.className.trim()
          ? '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.')
          : '';
      const role = el.getAttribute('role') ? `[role=${el.getAttribute('role')}]` : '';
      return `${tag}${cls}${role}`;
    };

    const isVisible = (el: Element): boolean => {
      const rect = el.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) return false;
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0)
        return false;
      if (el.closest('.sr-only, [aria-hidden="true"]')) return false;
      return true;
    };

    const vw = window.innerWidth;

    const candidates = document.querySelectorAll(
      'button, [role="tab"], [role="radio"], [role="menuitem"], [role="option"], label, .pill, .badge, .chip, .tab, .section-head, .pane-head h2, .fix-label, .fix-value, .foot-plan, .status-bar span, .status-bar button, .divider-labels span, .row-title, .row-sub, .setting-label, th, summary, legend, h1, h2, h3, h4, select',
    );

    for (const el of candidates) {
      if (!isVisible(el)) continue;
      const rawText = (el.textContent ?? '').replace(/\s+/g, ' ').trim();
      if (!rawText) continue;
      if (/\.(jpg|jpeg|png|mp4|mov|tiff|webp|dng|fits|safetensors|gguf)/i.test(rawText)) continue;
      if (rawText.startsWith('/Users/') || rawText.startsWith('/')) continue;

      const st = getComputedStyle(el);
      const rect = el.getBoundingClientRect();

      // 1a. Own horizontal clipping
      if (
        (st.overflowX === 'hidden' || st.overflowX === 'clip') &&
        el.scrollWidth > el.clientWidth + 2 &&
        el.clientWidth > 0
      ) {
        const key = `cx:${stateName}:${rawText}:${Math.round(el.clientWidth)}`;
        if (!seen.has(key)) {
          seen.add(key);
          issues.push({
            state: stateName,
            kind: 'clipped-x',
            selector: describeEl(el),
            text: rawText.slice(0, 100),
            detail: `scrollWidth=${el.scrollWidth} > clientWidth=${el.clientWidth}`,
          });
        }
      }

      // 1b. Clipped by viewport or any ancestor container (including .seg-inline / .enhance-pane overflow)
      if (rect.right > vw + 1) {
        const key = `vp:${stateName}:${rawText}`;
        if (!seen.has(key)) {
          seen.add(key);
          issues.push({
            state: stateName,
            kind: 'clipped-parent',
            selector: describeEl(el),
            text: rawText.slice(0, 100),
            detail: `rect.right=${Math.round(rect.right)} > viewport=${vw}`,
          });
        }
      } else {
        for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
          const pst = getComputedStyle(p);
          const isClipper =
            pst.overflowX === 'hidden' ||
            pst.overflowX === 'clip' ||
            p.classList.contains('enhance-pane') ||
            p.classList.contains('seg-inline') ||
            p.classList.contains('media-pane');
          if (isClipper) {
            const pr = p.getBoundingClientRect();
            if (pr.width > 0 && rect.right > pr.right + 2 && rect.left < pr.right) {
              const key = `cp:${stateName}:${rawText}:${describeEl(p)}`;
              if (!seen.has(key)) {
                seen.add(key);
                issues.push({
                  state: stateName,
                  kind: 'clipped-parent',
                  selector: `${describeEl(el)} inside ${describeEl(p)}`,
                  text: rawText.slice(0, 100),
                  detail: `el.right=${Math.round(rect.right)} > parent.right=${Math.round(pr.right)}`,
                });
              }
              break;
            }
          }
        }
      }

      // 1c. Vertical clipping
      if (
        (st.overflowY === 'hidden' || st.overflowY === 'clip') &&
        el.scrollHeight > el.clientHeight + 3 &&
        el.clientHeight > 0 &&
        !el.classList.contains('visually-hidden')
      ) {
        const key = `cy:${stateName}:${rawText}:${Math.round(el.clientHeight)}`;
        if (!seen.has(key)) {
          seen.add(key);
          issues.push({
            state: stateName,
            kind: 'clipped-y',
            selector: describeEl(el),
            text: rawText.slice(0, 100),
            detail: `scrollHeight=${el.scrollHeight} > clientHeight=${el.clientHeight}`,
          });
        }
      }

      // 1d. Unexpected wrapping inside compact single-line controls
      const isCompactControl =
        el.matches(
          '[role="tab"], [role="radio"], .pill, .badge, .chip, .seg button, .seg-inline button, .segmented button, .toolbar button, .workspace-nav button, .pane-head button, .fix-label, .fix-value, .status-bar button, .media-actions button, .sheet-nav button, .dialog-actions button',
        ) &&
        !el.closest(
          '.model-row, .recipe-card, .example-card, .library-row, .theme-cards, .theme-grid, .setup-theme-grid',
        ) &&
        !el.classList.contains('setup-theme-tile') &&
        !el.classList.contains('theme-card') &&
        !el.querySelector('.size-native-sub, svg, .theme-preview');

      if (isCompactControl && rect.height > 36 && rawText.length < 48) {
        const lineHeight = Number.parseFloat(st.lineHeight) || 18;
        if (rect.height > lineHeight * 1.85 + 10) {
          const key = `wr:${stateName}:${rawText}`;
          if (!seen.has(key)) {
            seen.add(key);
            issues.push({
              state: stateName,
              kind: 'wrapped-control',
              selector: describeEl(el),
              text: rawText.slice(0, 100),
              detail: `height=${Math.round(rect.height)}px (lineHeight=${Math.round(lineHeight)}px, width=${Math.round(rect.width)}px)`,
            });
          }
        }
      }
    }

    // 2. Check sibling overlaps in horizontal bars, headers, status bar, and fix rows
    const rows = document.querySelectorAll(
      '.status-bar, .pane-head, .toolbar, .workspace-nav, .fix-row, .sheet-head, .dialog-actions, .paint-bar, .compare-bar, .divider-labels, .seg-inline',
    );
    for (const row of rows) {
      if (!isVisible(row)) continue;
      const children = [...row.children].filter((c) => isVisible(c));
      for (let i = 0; i < children.length; i++) {
        for (let j = i + 1; j < children.length; j++) {
          const a = children[i].getBoundingClientRect();
          const b = children[j].getBoundingClientRect();
          const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (overlapX > 2 && overlapY > 2) {
            const ta = (children[i].textContent ?? '').replace(/\s+/g, ' ').trim().slice(0, 40);
            const tb = (children[j].textContent ?? '').replace(/\s+/g, ' ').trim().slice(0, 40);
            const key = `ov:${stateName}:${ta}|${tb}`;
            if (!seen.has(key)) {
              seen.add(key);
              issues.push({
                state: stateName,
                kind: 'overlap',
                selector: `${describeEl(row)} > ${describeEl(children[i])} vs ${describeEl(children[j])}`,
                text: `"${ta}" <-> "${tb}"`,
                detail: `overlap ${Math.round(overlapX)}x${Math.round(overlapY)}px`,
              });
            }
          }
        }
      }
    }

    return issues;
  }, state);
}

async function capture(
  page: Page,
  projectName: string,
  theme: 'light' | 'dark',
  state: string,
  allIssues: LayoutIssue[],
): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  const found = await scanLayout(page, state);
  allIssues.push(...found);
  if (AUDIT_DIR) {
    mkdirSync(AUDIT_DIR, { recursive: true });
    await page.screenshot({ path: join(AUDIT_DIR, `${projectName}-${theme}-${state}.png`) });
  }
}

for (const theme of ['dark', 'light'] as const) {
  test(`German UI layout audit (${theme})`, async ({ page }, testInfo) => {
    const projectName = testInfo.project.name;
    const fullAudit =
      Boolean(AUDIT_DIR) || projectName === 'chromium-1440' || projectName === 'webkit-1024';
    const allIssues: LayoutIssue[] = [];

    // 1. Main window (photo ready + outputs + Enhance panel)
    await openApp(page, withGerman(withOutputs, theme));
    await expect(page.locator('html')).toHaveAttribute('lang', 'de');
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    await capture(page, projectName, theme, '01-main-ready', allIssues);

    if (!fullAudit) return;

    // 2. Enhance panel focused
    await showPaneDe(page, 'enhance');
    await capture(page, projectName, theme, '02-enhance-photo', allIssues);

    // 3. Media more-actions menu & Clear dialog
    await showPaneDe(page, 'media');
    const moreBtn = page.getByRole('button', { name: 'Weitere Medienaktionen' });
    if (await moreBtn.isVisible()) {
      await moreBtn.click();
      await capture(page, projectName, theme, '03-media-menu', allIssues);
      await page.getByRole('menuitem', { name: 'Leeren', exact: true }).click();
      await expect(page.getByRole('dialog')).toBeVisible();
      await capture(page, projectName, theme, '04-dialog-clear', allIssues);
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog')).toHaveCount(0);
    }

    // 4. Outputs tab + Compare view (Slider + Boxes)
    const outputsTab = page.getByRole('tab', { name: /^Ausgaben/ });
    if (await outputsTab.isVisible()) {
      await outputsTab.click();
      await capture(page, projectName, theme, '05-outputs-tab', allIssues);
      const checks = page.getByRole('checkbox', { name: /Alpine lake 1\.jpg/ });
      if ((await checks.count()) >= 2) {
        await checks.nth(0).check();
        await checks.nth(1).check();
        const cmpBtn = page.getByRole('button', { name: 'Diese 2 vergleichen' });
        await expect(cmpBtn).toBeVisible();
        await cmpBtn.click();
        await page.waitForTimeout(150);
        await capture(page, projectName, theme, '06-compare-slider', allIssues);
        const boxesBtn = page.getByRole('radio', { name: 'Felder', exact: true });
        if (await boxesBtn.isVisible()) {
          await boxesBtn.click();
          await page.waitForTimeout(100);
          await capture(page, projectName, theme, '06b-compare-boxes', allIssues);
        }
      }
    }

    // 5. Settings sheet — ALL sections
    await page.getByRole('button', { name: 'Einstellungen', exact: true }).click();
    const settingsDialog = page.getByRole('dialog', { name: 'Einstellungen' });
    await expect(settingsDialog).toBeVisible();
    await capture(page, projectName, theme, '07-settings-general', allIssues);

    for (const [slug, tabName] of [
      ['appearance', 'Erscheinungsbild'],
      ['accessibility', 'Barrierefreiheit'],
      ['performance', 'Leistung'],
      ['benchmark', 'Benchmark'],
      ['storage', 'Speicher'],
      ['privacy', 'Datenschutz & Updates'],
    ] as const) {
      const navBtn = settingsDialog
        .getByRole('tab', { name: tabName, exact: true })
        .or(settingsDialog.getByRole('button', { name: tabName, exact: true }));
      if (await navBtn.first().isVisible()) {
        await navBtn.first().click();
        await page.waitForTimeout(80);
        await capture(page, projectName, theme, `07-settings-${slug}`, allIssues);
      }
    }
    await page.keyboard.press('Escape');
    await expect(settingsDialog).toHaveCount(0);

    // 6. About dialog
    await emit(page, 'native-menu-action', 'open_about');
    await expect(page.getByRole('dialog')).toBeVisible();
    await capture(page, projectName, theme, '08-dialog-about', allIssues);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);

    // 7. Model picker + Model library + Output sheet + Plan sheet + Recipes + Popovers
    await openApp(page, withGerman(faced, theme));
    await showPaneDe(page, 'enhance');
    const notNow = page.getByRole('button', { name: 'Nicht jetzt', exact: true });
    if (await notNow.isVisible()) await notNow.click();

    // Noise popover
    const noiseCb = page.getByRole('checkbox', { name: 'Rauschen', exact: true });
    if (await noiseCb.isVisible()) {
      await noiseCb.check();
      const noiseVal = noiseCb.locator('../..').locator('.fix-value');
      if (await noiseVal.isVisible()) {
        if ((await noiseVal.getAttribute('aria-expanded')) !== 'true') await noiseVal.click();
        await capture(page, projectName, theme, '09a-enhance-fixes-popover', allIssues);
        await page.keyboard.press('Escape');
      }
    }

    // Custom size popover
    const customSizeBtn = page.getByRole('radio', { name: /^(Benutzerdefiniert|Eigene)$/ });
    if (await customSizeBtn.isVisible()) {
      await customSizeBtn.click();
      await capture(page, projectName, theme, '09b-custom-size-popover', allIssues);
      await page.keyboard.press('Escape');
    }

    // Upscaler ModelPicker -> Model library
    const upscalerBtn = page.locator('.upscale-model-trigger');
    if (await upscalerBtn.isVisible()) {
      await upscalerBtn.click();
      await capture(page, projectName, theme, '09-model-picker-popover', allIssues);
      const allModels = page.getByRole('button', { name: /^Alle \d+ Modelle…$/ });
      if (await allModels.isVisible()) {
        await allModels.click();
        const libDialog = page.getByRole('dialog', { name: 'Modellbibliothek' });
        await expect(libDialog).toBeVisible();
        await capture(page, projectName, theme, '10-model-library', allIssues);
        await page.keyboard.press('Escape');
        await expect(libDialog).toHaveCount(0);
      } else {
        await page.keyboard.press('Escape');
      }
    }

    // Output sheet (popover group)
    const outputBtn = page.locator('.foot-output');
    if (await outputBtn.isVisible()) {
      await outputBtn.click();
      const outSheet = page.locator('.sheet:visible').first();
      await expect(outSheet).toBeVisible();
      await capture(page, projectName, theme, '11-output-sheet', allIssues);
      await page.keyboard.press('Escape');
      await expect(outSheet).toHaveCount(0);
    }

    // Plan / Advanced settings sheet (popover group)
    const planBtn = page.locator('.foot-plan');
    if (await planBtn.isVisible()) {
      await planBtn.click();
      const planSheet = page.locator('.sheet:visible').first();
      await expect(planSheet).toBeVisible();
      await capture(page, projectName, theme, '11b-plan-sheet', allIssues);
      await page.keyboard.press('Escape');
      await expect(planSheet).toHaveCount(0);
    }

    // Recipes menu + dialog
    const recipesBtn = page.locator('.recipes-trigger');
    if (await recipesBtn.isVisible()) {
      await recipesBtn.click();
      await capture(page, projectName, theme, '11c-recipes-menu', allIssues);
      const browse = page
        .getByRole('menuitem', { name: 'Rezepte durchsuchen…' })
        .or(page.getByRole('button', { name: 'Rezepte durchsuchen…' }));
      if (await browse.first().isVisible()) {
        await browse.first().click();
        const recDialog = page.getByRole('dialog');
        await expect(recDialog).toBeVisible();
        await capture(page, projectName, theme, '11d-recipes-dialog', allIssues);
        await page.keyboard.press('Escape');
        await expect(recDialog).toHaveCount(0);
      } else {
        await page.keyboard.press('Escape');
      }
    }

    // 8. Video Enhance panel
    await openApp(page, withGerman(tape, theme));
    await showPaneDe(page, 'enhance');
    await capture(page, projectName, theme, '12-enhance-video', allIssues);

    // 9. Edit mode Enhance panel (actually switch to Bearbeiten task)
    await openApp(page, withGerman(withEdit, theme));
    await showPaneDe(page, 'enhance');
    const editRadio = page.getByRole('radio', { name: 'Bearbeiten', exact: true });
    if (await editRadio.isVisible()) {
      await editRadio.click({ force: true });
      await page.waitForTimeout(100);
    }
    await capture(page, projectName, theme, '13-enhance-edit', allIssues);

    // 10. Paint bar (Remove objects)
    await openApp(page, withGerman(objects, theme));
    await showPaneDe(page, 'enhance');
    const notNow2 = page.getByRole('button', { name: 'Nicht jetzt', exact: true });
    if (await notNow2.isVisible()) await notNow2.click();
    const removeCb = page.getByRole('checkbox', { name: 'Objekte entfernen', exact: true });
    if (await removeCb.isVisible()) {
      await removeCb.check();
      await showPaneDe(page, 'preview');
      await capture(page, projectName, theme, '14-paint-bar', allIssues);
    }

    // 11. Empty state & First run welcome
    await openApp(page, withGerman(empty, theme));
    await capture(page, projectName, theme, '15-empty-state', allIssues);

    await openApp(page, withGerman(firstRun, theme));
    await capture(page, projectName, theme, '16-first-run-welcome', allIssues);

    if (AUDIT_DIR) {
      writeFileSync(
        join(AUDIT_DIR, `audit-${projectName}-${theme}.json`),
        JSON.stringify(allIssues, null, 2) + '\n',
        'utf8',
      );
    }

    // Fail CI if any German UI text clips or overlaps (ignore non-text canvas zoom "+" button)
    const textIssues = allIssues.filter((i) => i.text !== '+' && i.text !== '-');
    expect(textIssues, `German layout issues in ${projectName} (${theme})`).toEqual([]);
  });
}
