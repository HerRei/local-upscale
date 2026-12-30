import { expect, test, type Page } from '@playwright/test';
import { openApp } from './app';
import { emit, type Scenario } from './fake-host';
import { empty, faced, firstRun, tape, withEdit, withOutputs } from './fixtures';

interface LayoutIssue {
  state: string;
  kind: 'clipped-x' | 'clipped-y' | 'clipped-parent' | 'wrapped-control' | 'overlap';
  selector: string;
  text: string;
  detail: string;
}

function withChinese(scenario: Scenario, appearance: 'light' | 'dark'): Scenario {
  return {
    ...scenario,
    settings: {
      ...scenario.settings,
      language: 'zh-CN',
      appearance,
    },
  };
}

async function showPaneZh(page: Page, pane: 'media' | 'preview' | 'enhance'): Promise<void> {
  const label = { media: '媒体', preview: '查看器', enhance: '增强' }[pane];
  const button = page
    .getByRole('navigation', { name: '工作区' })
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

async function capture(page: Page, state: string, allIssues: LayoutIssue[]): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  allIssues.push(...(await scanLayout(page, state)));
}

for (const theme of ['dark', 'light'] as const) {
  test(`Simplified Chinese UI layout audit (${theme})`, async ({ page }, testInfo) => {
    const projectName = testInfo.project.name;
    const fullAudit = projectName === 'chromium-1440' || projectName === 'webkit-1024';
    const allIssues: LayoutIssue[] = [];

    // 1. Main window (photo ready + outputs + Enhance panel)
    await openApp(page, withChinese(withOutputs, theme));
    await expect(page.locator('html')).toHaveAttribute('lang', 'zh-Hans');
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    await capture(page, '01-main-ready', allIssues);

    // 2. Settings > General (verify machine-translated option labels + machineNote + layout)
    await page.getByRole('button', { name: '设置', exact: true }).click();
    const settingsDialog = page.getByRole('dialog', { name: '设置' });
    await expect(settingsDialog).toBeVisible();
    const langSelect = settingsDialog.locator('#settings-language');
    await expect(langSelect).toHaveValue('zh-CN');
    const optionTexts = await langSelect.locator('option').allTextContents();
    expect(optionTexts).toEqual([
      '系统默认',
      'English',
      'Deutsch (maschinell übersetzt)',
      '简体中文（机器翻译）',
      '日本語（機械翻訳）',
      'Русский',
    ]);
    await expect(settingsDialog.locator('#settings-language-machine-note')).toHaveText(
      '界面文本由机器翻译生成，部分措辞可能不准确。',
    );
    await expect(langSelect).toHaveAttribute(
      'aria-describedby',
      'settings-language-desc settings-language-machine-note',
    );
    await capture(page, '02-settings-general', allIssues);

    if (fullAudit) {
      for (const [slug, tabName] of [
        ['appearance', '外观'],
        ['performance', '性能'],
        ['benchmark', '基准测试'],
        ['storage', '存储'],
        ['privacy', '隐私与更新'],
      ] as const) {
        const navBtn = settingsDialog
          .getByRole('tab', { name: tabName, exact: true })
          .or(settingsDialog.getByRole('button', { name: tabName, exact: true }));
        if (await navBtn.first().isVisible()) {
          await navBtn.first().click();
          await page.waitForTimeout(80);
          await capture(page, `02-settings-${slug}`, allIssues);
        }
      }
    }
    await page.keyboard.press('Escape');
    await expect(settingsDialog).toHaveCount(0);

    if (fullAudit) {
      // 3. About dialog
      await emit(page, 'native-menu-action', 'open_about');
      await expect(page.getByRole('dialog')).toBeVisible();
      await capture(page, '03-dialog-about', allIssues);
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog')).toHaveCount(0);

      // 4. Enhance panel + Model library
      await openApp(page, withChinese(faced, theme));
      await showPaneZh(page, 'enhance');
      const notNow = page.getByRole('button', { name: '暂不', exact: true });
      if (await notNow.isVisible()) await notNow.click();
      await capture(page, '04-enhance-photo', allIssues);

      const upscalerBtn = page.locator('.upscale-model-trigger');
      if (await upscalerBtn.isVisible()) {
        await upscalerBtn.click();
        const allModels = page.getByRole('button', { name: /^全部 \d+ 个模型…$/ });
        if (await allModels.isVisible()) {
          await allModels.click();
          const libDialog = page.getByRole('dialog', { name: '模型库' });
          await expect(libDialog).toBeVisible();
          await capture(page, '05-model-library', allIssues);
          await page.keyboard.press('Escape');
          await expect(libDialog).toHaveCount(0);
        } else {
          await page.keyboard.press('Escape');
        }
      }

      // 5. Video Enhance + Edit Enhance + Empty state + First run
      await openApp(page, withChinese(tape, theme));
      await showPaneZh(page, 'enhance');
      await capture(page, '06-enhance-video', allIssues);

      await openApp(page, withChinese(withEdit, theme));
      await showPaneZh(page, 'enhance');
      const editRadio = page.getByRole('radio', { name: '编辑', exact: true });
      if (await editRadio.isVisible()) {
        await editRadio.click({ force: true });
        await page.waitForTimeout(100);
      }
      await capture(page, '07-enhance-edit', allIssues);

      await openApp(page, withChinese(empty, theme));
      await capture(page, '08-empty-state', allIssues);

      await openApp(page, withChinese(firstRun, theme));
      await capture(page, '09-first-run-welcome', allIssues);
    }

    const textIssues = allIssues.filter((i) => i.text !== '+' && i.text !== '-');
    expect(textIssues, `zh-CN layout issues in ${projectName} (${theme})`).toEqual([]);
  });
}
