// Width matrix harness (F2 M-1).
// Measures viewport sizes x interface_scale across six representative states, recording
// viewer container width (including classic scrollbar allowance), compact-nav state,
// header item widths (with both W-19 Compare fold states), Media tab edges against the
// macOS traffic-light box (x 18-70) and Media column width, Enhance header facts, and
// panel clipping/overlaps.
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { DATA, NOTES, geometry, open, saveJson, settle, themed } from './lib';
import { STATES, prepare, showPane } from './states';

const SIZES = [
  { width: 880, height: 640 },
  { width: 1000, height: 700 },
  { width: 1024, height: 700 },
  { width: 1100, height: 700 },
  { width: 1280, height: 800 },
] as const;

const SCALES = [100, 110, 125] as const;

const PICK = [
  '02-queue',
  '04-compare-split',
  '26-compare-boxes',
  '14-finished',
  '19-tape-video',
  '13-running',
] as const;

// macOS window traffic-light box in CSS px (close/minimise/zoom buttons).
const TRAFFIC_LIGHT_LEFT = 18;
const TRAFFIC_LIGHT_RIGHT = 70;
const CLASSIC_SCROLLBAR_PX = 15;

interface HeaderMetrics {
  headerWidth: number;
  headerHeight: number;
  tabsWidth: number;
  fileNameRoom: number;
  segmentWidth: number;
  zoomHeaderVisible: boolean;
  zoomHeaderWidth: number;
  detailsToggleWidth: number;
  mediaToggleWidth: number;
  itemsWidthSum: number;
  headerOverflow: boolean;
  headerOverlaps: string[];
}

interface MediaTabsMetrics {
  headingHeight: number;
  tabsTop: number;
  tabLeft: number;
  tabRight: number;
  mediaLeft: number;
  mediaRight: number;
  mediaWidth: number;
  clearsTrafficLights: boolean;
  staysInsideMedia: boolean;
  inlineAligned: boolean;
  tabClipped: boolean;
}

interface EnhanceMetrics {
  enhanceWidth: number;
  factsText: string;
  viewerShowsDimensions: boolean;
  enhanceHasDimensions: boolean;
  duplicateDimensions: boolean;
  truncatedControls: string[];
}

interface StateMeasurement {
  size: string;
  width: number;
  height: number;
  scale: number;
  state: string;
  layoutMode: string;
  mediaTabsMode: string;
  compactNavVisible: boolean;
  mediaWidth: number;
  enhanceWidth: number;
  viewerWidth: number;
  scrollbarGutter: number;
  viewerWidthClassicScrollbar: number;
  header: HeaderMetrics | null;
  compareFoldStates?: Record<string, HeaderMetrics | null>;
  mediaTabs: MediaTabsMetrics | null;
  enhance: EnhanceMetrics | null;
  geometry: {
    docOverflow: boolean;
    clippedCount: number;
    offscreenCount: number;
    coveredCount: number;
    textOverlapCount: number;
    clipped: unknown[];
    textOverlaps: unknown[];
  };
}

async function measureHeader(page: Page): Promise<HeaderMetrics | null> {
  return page.evaluate(() => {
    const header = document.querySelector<HTMLElement>('.preview-header');
    if (!header) return null;
    const hr = header.getBoundingClientRect();
    if (hr.width <= 0 || hr.height <= 0) return null;

    const widthOf = (sel: string): number => {
      const el = header.querySelector<HTMLElement>(sel);
      if (!el) return 0;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') return 0;
      return Math.round(el.getBoundingClientRect().width);
    };

    const tabsWidth = widthOf('.pane-tabs');
    const fileEl =
      header.querySelector<HTMLElement>('.header-file') ??
      header.querySelector<HTMLElement>('.compare-names');
    const fileNameRoom = fileEl ? Math.round(fileEl.getBoundingClientRect().width) : 0;
    const segmentWidth = widthOf('.view-switch:not(.pane-tabs)');
    const zoomEl = header.querySelector<HTMLElement>('.viewer-zoom-header');
    const zoomRect = zoomEl ? zoomEl.getBoundingClientRect() : null;
    const zoomHeaderVisible = Boolean(
      zoomEl &&
        getComputedStyle(zoomEl).display !== 'none' &&
        zoomRect &&
        zoomRect.width > 0.5 &&
        zoomRect.height > 0.5,
    );
    const zoomHeaderWidth = zoomHeaderVisible && zoomRect ? Math.round(zoomRect.width) : 0;

    let detailsToggleWidth = 0;
    let mediaToggleWidth = 0;
    for (const btn of header.querySelectorAll<HTMLElement>('.compare-toggle')) {
      const text = (btn.textContent ?? '').trim();
      const w = Math.round(btn.getBoundingClientRect().width);
      if (/^Details\b/i.test(text)) detailsToggleWidth = w;
      else if (/^Media\b/i.test(text)) mediaToggleWidth = w;
    }

    const directParts = [...header.children].filter((el) => {
      const h = el as HTMLElement;
      const cs = getComputedStyle(h);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
      const r = h.getBoundingClientRect();
      return r.width > 0.5 && r.height > 0.5;
    });
    const partRects = directParts.map((el) => ({
      name: (el.className || el.tagName).toString().trim().split(/\s+/).slice(0, 2).join('.'),
      r: el.getBoundingClientRect(),
    }));
    const headerOverlaps: string[] = [];
    for (let i = 0; i < partRects.length; i++) {
      for (let j = i + 1; j < partRects.length; j++) {
        const a = partRects[i].r;
        const b = partRects[j].r;
        const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (ix > 1 && iy > 1) {
          headerOverlaps.push(`${partRects[i].name}<>${partRects[j].name}(${Math.round(ix)}px)`);
        }
      }
    }
    const rightOverflow = partRects.some((p) => p.r.right > hr.right + 1);
    const headerOverflow = header.scrollWidth > header.clientWidth + 1 || rightOverflow;
    const itemsWidthSum =
      tabsWidth + segmentWidth + zoomHeaderWidth + detailsToggleWidth + mediaToggleWidth;

    return {
      headerWidth: Math.round(hr.width),
      headerHeight: Math.round(hr.height),
      tabsWidth,
      fileNameRoom,
      segmentWidth,
      zoomHeaderVisible,
      zoomHeaderWidth,
      detailsToggleWidth,
      mediaToggleWidth,
      itemsWidthSum,
      headerOverflow,
      headerOverlaps,
    };
  });
}

async function measureMediaTabs(page: Page): Promise<MediaTabsMetrics | null> {
  return page.evaluate(
    ({ tlLeft, tlRight }) => {
      const pane = document.querySelector<HTMLElement>('.media-pane');
      const heading = document.querySelector<HTMLElement>('.media-pane > .pane-heading');
      const tablist = document.querySelector<HTMLElement>('.media-pane .pane-tabs');
      if (!pane || !heading || !tablist) return null;
      const pr = pane.getBoundingClientRect();
      const hr = heading.getBoundingClientRect();
      const tr = tablist.getBoundingClientRect();
      if (pr.width <= 0 || tr.width <= 0) return null;

      const tabs = [...tablist.querySelectorAll<HTMLElement>('[role="tab"]')];
      if (tabs.length === 0) return null;
      const firstRect = tabs[0].getBoundingClientRect();
      const lastRect = tabs[tabs.length - 1].getBoundingClientRect();
      const tabLeft = Math.round(firstRect.left);
      const tabRight = Math.round(lastRect.right);
      const tabsTop = Math.round(tr.top);
      const mediaLeft = Math.round(pr.left);
      const mediaRight = Math.round(pr.right);
      const inlineAligned = tabsTop < 52;
      // Either the tabs sit below the 52 px traffic-light strip, or their left edge clears x=70.
      const clearsTrafficLights = !inlineAligned || tabLeft > tlRight || tabRight < tlLeft;
      const staysInsideMedia = tabRight <= mediaRight + 0.5 && tabLeft >= mediaLeft - 0.5;
      const tabClipped = tabs.some((t) => t.scrollWidth > t.clientWidth + 1);

      return {
        headingHeight: Math.round(hr.height),
        tabsTop,
        tabLeft,
        tabRight,
        mediaLeft,
        mediaRight,
        mediaWidth: Math.round(pr.width),
        clearsTrafficLights,
        staysInsideMedia,
        inlineAligned,
        tabClipped,
      };
    },
    { tlLeft: TRAFFIC_LIGHT_LEFT, tlRight: TRAFFIC_LIGHT_RIGHT },
  );
}

async function measureEnhance(page: Page, viewerShowsDimensions: boolean): Promise<EnhanceMetrics | null> {
  return page.evaluate((viewerDims) => {
    const pane = document.querySelector<HTMLElement>('.enhance-pane');
    if (!pane) return null;
    const pr = pane.getBoundingClientRect();
    if (pr.width <= 0) return null;

    const factsEl = pane.querySelector<HTMLElement>('.pane-heading-facts');
    const factsText = (factsEl?.textContent ?? '').trim();
    const enhanceHasDimensions = /\d+\s*×\s*\d+/.test(factsText);
    const selectors =
      '.upscale-model-name-text, .panel-label, .seg-inline button, .fix-name, .pane-heading h1';
    const truncatedControls: string[] = [];
    for (const el of pane.querySelectorAll<HTMLElement>(selectors)) {
      if (!el.offsetParent) continue;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') continue;
      if (el.scrollWidth > el.clientWidth + 1) {
        truncatedControls.push(
          `${(el.className || el.tagName).toString().trim().split(/\s+/)[0]}:"${(el.textContent ?? '').trim().slice(0, 30)}"(${el.scrollWidth}>${el.clientWidth})`,
        );
      }
    }

    return {
      enhanceWidth: Math.round(pr.width),
      factsText,
      viewerShowsDimensions: viewerDims,
      enhanceHasDimensions,
      duplicateDimensions: viewerDims && enhanceHasDimensions,
      truncatedControls,
    };
  }, viewerShowsDimensions);
}

function buildSummaryMarkdown(records: StateMeasurement[]): string {
  const byCell = new Map<string, StateMeasurement[]>();
  for (const r of records) {
    const key = `${r.size}@${r.scale}`;
    const list = byCell.get(key) ?? [];
    list.push(r);
    byCell.set(key, list);
  }

  const lines = [
    '| Cell | Layout | MediaTabs | Media px | Viewer px (classic SB) | Enhance px | Min header room | Header ovf | Tabs clear TL / inside Media | Panel trunc | Overlaps/Clipped |',
    '|---|---|---|---:|---:|---:|---:|---|---|---:|---:|',
  ];
  for (const size of SIZES) {
    for (const scale of SCALES) {
      const key = `${size.width}x${size.height}@${scale}`;
      const list = byCell.get(key) ?? [];
      if (list.length === 0) continue;
      const first = list[0];
      const mediaW = Math.max(...list.map((r) => r.mediaWidth), 0);
      const viewerW = Math.min(...list.filter((r) => r.viewerWidth > 0).map((r) => r.viewerWidth));
      const viewerClassic = Math.min(
        ...list
          .filter((r) => r.viewerWidthClassicScrollbar > 0)
          .map((r) => r.viewerWidthClassicScrollbar),
      );
      const enhanceW = Math.max(...list.map((r) => r.enhanceWidth), 0);
      const headers = list.map((r) => r.header).filter((h): h is HeaderMetrics => Boolean(h));
      const minRoom = headers.length ? Math.min(...headers.map((h) => h.fileNameRoom)) : 0;
      const anyHeaderOvf = list.some((r) => {
        if (r.header?.headerOverflow || (r.header?.headerOverlaps.length ?? 0) > 0) return true;
        if (r.compareFoldStates) {
          return Object.values(r.compareFoldStates).some(
            (fh) => fh && (fh.headerOverflow || fh.headerOverlaps.length > 0),
          );
        }
        return false;
      });
      const tabSamples = list
        .map((r) => r.mediaTabs)
        .filter((t): t is MediaTabsMetrics => Boolean(t));
      const tabsClear = tabSamples.every((t) => t.clearsTrafficLights);
      const tabsInside = tabSamples.every((t) => t.staysInsideMedia && !t.tabClipped);
      const sampleTab = tabSamples[0];
      const tabDesc = sampleTab
        ? `${sampleTab.inlineAligned ? 'inline' : 'stacked'} [${sampleTab.tabLeft}..${sampleTab.tabRight}/${sampleTab.mediaRight}] ${tabsClear && tabsInside ? 'OK' : 'FAIL'}`
        : '-';
      const panelTrunc = list.reduce((sum, r) => sum + (r.enhance?.truncatedControls.length ?? 0), 0);
      const geomIssues = list.reduce(
        (sum, r) =>
          sum +
          r.geometry.clippedCount +
          r.geometry.textOverlapCount +
          (r.geometry.docOverflow ? 1 : 0),
        0,
      );
      lines.push(
        `| ${key} | ${first.layoutMode} | ${first.mediaTabsMode} | ${mediaW} | ${viewerW} (${viewerClassic}) | ${enhanceW} | ${minRoom} | ${anyHeaderOvf ? 'YES' : 'no'} | ${tabDesc} | ${panelTrunc} | ${geomIssues} |`,
      );
    }
  }
  return `${lines.join('\n')}\n`;
}

function writeAggregate(): void {
  const tag = process.env.U1_WIDTHS_TAG ?? '';
  const prefix = tag ? `widths-${tag}-cell-` : 'widths-cell-';
  const files = readdirSync(DATA)
    .filter((name) => name.startsWith(prefix) && name.endsWith('.json'))
    .sort();
  const all: StateMeasurement[] = [];
  for (const name of files) {
    const parsed = JSON.parse(readFileSync(join(DATA, name), 'utf8')) as StateMeasurement[];
    all.push(...parsed);
  }
  const jsonName = tag ? `widths-${tag}.json` : 'widths.json';
  const mdName = tag ? `widths-${tag}.md` : 'widths.md';
  writeFileSync(join(NOTES, jsonName), JSON.stringify(all, null, 2));
  saveJson(tag ? `widths-${tag}` : 'widths', all);
  writeFileSync(join(NOTES, mdName), buildSummaryMarkdown(all));
}

test('widths matrix covers every picked state', () => {
  expect(
    STATES.filter((s) => (PICK as readonly string[]).includes(s.id))
      .map((s) => s.id)
      .sort(),
  ).toEqual([...PICK].sort());
});

for (const size of SIZES) {
  for (const scale of SCALES) {
    test(`widths ${size.width}x${size.height} @ ${scale}%`, async ({ page }) => {
      const records: StateMeasurement[] = [];
      for (const stateId of PICK) {
        const spec = STATES.find((s) => s.id === stateId)!;
        await page.setViewportSize({ width: size.width, height: size.height });
        const errors = await open(
          page,
          themed(spec.scenario, 'dark', { ...(spec.settings ?? {}), interface_scale: scale }),
        );
        await prepare(page, spec);
        await settle(page);

        const shell = await page.evaluate((classicSb) => {
          const root = document.documentElement;
          const nav = document.querySelector<HTMLElement>('.compact-nav');
          const compactNavVisible = Boolean(
            nav && getComputedStyle(nav).display !== 'none' && nav.getBoundingClientRect().width > 0,
          );
          const layoutMode =
            root.getAttribute('data-layout') ?? (compactNavVisible ? 'compact' : 'wide');
          const mediaTabsMode = root.getAttribute('data-media-tabs') ?? 'unset';
          const sb =
            parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--scrollbar-width')) ||
            0;
          const mediaEl = document.querySelector<HTMLElement>('.media-pane');
          const viewerEl =
            document.querySelector<HTMLElement>('.preview-pane') ??
            document.querySelector<HTMLElement>('.main-area');
          const enhanceEl = document.querySelector<HTMLElement>('.enhance-pane');
          const mediaWidth = mediaEl ? Math.round(mediaEl.getBoundingClientRect().width) : 0;
          const viewerWidth = viewerEl ? Math.round(viewerEl.getBoundingClientRect().width) : 0;
          const enhanceWidth = enhanceEl ? Math.round(enhanceEl.getBoundingClientRect().width) : 0;
          const headerSizeText = (
            document.querySelector<HTMLElement>('.preview-header .header-size')?.textContent ?? ''
          ).trim();
          const viewerShowsDimensions = /\d+\s*×\s*\d+/.test(headerSizeText);
          return {
            layoutMode,
            mediaTabsMode,
            compactNavVisible,
            mediaWidth,
            viewerWidth,
            enhanceWidth,
            scrollbarGutter: Math.round(sb),
            viewerWidthClassicScrollbar:
              viewerWidth > 0 ? Math.max(0, viewerWidth - Math.max(0, classicSb - Math.round(sb))) : 0,
            viewerShowsDimensions,
          };
        }, CLASSIC_SCROLLBAR_PX);

        // Measure viewer header (switching to preview pane if single-pane mode).
        await showPane(page, 'preview');
        await settle(page);
        const viewerWidthNow = await page.evaluate(() => {
          const el =
            document.querySelector<HTMLElement>('.preview-pane') ??
            document.querySelector<HTMLElement>('.main-area');
          return el ? Math.round(el.getBoundingClientRect().width) : 0;
        });
        const header = await measureHeader(page);
        const viewerShowsDimsNow = await page.evaluate(() => {
          const text = (
            document.querySelector<HTMLElement>('.preview-header .header-size')?.textContent ?? ''
          ).trim();
          return /\d+\s*×\s*\d+/.test(text);
        });

        let compareFoldStates: Record<string, HeaderMetrics | null> | undefined;
        if (stateId === '04-compare-split' || stateId === '26-compare-boxes') {
          compareFoldStates = {};
          const detailsBtn = page.locator('.compare-header .compare-toggle', { hasText: 'Details' });
          const mediaBtn = page.locator('.compare-header .compare-toggle', { hasText: 'Media' });
          compareFoldStates['initial'] = header;
          if (await detailsBtn.isVisible().catch(() => false)) {
            await detailsBtn.click();
            await settle(page);
            compareFoldStates['details-toggled'] = await measureHeader(page);
            await detailsBtn.click();
            await settle(page);
          }
          if (await mediaBtn.isVisible().catch(() => false)) {
            await mediaBtn.click();
            await settle(page);
            compareFoldStates['media-toggled'] = await measureHeader(page);
            await mediaBtn.click();
            await settle(page);
          }
        }

        // Measure Media tabs.
        await showPane(page, 'media');
        await settle(page);
        const mediaTabs = await measureMediaTabs(page);

        // Measure Enhance panel.
        await showPane(page, 'enhance');
        await settle(page);
        const enhance = await measureEnhance(page, viewerShowsDimsNow || shell.viewerShowsDimensions);

        // Return to spec's default pane for the full geometry pass.
        if (spec.pane) {
          await showPane(page, spec.pane);
          await settle(page);
        }
        const geom = await geometry(page);

        const finalViewerWidth = shell.viewerWidth || viewerWidthNow;
        const finalMediaWidth = shell.mediaWidth || mediaTabs?.mediaWidth || 0;
        const finalEnhanceWidth = shell.enhanceWidth || enhance?.enhanceWidth || 0;

        records.push({
          size: `${size.width}x${size.height}`,
          width: size.width,
          height: size.height,
          scale,
          state: stateId,
          layoutMode: shell.layoutMode,
          mediaTabsMode: shell.mediaTabsMode,
          compactNavVisible: shell.compactNavVisible,
          mediaWidth: finalMediaWidth,
          enhanceWidth: finalEnhanceWidth,
          viewerWidth: finalViewerWidth,
          scrollbarGutter: shell.scrollbarGutter,
          viewerWidthClassicScrollbar:
            finalViewerWidth > 0
              ? Math.max(0, finalViewerWidth - Math.max(0, CLASSIC_SCROLLBAR_PX - shell.scrollbarGutter))
              : 0,
          header,
          ...(compareFoldStates ? { compareFoldStates } : {}),
          mediaTabs,
          enhance,
          geometry: {
            docOverflow: geom.docOverflow.scrollWidth > geom.docOverflow.viewport + 1,
            clippedCount: geom.clipped.length,
            offscreenCount: geom.offscreenNoScroll.length,
            coveredCount: geom.covered.length,
            textOverlapCount: geom.textOverlapCount,
            clipped: geom.clipped,
            textOverlaps: geom.textOverlaps,
          },
        });

        expect(errors, `page errors on ${stateId} at ${size.width}x${size.height}@${scale}`).toEqual([]);
      }

      const tag = process.env.U1_WIDTHS_TAG ?? '';
      const filePrefix = tag ? `widths-${tag}-cell` : 'widths-cell';
      saveJson(`${filePrefix}-${size.width}x${size.height}-${scale}`, records);
      writeAggregate();
    });
  }
}
