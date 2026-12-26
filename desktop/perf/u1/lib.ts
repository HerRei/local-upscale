// Window audit harness (U1). Opens the real Svelte window against the
// mocked host (e2e/fake-host.ts) and collects screenshots, axe results and a geometry pass.
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Page } from '@playwright/test';
import { installFakeHost, type Scenario } from '../../e2e/fake-host';

export const NOTES = process.env.U1_OUT ?? join(dirname(fileURLToPath(import.meta.url)), 'out');
export const SHOTS = join(NOTES, 'shots');
export const DATA = join(NOTES, 'data');
mkdirSync(SHOTS, { recursive: true });
mkdirSync(DATA, { recursive: true });

export type Theme = 'dark' | 'light' | 'black';

export function themed(
  base: Scenario,
  theme: Theme,
  extra: Record<string, unknown> = {},
): Scenario {
  return {
    ...base,
    welcome: base.welcome ?? false,
    settings: { ...(base.settings ?? {}), appearance: theme, ...extra },
  };
}

/** Like e2e/app.ts openApp, without its "no dialog" assertion (first-run states have one). */
export async function open(page: Page, scenario: Scenario): Promise<string[]> {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(String(error)));
  await page.addInitScript(() => {
    const fixedNow = Date.parse('2026-12-01T12:00:00Z');
    const OrigDate = Date;
    class FixedDate extends OrigDate {
      constructor(...args: unknown[]) {
        if (args.length === 0) super(fixedNow);
        else super(...(args as [number]));
      }
      static now() {
        return fixedNow;
      }
    }
    window.Date = FixedDate as unknown as DateConstructor;
  });
  await installFakeHost(page, scenario);
  await page.goto('/');
  await page.locator('.app-shell:not(.booting)').waitFor({ state: 'visible', timeout: 20_000 });
  return errors;
}

export async function dismissNotice(page: Page): Promise<void> {
  const later = page.getByRole('button', { name: 'Not now' });
  if (
    await later
      .first()
      .isVisible()
      .catch(() => false)
  )
    await later.first().click();
}

export async function settle(page: Page): Promise<void> {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.race([
      Promise.all([...document.images].map((img) => img.decode().catch(() => {}))),
      new Promise((r) => setTimeout(r, 1500)),
    ]);
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  });
}

export async function shot(page: Page, name: string): Promise<string> {
  await settle(page);
  const path = join(SHOTS, `${name}.png`);
  await page.screenshot({ path, animations: 'disabled', caret: 'hide' });
  return path;
}

export function saveJson(name: string, value: unknown): void {
  writeFileSync(join(DATA, `${name}.json`), JSON.stringify(value, null, 2));
}

/**
 * Geometry pass, run in the page. Reports: small hit targets (< 24 × 24 CSS px, with the WCAG
 * 2.5.8 spacing exception computed), truncated text, horizontal overflow, interactive elements
 * clipped or outside the viewport with no scrolling ancestor, interactive elements covered at
 * their centre by something else, and overlapping text boxes. Also a census of rendered font
 * sizes.
 */
export async function geometry(page: Page) {
  return page.evaluate(() => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const describe = (el: Element): string => {
      const h = el as HTMLElement;
      const cls =
        typeof h.className === 'string'
          ? h.className.trim().split(/\s+/).slice(0, 3).join('.')
          : '';
      const label =
        h.getAttribute('aria-label') ||
        h.getAttribute('title') ||
        (h.innerText || h.textContent || '').trim().replace(/\s+/g, ' ');
      return `${el.tagName.toLowerCase()}${h.id ? '#' + h.id : ''}${cls ? '.' + cls : ''} "${(label || '').slice(0, 50)}"`;
    };
    const shown = (el: Element): boolean => {
      const h = el as HTMLElement;
      if (typeof h.checkVisibility === 'function') {
        if (!h.checkVisibility({ opacityProperty: true, visibilityProperty: true } as never))
          return false;
      }
      const r = h.getBoundingClientRect();
      return r.width > 0.5 && r.height > 0.5;
    };
    const inertOrHidden = (el: Element): boolean =>
      Boolean(el.closest('[inert], [aria-hidden="true"]'));
    const modal =
      [...document.querySelectorAll('[role="dialog"][aria-modal="true"], dialog[open]')]
        .filter(shown)
        .pop() ?? null;
    const scope = (el: Element) => !modal || modal.contains(el);
    const INTERACTIVE =
      'button, a[href], input:not([type="hidden"]), select, textarea, summary, [role="button"], [role="tab"], [role="checkbox"], [role="radio"], [role="switch"], [role="menuitem"], [role="menuitemradio"], [role="slider"], [role="option"], [role="link"], [tabindex]:not([tabindex="-1"])';
    const targets = [...document.querySelectorAll(INTERACTIVE)].filter(
      (el) => shown(el) && !inertOrHidden(el) && scope(el) && !(el as HTMLButtonElement).disabled,
    );
    const rect = (el: Element) => {
      const r = el.getBoundingClientRect();
      return {
        x: Math.round(r.x),
        y: Math.round(r.y),
        w: Math.round(r.width),
        h: Math.round(r.height),
      };
    };
    const scrollableAncestor = (el: Element): Element | null => {
      for (let p = el.parentElement; p; p = p.parentElement) {
        const s = getComputedStyle(p);
        const sy = /(auto|scroll)/.test(s.overflowY) && p.scrollHeight > p.clientHeight + 1;
        const sx = /(auto|scroll)/.test(s.overflowX) && p.scrollWidth > p.clientWidth + 1;
        if (sx || sy) return p;
      }
      return null;
    };
    const clipRect = (el: Element) => {
      // The part of el that survives every clipping ancestor and the viewport.
      const r = el.getBoundingClientRect();
      let x0 = r.left,
        y0 = r.top,
        x1 = r.right,
        y1 = r.bottom;
      for (let p = el.parentElement; p; p = p.parentElement) {
        const s = getComputedStyle(p);
        if (s.overflowX !== 'visible' || s.overflowY !== 'visible') {
          const pr = p.getBoundingClientRect();
          if (s.overflowX !== 'visible') {
            x0 = Math.max(x0, pr.left);
            x1 = Math.min(x1, pr.right);
          }
          if (s.overflowY !== 'visible') {
            y0 = Math.max(y0, pr.top);
            y1 = Math.min(y1, pr.bottom);
          }
        }
        if (s.position === 'fixed') break;
      }
      x0 = Math.max(x0, 0);
      y0 = Math.max(y0, 0);
      x1 = Math.min(x1, vw);
      y1 = Math.min(y1, vh);
      const area = Math.max(0, x1 - x0) * Math.max(0, y1 - y0);
      return { share: area / Math.max(1, r.width * r.height) };
    };

    // 1. Small hit targets.
    const rects = targets.map((el) => ({ el, r: el.getBoundingClientRect() }));
    const smallTargets = rects
      .filter(({ r }) => r.width < 24 || r.height < 24)
      .map(({ el, r }) => {
        const cx = r.left + r.width / 2;
        const cy = r.top + r.height / 2;
        // WCAG 2.5.8 spacing exception: a 24 px circle on the target's centre meets no other target.
        const spaced = rects.every(({ el: other, r: o }) => {
          if (other === el || other.contains(el) || el.contains(other)) return true;
          const nx = Math.max(o.left, Math.min(cx, o.right));
          const ny = Math.max(o.top, Math.min(cy, o.bottom));
          return Math.hypot(nx - cx, ny - cy) >= 12;
        });
        const label = el.closest('label');
        return {
          el: describe(el),
          ...rect(el),
          spacingException: spaced,
          insideLabel: Boolean(label),
        };
      });

    // 2. Truncated text: an element with its own text whose content is wider/taller than its box.
    const truncated: {
      el: string;
      x: number;
      y: number;
      w: number;
      h: number;
      scrollW: number;
      scrollH: number;
      how: string;
      text: string;
    }[] = [];
    for (const el of document.querySelectorAll('body *')) {
      if (!shown(el) || inertOrHidden(el) || !scope(el)) continue;
      const own = [...el.childNodes].some((n) => n.nodeType === 3 && (n.textContent ?? '').trim());
      if (!own) continue;
      const h = el as HTMLElement;
      const s = getComputedStyle(h);
      const clipsX = s.overflowX !== 'visible' || s.textOverflow === 'ellipsis';
      const clipsY = s.overflowY !== 'visible' || s.webkitLineClamp !== 'none';
      const overX =
        h.scrollWidth > h.clientWidth + 1 && clipsX && !/(auto|scroll)/.test(s.overflowX);
      const overY =
        h.scrollHeight > h.clientHeight + 2 && clipsY && !/(auto|scroll)/.test(s.overflowY);
      if (overX || overY)
        truncated.push({
          el: describe(el),
          ...rect(el),
          scrollW: h.scrollWidth,
          scrollH: h.scrollHeight,
          how: [
            overX ? (s.textOverflow === 'ellipsis' ? 'ellipsis' : 'clip-x') : '',
            overY ? 'clip-y' : '',
          ]
            .filter(Boolean)
            .join('+'),
          text: (h.textContent ?? '').trim().replace(/\s+/g, ' ').slice(0, 80),
        });
    }

    // 3. Horizontal overflow of the page and of containers that scroll sideways.
    const docOverflow = {
      scrollWidth: document.documentElement.scrollWidth,
      viewport: vw,
      scrollHeight: document.documentElement.scrollHeight,
      viewportH: vh,
    };
    const sideScrollers = [...document.querySelectorAll('body *')]
      .filter((el) => {
        if (!shown(el) || !scope(el)) return false;
        const s = getComputedStyle(el);
        return /(auto|scroll)/.test(s.overflowX) && el.scrollWidth > el.clientWidth + 1;
      })
      .map((el) => ({
        el: describe(el),
        ...rect(el),
        scrollWidth: el.scrollWidth,
        clientWidth: el.clientWidth,
      }));

    // 4. Interactive elements clipped by a non-scrolling ancestor or the viewport.
    const clipped = targets
      .map((el) => ({ el, c: clipRect(el), sc: scrollableAncestor(el) }))
      .filter(({ c, sc }) => c.share < 0.98 && !sc)
      .map(({ el, c }) => ({
        el: describe(el),
        ...rect(el),
        visibleShare: Number(c.share.toFixed(2)),
      }));
    const offscreenNoScroll = targets
      .filter((el) => {
        const r = el.getBoundingClientRect();
        return (
          (r.right > vw + 1 || r.bottom > vh + 1 || r.left < -1 || r.top < -1) &&
          !scrollableAncestor(el)
        );
      })
      .map((el) => ({ el: describe(el), ...rect(el) }));

    // 5. Covered: what is on top at the centre of each visible interactive element.
    const covered = targets
      .map((el) => {
        const r = el.getBoundingClientRect();
        const cx = Math.min(vw - 1, Math.max(0, r.left + r.width / 2));
        const cy = Math.min(vh - 1, Math.max(0, r.top + r.height / 2));
        if (r.left + r.width / 2 > vw || r.top + r.height / 2 > vh) return null;
        const top = document.elementFromPoint(cx, cy);
        if (!top || top === el || el.contains(top) || top.contains(el)) return null;
        // A label wrapping its control is fine.
        if (top.closest('label') && top.closest('label')!.contains(el)) return null;
        if (el.closest('label') && el.closest('label')!.contains(top)) return null;
        return { el: describe(el), ...rect(el), coveredBy: describe(top) };
      })
      .filter(Boolean);

    // 6. Overlapping text leaves (not ancestor/descendant), both topmost somewhere.
    const leaves = [...document.querySelectorAll('body *')].filter((el) => {
      if (!shown(el) || inertOrHidden(el) || !scope(el)) return false;
      return [...el.childNodes].some((n) => n.nodeType === 3 && (n.textContent ?? '').trim());
    });
    const textOverlaps: { a: string; b: string; area: number; at: { x: number; y: number } }[] = [];
    const lr = leaves.map((el) => ({ el, r: el.getBoundingClientRect() }));
    for (let i = 0; i < lr.length; i++)
      for (let j = i + 1; j < lr.length; j++) {
        const a = lr[i],
          b = lr[j];
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        const ix = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
        const iy = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
        if (ix > 2 && iy > 2 && ix * iy > 20) {
          const cx = Math.max(a.r.left, b.r.left) + ix / 2;
          const cy = Math.max(a.r.top, b.r.top) + iy / 2;
          textOverlaps.push({
            a: describe(a.el),
            b: describe(b.el),
            area: Math.round(ix * iy),
            at: { x: Math.round(cx), y: Math.round(cy) },
          });
        }
      }

    // 7. Font-size census of rendered text.
    const sizes: Record<string, number> = {};
    for (const el of leaves) {
      const s = getComputedStyle(el);
      const key = `${parseFloat(s.fontSize)}px/${s.fontWeight}`;
      sizes[key] = (sizes[key] ?? 0) + 1;
    }

    return {
      viewport: { w: vw, h: vh },
      modal: modal ? describe(modal) : null,
      targetCount: targets.length,
      smallTargets,
      truncated,
      docOverflow,
      sideScrollers,
      clipped,
      offscreenNoScroll,
      covered,
      textOverlaps: textOverlaps.slice(0, 60),
      textOverlapCount: textOverlaps.length,
      fontSizes: sizes,
    };
  });
}
