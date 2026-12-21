import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import type { Scenario } from './fake-host';
import { editRecipes, ready } from './fixtures';

const SHOT_DIR = process.env.RECIPES_AUDIT_SHOTS ?? '';

interface LayoutViolation {
  state: string;
  kind:
    | 'text-overflow'
    | 'outside-container'
    | 'sibling-overlap'
    | 'clipped-control'
    | 'sheet-overlap'
    | 'outside-viewport'
    | 'footer-overlap'
    | 'alignment';
  selector: string;
  text: string;
  detail: string;
}

async function maybeShot(page: Page, name: string): Promise<void> {
  if (!SHOT_DIR) return;
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: join(SHOT_DIR, `${name}.png`) });
}

function localized(scenario: Scenario, lang: 'en' | 'de', appearance: 'dark' | 'light'): Scenario {
  return {
    ...scenario,
    settings: {
      ...(scenario.settings ?? {}),
      language: lang,
      appearance,
    },
  };
}

async function showEnhance(page: Page, lang: 'en' | 'de'): Promise<void> {
  if (lang === 'en') {
    await showPane(page, 'enhance');
  } else {
    const button = page
      .getByRole('navigation', { name: 'Arbeitsbereich' })
      .getByRole('button', { name: 'Verbessern', exact: true });
    if (await button.isVisible()) await button.click();
  }
  const dismiss = page.getByRole('button', { name: lang === 'en' ? 'Not now' : 'Später' });
  if (await dismiss.isVisible()) await dismiss.click();
}

async function openRecipes(page: Page, lang: 'en' | 'de'): Promise<Locator> {
  const trigger = page.getByRole('button', {
    name: lang === 'en' ? 'Recipes' : 'Rezepte',
    exact: true,
  });
  await trigger.click();
  await page
    .getByRole('button', {
      name: lang === 'en' ? 'Browse recipes…' : 'Rezepte durchsuchen…',
    })
    .click();
  const dialog = page.getByRole('dialog', { name: lang === 'en' ? 'Recipes' : 'Rezepte' });
  await expect(dialog).toBeVisible();
  return dialog;
}

async function auditRecipesLayout(page: Page, state: string): Promise<LayoutViolation[]> {
  return page.evaluate((stateName) => {
    const dialog = document.querySelector<HTMLElement>('.sheet[role="dialog"]');
    if (!dialog) {
      return [
        {
          state: stateName,
          kind: 'outside-viewport' as const,
          selector: '.sheet',
          text: '',
          detail: 'Recipes dialog not found',
        },
      ];
    }

    const violations: LayoutViolation[] = [];
    const seen = new Set<string>();
    const add = (v: LayoutViolation) => {
      const key = `${v.kind}|${v.selector}|${v.text.slice(0, 60)}|${v.detail.slice(0, 60)}`;
      if (!seen.has(key)) {
        seen.add(key);
        violations.push(v);
      }
    };

    const describe = (el: Element): string => {
      const tag = el.tagName.toLowerCase();
      const cls =
        typeof el.className === 'string' && el.className.trim()
          ? '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.')
          : '';
      return `${tag}${cls}`;
    };

    const textOf = (el: Element): string => (el.textContent ?? '').replace(/\s+/g, ' ').trim();

    const isVisible = (el: Element): boolean => {
      if (el.closest('[hidden], [aria-hidden="true"], .visually-hidden, .sr-only')) return false;
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0)
        return false;
      const r = el.getBoundingClientRect();
      return r.width >= 1 && r.height >= 1;
    };

    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const dialogRect = dialog.getBoundingClientRect();

    // 0. Dialog must fit inside the viewport.
    if (
      dialogRect.left < -1 ||
      dialogRect.top < -1 ||
      dialogRect.right > vw + 1 ||
      dialogRect.bottom > vh + 1
    ) {
      add({
        state: stateName,
        kind: 'outside-viewport',
        selector: '.sheet',
        text: '',
        detail: `sheet [${Math.round(dialogRect.left)},${Math.round(dialogRect.top)},${Math.round(dialogRect.right)},${Math.round(dialogRect.bottom)}] exceeds viewport ${vw}x${vh}`,
      });
    }

    // 1. Direct children of .sheet (head, error banner, body) must never overlap vertically.
    const sheetChildren = [...dialog.children].filter(isVisible);
    for (let i = 0; i < sheetChildren.length; i++) {
      const a = sheetChildren[i];
      const ar = a.getBoundingClientRect();
      let aVisualBottom = ar.bottom;
      for (const child of a.querySelectorAll('*')) {
        if (!isVisible(child)) continue;
        if (child.closest('.help-tip-text, .pop')) continue;
        const cr = child.getBoundingClientRect();
        if (cr.bottom > aVisualBottom && getComputedStyle(a).overflowY === 'visible') {
          aVisualBottom = cr.bottom;
        }
      }
      for (let j = i + 1; j < sheetChildren.length; j++) {
        const b = sheetChildren[j];
        const br = b.getBoundingClientRect();
        if (aVisualBottom > br.top + 1 && ar.top < br.bottom - 1) {
          add({
            state: stateName,
            kind: 'sheet-overlap',
            selector: `${describe(a)} vs ${describe(b)}`,
            text: textOf(a).slice(0, 80),
            detail: `bottom=${Math.round(aVisualBottom)} overlaps top=${Math.round(br.top)}`,
          });
        }
      }
    }

    // 2. Panes inside .sheet-body must stay inside .sheet and not overflow horizontally.
    for (const paneSelector of ['.rail', '.list', '.recipes-rows', '.detail', '.detail-scroll']) {
      const pane = dialog.querySelector<HTMLElement>(paneSelector);
      if (!pane || !isVisible(pane)) continue;
      const pr = pane.getBoundingClientRect();
      if (pr.right > dialogRect.right + 1 || pr.right > vw + 1) {
        add({
          state: stateName,
          kind: 'outside-container',
          selector: paneSelector,
          text: textOf(pane).slice(0, 50),
          detail: `pane right=${Math.round(pr.right)} > dialog right=${Math.round(dialogRect.right)}`,
        });
      }
      if (pane.scrollWidth > pane.clientWidth + 2) {
        add({
          state: stateName,
          kind: 'outside-container',
          selector: paneSelector,
          text: '',
          detail: `pane horizontal overflow scrollWidth=${pane.scrollWidth} > clientWidth=${pane.clientWidth}`,
        });
      }
    }

    // 3. Sticky/docked action footer geometry & non-overlap check.
    const detail = dialog.querySelector<HTMLElement>('.detail');
    const actions = detail?.querySelector<HTMLElement>('.actions');
    if (detail && actions && isVisible(detail) && isVisible(actions)) {
      const dr = detail.getBoundingClientRect();
      const ar = actions.getBoundingClientRect();
      const ast = getComputedStyle(actions);

      if (Math.abs(ar.left - dr.left) > 1.5 || Math.abs(ar.right - dr.right) > 1.5) {
        add({
          state: stateName,
          kind: 'footer-overlap',
          selector: '.detail .actions',
          text: textOf(actions).slice(0, 60),
          detail: `footer [${Math.round(ar.left)},${Math.round(ar.right)}] does not span .detail [${Math.round(dr.left)},${Math.round(dr.right)}]`,
        });
      }
      if (parseFloat(ast.borderTopWidth) < 1) {
        add({
          state: stateName,
          kind: 'footer-overlap',
          selector: '.detail .actions',
          text: '',
          detail: `footer missing clear top edge (borderTopWidth=${ast.borderTopWidth})`,
        });
      }
      if (ast.backgroundColor === 'rgba(0, 0, 0, 0)' || ast.backgroundColor === 'transparent') {
        add({
          state: stateName,
          kind: 'footer-overlap',
          selector: '.detail .actions',
          text: '',
          detail: 'footer background is transparent',
        });
      }

      // Check that no visible content block overlaps the footer box.
      const scrollHost = detail.querySelector<HTMLElement>('.detail-scroll');
      if (scrollHost && isVisible(scrollHost)) {
        const sr = scrollHost.getBoundingClientRect();
        if (sr.bottom > ar.top + 1.5) {
          add({
            state: stateName,
            kind: 'footer-overlap',
            selector: '.detail-scroll vs .actions',
            text: '',
            detail: `scroll area bottom=${Math.round(sr.bottom)} overlaps footer top=${Math.round(ar.top)}`,
          });
        }
      } else {
        // Without a dedicated scroll container, check if any visible content sibling intersects .actions.
        for (const child of detail.children) {
          if (child === actions || !isVisible(child)) continue;
          const cr = child.getBoundingClientRect();
          if (cr.bottom > ar.top + 1.5 && cr.top < ar.bottom - 1.5) {
            add({
              state: stateName,
              kind: 'footer-overlap',
              selector: `${describe(child)} vs .actions`,
              text: textOf(child).slice(0, 60),
              detail: `content bottom=${Math.round(cr.bottom)} overlaps footer top=${Math.round(ar.top)}`,
            });
          }
        }
      }
    }

    // 4. Container bounds check.
    const containers: [string, string][] = [
      ['.sheet-head', 'h2, .sheet-right, button'],
      ['.recipes-search', 'input'],
      ['.recipes-list .row', '.name, .role, .right'],
      ['.recipe-step', '.recipe-step-num, .recipe-step-name, .recipe-step-model'],
      ['.kv > div', 'dt, dd'],
      [
        '.detail',
        '.recipe-detail-title, .example, .example-frame, .example-switch, .model-description, .recipe-steps, .kv, .recipe-download, .actions button, .recipe-secondary-actions button',
      ],
    ];

    const isScrolledOut = (el: Element): boolean => {
      const scroller = el.closest('.recipes-rows, .detail-scroll, .detail, .rail');
      if (!scroller) return false;
      const sr = scroller.getBoundingClientRect();
      const er = el.getBoundingClientRect();
      return er.bottom < sr.top - 1 || er.top > sr.bottom + 1;
    };

    for (const [parentSel, childSel] of containers) {
      for (const parent of dialog.querySelectorAll<HTMLElement>(parentSel)) {
        if (!isVisible(parent) || isScrolledOut(parent)) continue;
        const pr = parent.getBoundingClientRect();
        for (const child of parent.querySelectorAll<HTMLElement>(childSel)) {
          if (!isVisible(child) || isScrolledOut(child)) continue;
          if (child.closest('.help-tip-text, .pop')) continue;
          const cr = child.getBoundingClientRect();
          if (cr.right > pr.right + 1.5 || cr.left < pr.left - 1.5) {
            add({
              state: stateName,
              kind: 'outside-container',
              selector: `${describe(parent)} > ${describe(child)}`,
              text: textOf(child).slice(0, 80),
              detail: `child [${Math.round(cr.left)},${Math.round(cr.right)}] outside ${describe(parent)} [${Math.round(pr.left)},${Math.round(pr.right)}]`,
            });
          }
        }
      }
    }

    // 5. Text overflow / clipped controls.
    const textEls = dialog.querySelectorAll<HTMLElement>(
      'h2, h3, p, span, b, small, dt, dd, button, a, label, .name, .role, .recipe-download',
    );
    for (const el of textEls) {
      if (!isVisible(el) || isScrolledOut(el)) continue;
      if (el.closest('.help-tip-text, .pop, .compare-line, .divider-labels')) continue;
      const txt = textOf(el);
      if (!txt || el.clientWidth === 0) continue;
      const st = getComputedStyle(el);
      const hasEllipsis =
        st.textOverflow === 'ellipsis' && (st.overflowX === 'hidden' || st.overflowX === 'clip');
      const isScrollable = st.overflowX === 'auto' || st.overflowX === 'scroll';
      if (el.scrollWidth > el.clientWidth + 2 && !hasEllipsis && !isScrollable) {
        const isControl = el.tagName === 'BUTTON' || el.tagName === 'A';
        add({
          state: stateName,
          kind: isControl ? 'clipped-control' : 'text-overflow',
          selector: describe(el),
          text: txt.slice(0, 80),
          detail: `scrollWidth=${el.scrollWidth} > clientWidth=${el.clientWidth} (text-overflow=${st.textOverflow}, overflowX=${st.overflowX})`,
        });
      }
      if ((el.tagName === 'BUTTON' || el.tagName === 'A') && el.closest('.actions, .sheet-head')) {
        const er = el.getBoundingClientRect();
        if (er.right > dialogRect.right + 1 || er.right > vw + 1) {
          add({
            state: stateName,
            kind: 'clipped-control',
            selector: describe(el),
            text: txt.slice(0, 80),
            detail: `button right=${Math.round(er.right)} exceeds dialog right=${Math.round(dialogRect.right)}`,
          });
        }
      }
    }

    // 6. Sibling overlap check.
    const siblingGroups = dialog.querySelectorAll<HTMLElement>(
      '.sheet-head, .example-bar, .recipes-list .row, .recipe-step, .kv > div, .actions .pair, .recipe-secondary-actions',
    );
    for (const group of siblingGroups) {
      if (!isVisible(group) || isScrolledOut(group)) continue;
      const kids = [...group.children].filter(
        (k) => isVisible(k) && textOf(k).length > 0 && !k.closest('.help-tip-text, .pop'),
      );
      for (let i = 0; i < kids.length; i++) {
        const ar = kids[i].getBoundingClientRect();
        for (let j = i + 1; j < kids.length; j++) {
          const br = kids[j].getBoundingClientRect();
          const overlapX = Math.min(ar.right, br.right) - Math.max(ar.left, br.left);
          const overlapY = Math.min(ar.bottom, br.bottom) - Math.max(ar.top, br.top);
          if (overlapX > 1.5 && overlapY > 1.5) {
            add({
              state: stateName,
              kind: 'sibling-overlap',
              selector: `${describe(group)} (${describe(kids[i])} vs ${describe(kids[j])})`,
              text: `"${textOf(kids[i]).slice(0, 35)}" / "${textOf(kids[j]).slice(0, 35)}"`,
              detail: `overlap ${Math.round(overlapX)}x${Math.round(overlapY)}px`,
            });
          }
        }
      }
    }

    // 7. Left-edge alignment in list (search input vs row title).
    const searchInput = dialog.querySelector<HTMLElement>('.recipes-search input');
    const firstRowName = dialog.querySelector<HTMLElement>('.recipes-rows .row .name');
    if (searchInput && firstRowName && isVisible(searchInput) && isVisible(firstRowName)) {
      const sl = searchInput.getBoundingClientRect().left;
      const rl = firstRowName.getBoundingClientRect().left;
      if (Math.abs(sl - rl) > 1.5) {
        add({
          state: stateName,
          kind: 'alignment',
          selector: '.recipes-search input vs .row .name',
          text: '',
          detail: `left edges differ: search=${Math.round(sl)} vs row=${Math.round(rl)}`,
        });
      }
    }

    return violations;
  }, state);
}

const makeRecipe = (id: string, name: string, extra: Record<string, unknown> = {}) => ({
  id,
  name,
  task: 'upscale',
  model_id: 'localsr_quick_x4_v1',
  output_scale: 4,
  tile_size: 256,
  halo: 32,
  precision: 'fp16',
  safe_memory: false,
  quality: 'quick',
  output_format: 'png',
  ...extra,
});

const richRecipesScenario: Scenario = {
  ...editRecipes,
  features: [
    ...(editRecipes.features ?? []),
    'image_multi_fix',
    'image_background_removal',
    'image_faces',
    'image_lowlight',
  ],
  recipes: [
    makeRecipe('pinned-long', 'Archival 1978 family vacation slides — full print restoration', {
      output_scale: 2,
      quality: 'best',
      fixes: ['jpeg', 'noise', 'blur', 'colour'],
      stages: [
        { kind: 'deblock', model_id: 'fbcnn_color', fix: 'jpeg' },
        { kind: 'denoise', model_id: 'scunet_color', fix: 'noise' },
        { kind: 'deblur', model_id: 'nafnet_gopro', fix: 'blur' },
        { kind: 'colorize', model_id: 'ddcolor', fix: 'colour' },
        { kind: 'upscale', model_id: 'realplksr_nomoswebphoto_x4' },
      ],
      step_stages: [{ step: 'remove_background', model_id: 'birefnet_general' }],
    }),
    ...(editRecipes.recipes ?? []),
    makeRecipe('custom-ckpt', 'My custom checkpoint without file', {
      model_id: '__custom__',
      custom_model_path: '',
      quality: 'custom',
    }),
  ],
  settings: {
    ...(editRecipes.settings ?? {}),
    recipe_pins: ['pinned-long'],
  },
};

test.describe('Recipes library layout & consistency guard', () => {
  test('Old scan detail pane: full-width non-overlapping footer, uniform rhythm, one description size, aligned step & Quality columns', async ({
    page,
  }, testInfo) => {
    for (const [lang, appearance] of [
      ['en', 'light'],
      ['en', 'dark'],
      ['de', 'light'],
      ['de', 'dark'],
    ] as const) {
      await openApp(page, localized({ ...ready, recipes: [] }, lang, appearance));
      await showEnhance(page, lang);
      const dialog = await openRecipes(page, lang);

      const oldScanName = lang === 'en' ? 'Old scan' : 'Alter Scan';
      await dialog.locator('.recipes-rows .row', { hasText: oldScanName }).click();
      await expect(dialog.locator('.detail h3')).toContainText(oldScanName);

      await maybeShot(page, `${testInfo.project.name}-${lang}-${appearance}-old-scan-top`);

      // Top scroll state must pass every layout/footer/overflow check.
      const topViolations = await auditRecipesLayout(
        page,
        `${testInfo.project.name}-${lang}-${appearance}:old-scan-top`,
      );
      expect(topViolations, JSON.stringify(topViolations, null, 2)).toEqual([]);

      // Measure footer, scroll-to-bottom visibility, description sizes, vertical rhythm, and step/Quality column alignment.
      const metrics = await dialog.evaluate((root) => {
        const detail = root.querySelector<HTMLElement>('.detail')!;
        const scrollArea = detail.querySelector<HTMLElement>('.detail-scroll') ?? detail;
        const actions = detail.querySelector<HTMLElement>('.actions')!;

        // 1. Check bottom scroll: last content item (.recipe-download) must sit cleanly above .actions with breathing room.
        scrollArea.scrollTop = scrollArea.scrollHeight;
        const actionsRect = actions.getBoundingClientRect();
        const detailRect = detail.getBoundingClientRect();
        const downloadEl = detail.querySelector<HTMLElement>('.recipe-download')!;
        const downloadRectAtBottom = downloadEl.getBoundingClientRect();

        // Reset scroll to top for rhythm & alignment measurements.
        scrollArea.scrollTop = 0;

        // 2. Description paragraphs: all must share one font-size and line-height.
        const descEls = [
          ...detail.querySelectorAll<HTMLElement>(
            '.detail-copy > p, .model-description, .detail > p.role, .detail-scroll > p.role',
          ),
        ];
        const descFontSizes = descEls.map((el) => parseFloat(getComputedStyle(el).fontSize));
        const descLineHeights = descEls.map((el) => parseFloat(getComputedStyle(el).lineHeight));

        // 3. Example internal gaps: picture -> switch bar vs switch bar -> caption bar.
        const example = detail.querySelector<HTMLElement>('.example')!;
        const exampleKids = [...example.children].filter(
          (el) => el.getBoundingClientRect().height > 0,
        );
        const exampleGaps: number[] = [];
        for (let i = 1; i < exampleKids.length; i++) {
          const prev = exampleKids[i - 1].getBoundingClientRect();
          const next = exampleKids[i].getBoundingClientRect();
          exampleGaps.push(Math.round((next.top - prev.bottom) * 10) / 10);
        }

        // 4. Inter-block gaps between direct content blocks (excluding .actions).
        const blockContainer = detail.querySelector<HTMLElement>('.detail-scroll') ?? detail;
        const blocks = [...blockContainer.children].filter(
          (el) => el !== actions && el.getBoundingClientRect().height > 0,
        );
        const blockGaps: { between: string; gap: number }[] = [];
        for (let i = 1; i < blocks.length; i++) {
          const prev = blocks[i - 1];
          const next = blocks[i];
          const gap =
            Math.round(
              (next.getBoundingClientRect().top - prev.getBoundingClientRect().bottom) * 10,
            ) / 10;
          blockGaps.push({
            between: `${prev.className || prev.tagName} -> ${next.className || next.tagName}`,
            gap,
          });
        }

        // 5. Intra-block paragraph gaps inside description (if grouped in .detail-copy).
        const copyBlock = detail.querySelector<HTMLElement>('.detail-copy');
        const copyGaps: number[] = [];
        if (copyBlock) {
          const paras = [...copyBlock.children];
          for (let i = 1; i < paras.length; i++) {
            const gap =
              Math.round(
                (paras[i].getBoundingClientRect().top -
                  paras[i - 1].getBoundingClientRect().bottom) *
                  10,
              ) / 10;
            copyGaps.push(gap);
          }
        }

        // 6. Step line alignment with Quality box below.
        const stepNum = detail.querySelector<HTMLElement>('.recipe-step-num')!;
        const stepModel = detail.querySelector<HTMLElement>('.recipe-step-model')!;
        const kvDt = detail.querySelector<HTMLElement>('.kv.recipe-kv dt')!;
        const kvDd = detail.querySelector<HTMLElement>('.kv.recipe-kv dd')!;

        return {
          footerLeftDelta: Math.abs(actionsRect.left - detailRect.left),
          footerRightDelta: Math.abs(actionsRect.right - detailRect.right),
          downloadClearanceAtBottom: Math.round(actionsRect.top - downloadRectAtBottom.bottom),
          descCount: descEls.length,
          descFontSizes,
          descLineHeights,
          exampleGaps,
          blockGaps,
          copyGaps,
          stepNumLeft: Math.round(stepNum.getBoundingClientRect().left * 10) / 10,
          kvDtLeft: Math.round(kvDt.getBoundingClientRect().left * 10) / 10,
          stepModelLeft: Math.round(stepModel.getBoundingClientRect().left * 10) / 10,
          kvDdLeft: Math.round(kvDd.getBoundingClientRect().left * 10) / 10,
        };
      });

      // Capture scrolled-to-bottom screenshot too.
      await dialog.evaluate((root) => {
        const scroller =
          root.querySelector<HTMLElement>('.detail-scroll') ??
          root.querySelector<HTMLElement>('.detail');
        if (scroller) scroller.scrollTop = scroller.scrollHeight;
      });
      await maybeShot(page, `${testInfo.project.name}-${lang}-${appearance}-old-scan-bottom`);

      // Footer spans full width of .detail and leaves clear space above it at bottom scroll.
      expect(
        metrics.footerLeftDelta,
        'footer left edge must flush with .detail',
      ).toBeLessThanOrEqual(1.5);
      expect(
        metrics.footerRightDelta,
        'footer right edge must flush with .detail',
      ).toBeLessThanOrEqual(1.5);
      expect(
        metrics.downloadClearanceAtBottom,
        'last content line must not be hidden under footer at bottom scroll',
      ).toBeGreaterThanOrEqual(8);

      // All 3 Old scan description paragraphs use ONE font size and ONE line height.
      expect(metrics.descCount).toBe(3);
      expect(
        new Set(metrics.descFontSizes).size,
        `description paragraphs use mixed font sizes: ${JSON.stringify(metrics.descFontSizes)}`,
      ).toBe(1);
      expect(
        new Set(metrics.descLineHeights).size,
        `description paragraphs use mixed line heights: ${JSON.stringify(metrics.descLineHeights)}`,
      ).toBe(1);

      // Example internal gaps (picture -> switch vs switch -> caption) are equal.
      expect(metrics.exampleGaps.length).toBe(2);
      expect(
        Math.abs(metrics.exampleGaps[0] - metrics.exampleGaps[1]),
        `example internal gaps differ: ${JSON.stringify(metrics.exampleGaps)}`,
      ).toBeLessThanOrEqual(1.5);

      // All inter-block gaps in detail pane are equal and strictly larger than intra-block gaps.
      const gapValues = metrics.blockGaps.map((g) => g.gap);
      const minBlockGap = Math.min(...gapValues);
      const maxBlockGap = Math.max(...gapValues);
      expect(
        maxBlockGap - minBlockGap,
        `uneven inter-block gaps: ${JSON.stringify(metrics.blockGaps)}`,
      ).toBeLessThanOrEqual(1.5);
      expect(
        metrics.copyGaps.length,
        'description paragraphs should sit inside one grouped block (.detail-copy)',
      ).toBe(2);
      for (const innerGap of metrics.copyGaps) {
        expect(
          innerGap,
          `intra-block paragraph gap (${innerGap}px) must be smaller than block gap (${minBlockGap}px)`,
        ).toBeLessThan(minBlockGap);
      }
      expect(
        metrics.exampleGaps[0],
        `intra-block example gap (${metrics.exampleGaps[0]}px) must be smaller than block gap (${minBlockGap}px)`,
      ).toBeLessThan(minBlockGap);

      // Step line columns align with Quality box columns underneath.
      expect(
        Math.abs(metrics.stepNumLeft - metrics.kvDtLeft),
        `step number left (${metrics.stepNumLeft}) does not align with Quality dt left (${metrics.kvDtLeft})`,
      ).toBeLessThanOrEqual(1.5);
      expect(
        Math.abs(metrics.stepModelLeft - metrics.kvDdLeft),
        `step model left (${metrics.stepModelLeft}) does not align with Quality dd left (${metrics.kvDdLeft})`,
      ).toBeLessThanOrEqual(1.5);
    }
  });

  test('Recipes example slider matches the main viewer divider, handle, hit strip, and labels', async ({
    page,
  }) => {
    const splitScenario: Scenario = {
      ...ready,
      photos: 1,
      pairs: true,
      finished: true,
      outputs: { 1: [{ id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 9 }] },
      settings: { ...(ready.settings ?? {}), appearance: 'light' },
    };
    await openApp(page, splitScenario);
    await showPane(page, 'preview');

    const viewerLine = page.locator('.preview-pane .compare-line');
    const viewerLabel = page.locator('.preview-pane .divider-labels > span').first();
    await expect(viewerLine).toBeVisible();

    const viewerMetrics = await viewerLine.evaluate((line) => {
      const handle = line.querySelector('.compare-handle')!;
      const rule = line.querySelector('.compare-line-rule')!;
      return {
        hitWidth: Math.round(line.getBoundingClientRect().width),
        ruleWidth: Math.round(rule.getBoundingClientRect().width),
        handleWidth: Math.round(handle.getBoundingClientRect().width),
        handleHeight: Math.round(handle.getBoundingClientRect().height),
        handleFontSize: getComputedStyle(handle).fontSize,
        handleBg: getComputedStyle(handle).backgroundColor,
        handleBorder: getComputedStyle(handle).borderColor,
      };
    });
    const viewerLabelFont = await viewerLabel.evaluate((el) => getComputedStyle(el).fontSize);

    await showEnhance(page, 'en');
    const dialog = await openRecipes(page, 'en');
    await dialog.locator('.recipes-rows .row', { hasText: 'Old scan' }).click();

    const exampleLine = dialog.locator('.example-frame .compare-line');
    const exampleLabel = dialog.locator('.example-frame .divider-labels > span').first();
    await expect(exampleLine).toBeVisible();

    const exampleMetrics = await exampleLine.evaluate((line) => {
      const handle = line.querySelector('.compare-handle')!;
      const rule = line.querySelector('.compare-line-rule')!;
      return {
        hitWidth: Math.round(line.getBoundingClientRect().width),
        ruleWidth: Math.round(rule.getBoundingClientRect().width),
        handleWidth: Math.round(handle.getBoundingClientRect().width),
        handleHeight: Math.round(handle.getBoundingClientRect().height),
        handleFontSize: getComputedStyle(handle).fontSize,
        handleBg: getComputedStyle(handle).backgroundColor,
        handleBorder: getComputedStyle(handle).borderColor,
      };
    });
    const exampleLabelFont = await exampleLabel.evaluate((el) => getComputedStyle(el).fontSize);

    expect(exampleMetrics).toEqual(viewerMetrics);
    expect(exampleLabelFont).toBe(viewerLabelFont);
  });

  for (const [lang, appearance] of [
    ['en', 'dark'],
    ['en', 'light'],
    ['de', 'dark'],
    ['de', 'light'],
  ] as const) {
    test(`full sweep across tabs, search empty, many steps, long names, delete/rename (${lang}, ${appearance})`, async ({
      page,
    }, testInfo) => {
      const tag = `${testInfo.project.name}-${lang}-${appearance}`;
      const allViolations: LayoutViolation[] = [];
      const check = async (label: string) => {
        await maybeShot(page, `${tag}-${label}`);
        allViolations.push(...(await auditRecipesLayout(page, `${tag}:${label}`)));
      };

      // Part A: My recipes empty (opens on Recommended), then My recipes empty, Video empty, search empty.
      await openApp(page, localized({ ...ready, recipes: [] }, lang, appearance));
      await showEnhance(page, lang);
      let dialog = await openRecipes(page, lang);

      // Every recommended workflow + provenance panel on Old scan
      const workflowRows = dialog.locator('.recipes-rows .row');
      const wfCount = await workflowRows.count();
      expect(wfCount).toBe(4);
      for (let i = 0; i < wfCount; i++) {
        await workflowRows.nth(i).click();
        await check(`01-recommended-${i}`);
      }
      // Expand "About this picture" on the last workflow
      await dialog.locator('.example-about').click();
      await check('02-recommended-about-open');

      // My recipes empty
      await dialog.locator('.rail .rail-item').nth(0).click();
      await check('03-my-empty');

      // Photo tab
      await dialog.locator('.rail .rail-item').nth(2).click();
      await check('04-photo');

      // Video empty
      await dialog.locator('.rail .rail-item').nth(3).click();
      await check('05-video-empty');

      // Search with no results on Recommended
      await dialog.locator('.rail .rail-item').nth(1).click();
      await dialog.locator('.recipes-search input').fill('zzz-no-match');
      await check('06-search-empty');

      // Part B: Rich My recipes (6-step recipe with 60-char name, Edit recipe, custom checkpoint)
      await openApp(page, localized(richRecipesScenario, lang, appearance));
      await showEnhance(page, lang);
      dialog = await openRecipes(page, lang);

      // First row is the pinned 6-step long-name recipe
      await check('07-my-many-steps-long-name');

      // Scroll many-steps detail to bottom and verify footer clearance
      await dialog.evaluate((root) => {
        const scroller =
          root.querySelector<HTMLElement>('.detail-scroll') ??
          root.querySelector<HTMLElement>('.detail');
        if (scroller) scroller.scrollTop = scroller.scrollHeight;
      });
      await check('08-my-many-steps-bottom');

      // Check step/kv alignment on the 6-step saved recipe too
      const savedAlign = await dialog.evaluate((root) => {
        const stepNum = root.querySelector<HTMLElement>('.recipe-step-num')!;
        const stepModel = root.querySelector<HTMLElement>('.recipe-step-model')!;
        const kvDt = root.querySelector<HTMLElement>('.kv.recipe-kv dt')!;
        const kvDd = root.querySelector<HTMLElement>('.kv.recipe-kv dd')!;
        return {
          leftDelta: Math.abs(
            stepNum.getBoundingClientRect().left - kvDt.getBoundingClientRect().left,
          ),
          col2Delta: Math.abs(
            stepModel.getBoundingClientRect().left - kvDd.getBoundingClientRect().left,
          ),
        };
      });
      expect(
        savedAlign.leftDelta,
        `saved recipe step num vs kv dt left delta (${tag})`,
      ).toBeLessThanOrEqual(1.5);
      expect(
        savedAlign.col2Delta,
        `saved recipe step model vs kv dd left delta (${tag})`,
      ).toBeLessThanOrEqual(1.5);

      // Click through remaining saved recipes (Edit recipe, custom checkpoint)
      const savedRows = dialog.locator('.recipes-rows .row');
      const savedCount = await savedRows.count();
      for (let i = 1; i < savedCount; i++) {
        await savedRows.nth(i).click();
        await check(`09-saved-${i}`);
      }

      // Delete confirmation on the 60-char recipe name
      await savedRows.nth(0).click();
      await dialog.locator('.recipe-secondary-actions button.danger').click();
      await check('10-delete-confirm-long-name');
      await page.keyboard.press('Escape');

      // Rename state on the 60-char recipe name
      await dialog.locator('.recipe-secondary-actions button').nth(1).click();
      await check('11-rename-long-name');

      expect(allViolations, JSON.stringify(allViolations, null, 2)).toEqual([]);
    });
  }

  test('app-level error banner while Recipes dialog is open never overlaps body', async ({
    page,
  }, testInfo) => {
    const scenario: Scenario = {
      ...ready,
      recipes: [],
      failStart: 'DSC00505.jpg is no longer available',
      settings: { ...(ready.settings ?? {}), appearance: 'light' },
    };
    await openApp(page, scenario);
    await page
      .getByRole('button', { name: /Upscale/ })
      .last()
      .click();
    await expect(page.locator('.status-detail')).toContainText('DSC00505.jpg');

    await showEnhance(page, 'en');
    const dialog = await openRecipes(page, 'en');
    await expect(dialog.locator('.sheet-action-error')).toBeVisible();
    await maybeShot(page, `${testInfo.project.name}-error-banner-open`);

    const violations = await auditRecipesLayout(page, 'recipes-error-banner-open');
    expect(violations, JSON.stringify(violations, null, 2)).toEqual([]);
  });

  test('high-contrast light theme keeps Old scan detail pane, footer, and alignment clean', async ({
    page,
  }, testInfo) => {
    const scenario: Scenario = {
      ...ready,
      recipes: [],
      settings: {
        ...(ready.settings ?? {}),
        appearance: 'light',
        contrast: 'high',
      },
    };
    await openApp(page, scenario);
    await showEnhance(page, 'en');
    const dialog = await openRecipes(page, 'en');
    await dialog.locator('.recipes-rows .row', { hasText: 'Old scan' }).click();
    await maybeShot(page, `${testInfo.project.name}-hc-light-old-scan`);
    const violations = await auditRecipesLayout(page, 'hc-light-old-scan');
    expect(violations, JSON.stringify(violations, null, 2)).toEqual([]);
  });
});
