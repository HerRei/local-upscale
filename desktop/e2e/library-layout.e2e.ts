import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { contrastOnPage, openApp, openUpscalerLibrary, showPane } from './app';
import { emit, failDownload, progressDownload, type Scenario } from './fake-host';
import { glass, kandinsky, photoTimes, ready } from './fixtures';

const SHOT_DIR = process.env.LIBRARY_AUDIT_SHOTS ?? '';

interface LayoutViolation {
  state: string;
  kind:
    | 'text-overflow'
    | 'outside-container'
    | 'sibling-overlap'
    | 'clipped-control'
    | 'sheet-overlap'
    | 'sheet-gap'
    | 'row-column-shift'
    | 'outside-viewport';
  selector: string;
  text: string;
  detail: string;
}

async function maybeShot(page: Page, name: string): Promise<void> {
  if (!SHOT_DIR) return;
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: join(SHOT_DIR, `${name}.png`) });
}

function localized(
  scenario: Scenario,
  lang: 'en' | 'de' | 'ja' | 'zh-CN',
  appearance: 'dark' | 'light',
): Scenario {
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

async function openLibrary(page: Page, lang: 'en' | 'de'): Promise<Locator> {
  if (lang === 'en') {
    await openUpscalerLibrary(page);
    const dialog = page.getByRole('dialog', { name: 'Model library' });
    await expect(dialog).toBeVisible();
    return dialog;
  }
  const trigger = page.getByRole('button', { name: /^Skalierungsmodell/ });
  await trigger.click();
  const all = page
    .getByRole('group', { name: 'Optionen für Skalierungsmodell' })
    .getByRole('button', { name: /^Alle \d+ Modelle…$/ });
  await all.click();
  const dialog = page.getByRole('dialog', { name: 'Modellbibliothek' });
  await expect(dialog).toBeVisible();
  return dialog;
}

/**
 * Inspect the open Model library sheet for layout, clipping, overflow, and overlap bugs:
 * 1. Text elements where scrollWidth > clientWidth without text-overflow: ellipsis
 * 2. Elements whose bounding box leaves their card / row / pane / dialog container or viewport
 * 3. Overlapping text boxes of sibling elements or sheet regions (e.g. error banner over body)
 * 4. Clipped buttons or links
 */
async function auditLibraryLayout(page: Page, state: string): Promise<LayoutViolation[]> {
  return page.evaluate((stateName) => {
    const dialog = document.querySelector<HTMLElement>('.sheet[role="dialog"]');
    if (!dialog) {
      return [
        {
          state: stateName,
          kind: 'outside-viewport' as const,
          selector: '.sheet',
          text: '',
          detail: 'Model library dialog not found',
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

    // 0. Dialog itself must fit inside the viewport.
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

    // 1. Direct children of .sheet (head, error banner, downloads, body) must never overlap
    //    or leave an unexpected vertical gap, and .sheet-body must fill the remaining height.
    const sheetChildren = [...dialog.children].filter(isVisible);
    for (let i = 0; i < sheetChildren.length; i++) {
      const a = sheetChildren[i];
      const ar = a.getBoundingClientRect();
      // Also measure visual bounds of descendants (catches 0-height grid track overflow!)
      let aVisualBottom = ar.bottom;
      for (const child of a.querySelectorAll('*')) {
        if (!isVisible(child)) continue;
        const cr = child.getBoundingClientRect();
        // Skip floating tooltips / popovers
        if (child.closest('.help-tip-text, .pop')) continue;
        if (cr.bottom > aVisualBottom && getComputedStyle(a).overflowY === 'visible') {
          aVisualBottom = cr.bottom;
        }
      }
      if (a.classList.contains('sheet-action-error')) {
        const inner = a.firstElementChild?.getBoundingClientRect();
        if (inner && ar.bottom - inner.bottom > 24) {
          add({
            state: stateName,
            kind: 'sheet-gap',
            selector: describe(a),
            text: textOf(a).slice(0, 80),
            detail: `error banner stretched ${Math.round(ar.bottom - inner.bottom)}px past its content`,
          });
        }
      }
      if (i + 1 < sheetChildren.length) {
        const next = sheetChildren[i + 1];
        const nextRect = next.getBoundingClientRect();
        if (nextRect.top - ar.bottom > 2) {
          add({
            state: stateName,
            kind: 'sheet-gap',
            selector: `${describe(a)} -> ${describe(next)}`,
            text: textOf(a).slice(0, 80),
            detail: `vertical gap=${Math.round(nextRect.top - ar.bottom)}px between bottom=${Math.round(ar.bottom)} and top=${Math.round(nextRect.top)}`,
          });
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
    const sheetBody = dialog.querySelector<HTMLElement>('.sheet-body');
    if (sheetBody && isVisible(sheetBody)) {
      const br = sheetBody.getBoundingClientRect();
      if (dialogRect.bottom - br.bottom > 4) {
        add({
          state: stateName,
          kind: 'sheet-gap',
          selector: '.sheet-body',
          text: '',
          detail: `sheet-body bottom=${Math.round(br.bottom)} stops ${Math.round(dialogRect.bottom - br.bottom)}px short of sheet bottom=${Math.round(dialogRect.bottom)}`,
        });
      }
    }

    // 1b. Non-installed list rows must align their .right column flush with the row's right padding edge.
    for (const row of dialog.querySelectorAll<HTMLElement>('.list .row:not(.installed-row)')) {
      if (!isVisible(row)) continue;
      const right = row.querySelector<HTMLElement>(':scope > .right:not(.time)');
      if (!right || !isVisible(right)) continue;
      const rowRect = row.getBoundingClientRect();
      const rightRect = right.getBoundingClientRect();
      const padRight = Number.parseFloat(getComputedStyle(row).paddingRight) || 0;
      const expectedRight = rowRect.right - padRight;
      if (expectedRight - rightRect.right > 4) {
        add({
          state: stateName,
          kind: 'row-column-shift',
          selector: describe(row),
          text: textOf(row).slice(0, 80),
          detail: `.right ends at ${Math.round(rightRect.right)}, ${Math.round(expectedRight - rightRect.right)}px left of row content edge ${Math.round(expectedRight)}`,
        });
      }
    }

    // 2. Panes inside .sheet-body (.rail, .list, .detail) must stay inside .sheet and not clip horizontally.
    for (const paneSelector of ['.rail', '.list', '.detail']) {
      const pane = dialog.querySelector<HTMLElement>(paneSelector);
      if (!pane || !isVisible(pane)) continue;
      const pr = pane.getBoundingClientRect();
      if (pr.right > dialogRect.right + 1 || pr.right > vw + 1) {
        add({
          state: stateName,
          kind: 'outside-container',
          selector: paneSelector,
          text: textOf(pane).slice(0, 50),
          detail: `pane right=${Math.round(pr.right)} > dialog right=${Math.round(dialogRect.right)} / vw=${vw}`,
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

    // 3. Elements inside cards, rows, and panes must not leave their container or clip without ellipsis.
    const containers: [string, string][] = [
      [
        '.size-box',
        '.size-box-top, .size-box-title, .size-box-right, .size-box-badge, .size-box-blurb, .size-box-local-note, .size-box-meta, .size-need, .size-end, .size-download, .size-variant, .size-tag',
      ],
      ['.sizes', '.sizes-bar, .sizes-title, .size-box, .sizes-empty-note'],
      [
        '.row',
        '.name, .role, .row-fit, .pills, .pill, .time, .right, .right b, .right span, button',
      ],
      ['.list-head', '.label-with-tip, span'],
      ['.facts > div', 'dt, dd, dd small'],
      ['.kv > div', 'dt, dd, button'],
      [
        '.library-download-item',
        '.library-download-top, .library-download-name, .library-download-meta, button',
      ],
      [
        '.addon-toggle-card',
        '.addon-toggle-head, .addon-toggle-desc, .addon-toggle-actions, button',
      ],
      ['.sheet-head', 'h2, .sheet-context, .sheet-right, button'],
      [
        '.detail',
        '.title-block, .title-line, .title-line h3, .example, .example-frame, .example-switch, .model-description, .model-local-note, .facts, .sizes, .kv, .actions button, .pinned button',
      ],
    ];

    const isScrolledOut = (el: Element): boolean => {
      const scroller = el.closest('.list, .detail, .rail, .library-downloads');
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
          if (child.closest('.help-tip-text, .pop, .file-name-text')) continue;
          const cr = child.getBoundingClientRect();
          // Check right/left bounds against parent container (allow 1.5px subpixel tolerance)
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

    // 4. Text elements with scrollWidth > clientWidth without text-overflow: ellipsis
    const textEls = dialog.querySelectorAll<HTMLElement>(
      'h2, h3, p, span, b, small, dt, dd, button, a, label, .name, .role, .list-head, .pill, .size-need, .size-end, .size-download, .size-box-blurb, .size-box-local-note, .size-box-badge, .model-local-note',
    );
    for (const el of textEls) {
      if (!isVisible(el) || isScrolledOut(el)) continue;
      if (el.closest('.help-tip-text, .pop, .file-name, .compare-line, .divider-labels')) continue;
      const txt = textOf(el);
      if (!txt) continue;
      const st = getComputedStyle(el);
      // Skip inline elements whose clientWidth is 0
      if (el.clientWidth === 0) continue;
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
      // Clipped buttons/links (even if ellipsis is not set, button text must not clip)
      if (
        (el.tagName === 'BUTTON' || el.tagName === 'A') &&
        el.closest('.actions, .pinned, .sheet-head, .own-actions, .library-downloads')
      ) {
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

    // 5. Overlapping text boxes of sibling elements inside cards / rows / headers
    const siblingGroups = dialog.querySelectorAll<HTMLElement>(
      '.size-box-top, .size-box-meta, .list-head, .title-line, .sheet-head, .example-bar, .row, .facts > div, .kv > div, .library-download-top, .addon-toggle-head, .addon-toggle-actions',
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

    return violations;
  }, state);
}

/** Rich scenario covering photo bundles (Kandinsky on 16 GB Mac so BF16 needs 24 GB), reflections, edit, video, custom models. */
const fullMacScenario: Scenario = {
  ...photoTimes,
  devices: 'mac',
  memoryGb: 16,
  features: [
    ...(photoTimes.features ?? []),
    'image_kandinsky_sr',
    'image_steppe',
    'image_dereflect',
    'stage_params_and_masks',
    'patch_preview',
  ],
  videoEngines: ['flashvsr', 'seedvr2'],
  installed: ['localsr_quick_x4_v1', 'kandinsky_imagesr_2_q8'],
  concurrentDownloads: true,
  customEditModel: { family: 'qwen-image-edit-2511', installed: false },
  settings: {
    ...(photoTimes.settings ?? {}),
    output_directory: '/Users/test/Desktop',
    custom_models: [
      {
        name: 'My Custom Photo Upscaler v2',
        path: '/Users/test/Models/my_custom_photo_upscaler_v2.pth',
      },
    ],
  },
};

test.describe('Model library layout & consistency guard', () => {
  for (const [lang, appearance] of [
    ['en', 'dark'],
    ['en', 'light'],
    ['de', 'dark'],
    ['de', 'light'],
  ] as const) {
    test(`full sweep across groups and model families (${lang}, ${appearance})`, async ({
      page,
    }, testInfo) => {
      const tag = `${testInfo.project.name}-${lang}-${appearance}`;
      await openApp(page, localized(fullMacScenario, lang, appearance));
      await showEnhance(page, lang);
      const dialog = await openLibrary(page, lang);

      const allViolations: LayoutViolation[] = [];
      const check = async (label: string) => {
        await maybeShot(page, `${tag}-${label}`);
        allViolations.push(...(await auditLibraryLayout(page, `${tag}:${label}`)));
      };

      // 1. Default group ("For this job")
      await check('01-for-this-job');

      // 2. Kandinsky ImageSR 2.0 & Steppe 2.1 Recursive (multi-size Generative · Labs photo bundles)
      await dialog.getByRole('button', { name: /Kandinsky ImageSR 2\.0/ }).click();
      await check('02-kandinsky-detail');
      await dialog.getByRole('button', { name: /Steppe 2\.1 Recursive/ }).click();
      await check('02b-steppe-detail');

      // 3. Switch through every sidebar group
      const railButtons = dialog.locator('.rail .rail-item');
      const railCount = await railButtons.count();
      for (let i = 0; i < railCount; i++) {
        const btn = railButtons.nth(i);
        const btnText = (await btn.innerText()).replace(/\s+/g, ' ').trim();
        await btn.click();
        const slug = btnText
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, '-')
          .replace(/^-|-$/g, '')
          .slice(0, 24);
        await check(`03-group-${i}-${slug}`);

        // In Fix group, select Reflections family if present
        const reflections = dialog
          .locator('.list .row', { hasText: /Reflections|Reflexionen/ })
          .first();
        if (await reflections.isVisible()) {
          await reflections.click();
          await check(`03-group-${i}-reflections`);
        }
        // In Video group, select SeedVR2 family if present
        const seedvr = dialog.locator('.list .row', { hasText: /SeedVR2/ }).first();
        if (await seedvr.isVisible()) {
          await seedvr.click();
          await check(`03-group-${i}-seedvr2`);
        }
        // In Edit group, select custom edit model if present
        const customEdit = dialog.locator('.list .row', { hasText: /Custom|Eigenes/ }).first();
        if (await customEdit.isVisible()) {
          await customEdit.click();
          await check(`03-group-${i}-custom-edit`);
        }
      }

      // 4. Coming soon model detail (go back to first group and click a .row.soon if present)
      await railButtons.first().click();
      const soonRow = dialog.locator('.row.soon').first();
      if (await soonRow.isVisible()) {
        await soonRow.click();
        await check('04-coming-soon');
      }

      expect(allViolations, JSON.stringify(allViolations, null, 2)).toEqual([]);
    });
  }

  test('app-level error banner while library is open keeps every tab aligned with no vertical gap', async ({
    page,
  }, testInfo) => {
    const scenario: Scenario = {
      ...fullMacScenario,
      failStart: 'DSC00505.jpg is no longer available',
      settings: {
        ...(fullMacScenario.settings ?? {}),
        appearance: 'light',
      },
    };
    await openApp(page, scenario);
    // Trigger the start error on the main window
    await page
      .getByRole('button', { name: /Upscale/ })
      .last()
      .click();
    await expect(page.locator('.status-detail')).toContainText('DSC00505.jpg');

    // Now open the Model library while the error is active
    await showEnhance(page, 'en');
    const dialog = await openLibrary(page, 'en');
    await expect(dialog.locator('.sheet-action-error')).toBeVisible();
    await expect(dialog.locator('.sheet-action-error')).toContainText(
      'DSC00505.jpg is no longer available',
    );
    await maybeShot(page, `${testInfo.project.name}-error-banner-open`);

    const allViolations: LayoutViolation[] = [];
    allViolations.push(...(await auditLibraryLayout(page, 'error-banner:default')));

    // Sweep every sidebar tab with the banner present, including short lists like Audio (2 models).
    const railButtons = dialog.locator('.rail .rail-item');
    const railCount = await railButtons.count();
    let sawAudio = false;
    for (let i = 0; i < railCount; i++) {
      const btn = railButtons.nth(i);
      const label = (await btn.innerText()).replace(/\s+/g, ' ').trim();
      await btn.click();
      if (/^Audio\b/.test(label)) {
        sawAudio = true;
        await expect(dialog.locator('.list .row:not(.soon)')).toHaveCount(2);
        await maybeShot(page, `${testInfo.project.name}-error-banner-audio`);
      }
      allViolations.push(...(await auditLibraryLayout(page, `error-banner:${label}`)));
    }
    expect(sawAudio, 'Audio tab must be checked with error banner').toBe(true);
    expect(allViolations, JSON.stringify(allViolations, null, 2)).toEqual([]);
  });

  test('downloads in progress, failed download, and missing model folder fit without overlap', async ({
    page,
  }, testInfo) => {
    const scenario: Scenario = {
      ...fullMacScenario,
      modelDirectoryMissing: true,
      concurrentDownloads: true,
      settings: {
        ...(fullMacScenario.settings ?? {}),
        model_directory: '/Volumes/Models/LocalSR',
      },
    };
    await openApp(page, scenario);
    await showEnhance(page, 'en');
    const dialog = await openLibrary(page, 'en');

    // Start two downloads: one stays in progress, one fails
    await dialog.locator('.list .row', { hasText: 'HAT-S' }).click();
    await dialog.locator('.detail .pinned button.button.primary').click();
    await progressDownload(page, 'hat_s_x4', 42, 34_000_000, 81_000_000);

    await dialog.locator('.list .row', { hasText: 'HAT-L' }).click();
    await dialog.locator('.detail .pinned button.button.primary').click();
    await failDownload(page, 'hat_l_x4_imagenet', 'Connection reset by peer');

    // Also show an app-level error at the same time (3 banners above .sheet-body!)
    await expect(dialog.locator('.library-downloads')).toHaveCount(2);
    await maybeShot(page, `${testInfo.project.name}-downloads-and-missing-dir`);

    const violations = await auditLibraryLayout(page, 'downloads-and-missing-dir');
    expect(violations, JSON.stringify(violations, null, 2)).toEqual([]);
  });

  test('at 880 × 640 a lone download card spans the strip and every rail entry fits (D-02, E8)', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 880, height: 640 });
    await openApp(page, { ...fullMacScenario, concurrentDownloads: true });
    await showEnhance(page, 'en');
    const dialog = await openLibrary(page, 'en');
    const rail = dialog.locator('.rail');
    const fit = await rail.evaluate((node) => ({
      client: node.clientHeight,
      scroll: node.scrollHeight,
    }));
    expect(fit.scroll, 'the nine rail entries need no scrolling').toBeLessThanOrEqual(fit.client);
    const lastEntry = rail.locator('.rail-item').last();
    const railBox = (await rail.boundingBox())!;
    const lastBox = (await lastEntry.boundingBox())!;
    expect(lastBox.y + lastBox.height).toBeLessThanOrEqual(railBox.y + railBox.height + 0.5);

    await dialog.locator('.list .row', { hasText: 'HAT-S' }).click();
    await dialog.locator('.detail .pinned button.button.primary').click();
    await progressDownload(page, 'hat_s_x4', 42, 34_000_000, 81_000_000);
    const strip = dialog.locator('.library-downloads');
    await expect(strip).toHaveCount(1);
    const card = strip.locator('.library-download-item').first();
    const stripBox = (await strip.boundingBox())!;
    const cardBox = (await card.boundingBox())!;
    expect(cardBox.width).toBeGreaterThan(stripBox.width - 48);
  });

  test('Kandinsky sizes card: no overflow, no duplicate memory fact, plain descriptions, clean title', async ({
    page,
  }, testInfo) => {
    await openApp(page, localized(fullMacScenario, 'en', 'light'));
    await showEnhance(page, 'en');
    const dialog = await openLibrary(page, 'en');
    await dialog.getByRole('button', { name: /Kandinsky ImageSR 2\.0/ }).click();

    await maybeShot(page, `${testInfo.project.name}-kandinsky-sizes-light`);

    const violations = await auditLibraryLayout(page, 'kandinsky-sizes-light');
    expect(violations, JSON.stringify(violations, null, 2)).toEqual([]);

    // Title must NOT repeat Q8 when Sizes list is shown, and must NOT have "— Labs" when Labs badge is shown
    const titleText = (await dialog.locator('.detail h3').innerText()).trim();
    expect(titleText, 'detail title should not repeat size suffix Q8').not.toMatch(/\bQ8\b/);
    expect(titleText, 'detail title should not have "— Labs" suffix').not.toContain('— Labs');
    await expect(dialog.locator('.detail .title-line .pill.labs')).toBeVisible();

    // Size blurb must be plain words with no requirement numbers repeated from the line below
    const blurbText = (await dialog.locator('.size-box-blurb').innerText()).trim();
    expect(blurbText, 'size blurb should not repeat GB numbers').not.toMatch(/\d+\s*GB/i);

    // On Apple Silicon with MLX, Q8 shows LocalSR's own 8-bit MLX sentence without breaking card layout
    const localNote = dialog.locator('.size-box-local-note');
    await expect(localNote).toBeVisible();
    await expect(localNote).toContainText("On this Mac it runs as LocalSR's own 8-bit version");

    // Full detail card must not state "24 GB" twice inside the same card
    const fullCard = dialog.locator('.size-box', { hasText: 'BF16' });
    const fullText = (await fullCard.innerText()).replace(/\s+/g, ' ');
    const matches24 = fullText.match(/24\s*GB/gi) ?? [];
    expect(matches24.length, `duplicate 24 GB in card: "${fullText}"`).toBeLessThanOrEqual(1);
    await fullCard.click();
    await expect(dialog.locator('.size-box-local-note')).toHaveCount(0);
  });

  test('Steppe 2.1 Recursive sizes card: layout, shared AyVAE download math, licences, and all 4 locales', async ({
    page,
  }, testInfo) => {
    await openApp(page, localized(fullMacScenario, 'en', 'dark'));
    await showEnhance(page, 'en');
    let dialog = await openLibrary(page, 'en');
    await dialog.getByRole('button', { name: /Steppe 2\.1 Recursive/ }).click();

    await maybeShot(page, `${testInfo.project.name}-steppe-sizes-en-dark`);
    expect(await auditLibraryLayout(page, 'steppe-sizes-en-dark')).toEqual([]);

    const titleText = (await dialog.locator('.detail h3').innerText()).trim();
    expect(titleText).toBe('Steppe 2.1 Recursive');
    await expect(dialog.locator('.detail .title-line .pill.labs')).toBeVisible();
    await expect(dialog.locator('.detail')).toContainText('MIT · TensorForger');
    await expect(dialog.locator('.detail')).toContainText('Kandinsky Lab (KVAE-2D-3.0)');

    const sizeBoxes = dialog.locator('.sizes .size-box');
    await expect(sizeBoxes).toHaveCount(3);
    await expect(
      dialog.locator('.sizes-title .help-tip'),
      'parameter-count Steppe family must not show the quantisation precision tooltip',
    ).toHaveCount(0);
    await expect(sizeBoxes.nth(0)).toContainText('404 MB');
    await expect(sizeBoxes.nth(1)).toContainText('569 MB');
    await expect(sizeBoxes.nth(2)).toContainText('1.4 GB');
    for (let i = 0; i < 3; i++) {
      await sizeBoxes.nth(i).click();
      await maybeShot(page, `${testInfo.project.name}-steppe-size-${i}-en-dark`);
      expect(await auditLibraryLayout(page, `steppe-size-${i}-en-dark`)).toEqual([]);
    }

    // Verify localized layout across light/dark and all 4 UI languages (en, de, ja, zh-CN).
    for (const [lang, appearance] of [
      ['en', 'light'],
      ['de', 'light'],
      ['ja', 'dark'],
      ['zh-CN', 'dark'],
    ] as const) {
      await openApp(page, localized(fullMacScenario, lang, appearance));
      await emit(page, 'native-menu-action', 'view.models');
      dialog = page.locator('.sheet[role="dialog"]');
      await expect(dialog).toBeVisible();
      const stepperow = dialog.locator('.list .row', { hasText: 'Steppe 2.1 Recursive' }).first();
      await stepperow.click();
      await expect(stepperow.locator('.role')).not.toContainText('20M');
      await maybeShot(page, `${testInfo.project.name}-steppe-sizes-${lang}-${appearance}`);
      const violations = await auditLibraryLayout(page, `steppe-sizes-${lang}-${appearance}`);
      expect(violations, JSON.stringify(violations, null, 2)).toEqual([]);
    }
  });

  test('list typography, Labs badges, section headers, and legacy row WCAG AA contrast', async ({
    page,
  }, testInfo) => {
    for (const appearance of ['light', 'dark'] as const) {
      await openApp(page, localized(fullMacScenario, 'en', appearance));
      await showEnhance(page, 'en');
      const dialog = await openLibrary(page, 'en');
      await maybeShot(page, `${testInfo.project.name}-list-style-${appearance}`);

      // (c) "2 sizes" uses the app's normal UI font, not monospace
      const sizeCount = dialog.locator('.row .name .tech').first();
      await expect(sizeCount).toBeVisible();
      const [techFont, roleFont] = await Promise.all([
        sizeCount.evaluate((el) => getComputedStyle(el).fontFamily),
        dialog
          .locator('.row .role')
          .first()
          .evaluate((el) => getComputedStyle(el).fontFamily),
      ]);
      expect(techFont, '"2 sizes" should use normal UI font, not monospace').toBe(roleFont);

      // (d) No row title has "— Labs" while a Labs badge is shown in that row
      const labsRows = dialog.locator('.row', { has: page.locator('.pill.labs') });
      const labsCount = await labsRows.count();
      expect(labsCount).toBeGreaterThan(0);
      for (let i = 0; i < labsCount; i++) {
        const nameText = (await labsRows.nth(i).locator('.name').innerText()).trim();
        expect(
          nameText,
          `row with Labs badge should not contain "— Labs": "${nameText}"`,
        ).not.toContain('— Labs');
      }

      // (e) All section headers have one consistent style: label left, note right in --secondary, not bold
      const heads = dialog.locator('.list .list-head');
      const headCount = await heads.count();
      expect(headCount).toBeGreaterThanOrEqual(2);
      const headStyles = await heads.evaluateAll((els) =>
        els.map((el) => {
          const note = el.querySelector(':scope > span');
          const labelEl = el.querySelector(':scope > .label-with-tip') ?? el;
          return {
            text: el.textContent?.trim() ?? '',
            labelWeight: Number(getComputedStyle(labelEl).fontWeight),
            noteWeight: note ? Number(getComputedStyle(note).fontWeight) : null,
            noteColor: note ? getComputedStyle(note).color : null,
          };
        }),
      );
      const labelWeights = new Set(headStyles.map((h) => h.labelWeight));
      expect(
        labelWeights.size,
        `section header label weights differ: ${JSON.stringify(headStyles)}`,
      ).toBe(1);
      for (const h of headStyles) {
        if (h.noteWeight !== null) {
          expect(h.noteWeight, `section header note "${h.text}" must not be bold`).toBeLessThan(
            500,
          );
        }
      }

      // (f) Legacy rows must stay readable (WCAG AA >= 4.5:1 on both title and summary)
      const legacyRow = dialog.locator('.row.legacy-row').first();
      await expect(legacyRow).toBeVisible();
      const nameContrast = await contrastOnPage(legacyRow.locator('.name'));
      const roleContrast = await contrastOnPage(legacyRow.locator('.role'));
      expect(
        nameContrast,
        `legacy row title contrast (${appearance}) must meet WCAG AA`,
      ).toBeGreaterThanOrEqual(4.5);
      expect(
        roleContrast,
        `legacy row summary contrast (${appearance}) must meet WCAG AA`,
      ).toBeGreaterThanOrEqual(4.5);
    }
  });

  test('ModelExample slider uses the exact same divider, handle, labels, and hit strip as main viewer', async ({
    page,
  }, testInfo) => {
    const splitScenario: Scenario = {
      ...ready,
      photos: 1,
      pairs: true,
      finished: true,
      outputs: { 1: [{ id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 9 }] },
      settings: {
        ...(ready.settings ?? {}),
        appearance: 'light',
      },
    };
    await openApp(page, splitScenario);
    await showPane(page, 'preview');

    const viewerLine = page.locator('.preview-pane .compare-line');
    const viewerHandle = page.locator('.preview-pane .compare-handle');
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
    const dialog = await openLibrary(page, 'en');
    const exampleLine = dialog.locator('.example-frame .compare-line');
    const exampleLabel = dialog.locator('.example-frame .divider-labels > span').first();
    await expect(exampleLine).toBeVisible();
    await maybeShot(page, `${testInfo.project.name}-example-slider-light`);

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

  test('empty Installed tab and empty Your own file tab lay out cleanly', async ({ page }) => {
    await openApp(page, {
      ...ready,
      installed: [],
      settings: { ...(ready.settings ?? {}), custom_models: [] },
    });
    await showEnhance(page, 'en');
    const dialog = await openLibrary(page, 'en');

    await dialog.locator('.rail .rail-item', { hasText: 'Installed' }).click();
    expect(await auditLibraryLayout(page, 'empty-installed')).toEqual([]);

    await dialog.locator('.rail .rail-item', { hasText: 'Your own file' }).click();
    expect(await auditLibraryLayout(page, 'empty-own')).toEqual([]);
  });

  test('high-contrast light theme keeps detail pane, error banner, and sizes unclipped', async ({
    page,
  }, testInfo) => {
    const scenario: Scenario = {
      ...fullMacScenario,
      failStart: 'DSC00505.jpg is no longer available',
      settings: {
        ...(fullMacScenario.settings ?? {}),
        appearance: 'light',
        contrast: 'high',
      },
    };
    await openApp(page, scenario);
    await page
      .getByRole('button', { name: /Upscale/ })
      .last()
      .click();
    await showEnhance(page, 'en');
    const dialog = await openLibrary(page, 'en');
    await dialog.locator('.list .row', { hasText: 'Kandinsky ImageSR 2.0' }).click();
    await maybeShot(page, `${testInfo.project.name}-hc-light-kandinsky-error`);
    const violations = await auditLibraryLayout(page, 'hc-light-kandinsky-error');
    expect(violations, JSON.stringify(violations, null, 2)).toEqual([]);
  });

  test('Model library detail pane: full-width pinned footer and even vertical rhythm', async ({
    page,
  }) => {
    await openApp(page, localized(fullMacScenario, 'en', 'light'));
    await showEnhance(page, 'en');
    const dialog = await openLibrary(page, 'en');

    // Check a legacy model (has .legacy-note + .example + .facts + .kv + .pinned)
    await dialog.locator('.list .row.legacy-row').first().click();
    const legacyMetrics = await dialog.evaluate((root) => {
      const detail = root.querySelector<HTMLElement>('.detail')!;
      const detailRect = detail.getBoundingClientRect();
      const pinned = detail.querySelector<HTMLElement>('.pinned')!;
      const pinnedRect = pinned.getBoundingClientRect();
      const example = detail.querySelector<HTMLElement>('.example');
      const exampleGaps: number[] = [];
      if (example) {
        const kids = [...example.children].filter((el) => el.getBoundingClientRect().height > 0);
        for (let i = 1; i < kids.length; i++) {
          exampleGaps.push(
            Math.round(
              (kids[i].getBoundingClientRect().top - kids[i - 1].getBoundingClientRect().bottom) *
                10,
            ) / 10,
          );
        }
      }
      // Measure gaps between direct visible children of .detail (excluding display:contents wrapper)
      const flowItems: HTMLElement[] = [];
      for (const child of detail.children) {
        if (getComputedStyle(child).display === 'contents') {
          for (const grand of child.children) {
            if (grand instanceof HTMLElement && grand.getBoundingClientRect().height > 0) {
              flowItems.push(grand);
            }
          }
        } else if (child instanceof HTMLElement && child.getBoundingClientRect().height > 0) {
          flowItems.push(child);
        }
      }
      // Measure gaps between normal-flow blocks above .pinned (stop before .pinned)
      const blockGaps: { between: string; gap: number }[] = [];
      for (let i = 1; i < flowItems.length; i++) {
        if (flowItems[i].classList.contains('pinned')) break;
        const prev = flowItems[i - 1];
        const next = flowItems[i];
        blockGaps.push({
          between: `${prev.className || prev.tagName} -> ${next.className || next.tagName}`,
          gap:
            Math.round(
              (next.getBoundingClientRect().top - prev.getBoundingClientRect().bottom) * 10,
            ) / 10,
        });
      }
      return {
        pinnedLeftDelta: Math.abs(pinnedRect.left - detailRect.left),
        pinnedRightDelta: Math.abs(pinnedRect.right - detailRect.right),
        exampleGaps,
        blockGaps,
      };
    });

    expect(
      legacyMetrics.pinnedLeftDelta,
      'Model library pinned footer must span .detail left edge',
    ).toBeLessThanOrEqual(1.5);
    expect(
      legacyMetrics.pinnedRightDelta,
      'Model library pinned footer must span .detail right edge',
    ).toBeLessThanOrEqual(1.5);
    if (legacyMetrics.exampleGaps.length === 2) {
      expect(
        Math.abs(legacyMetrics.exampleGaps[0] - legacyMetrics.exampleGaps[1]),
        `Model library example internal gaps differ: ${JSON.stringify(legacyMetrics.exampleGaps)}`,
      ).toBeLessThanOrEqual(1.5);
    }
    const gaps = legacyMetrics.blockGaps.map((g) => g.gap);
    expect(
      Math.max(...gaps) - Math.min(...gaps),
      `Model library detail inter-block gaps uneven: ${JSON.stringify(legacyMetrics.blockGaps)}`,
    ).toBeLessThanOrEqual(1.5);
  });
});
