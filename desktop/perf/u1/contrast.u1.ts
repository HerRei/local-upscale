// Text contrast measured from computed styles: each visible text element's colour, blended over
// the first opaque background up its ancestors. Elements over an image, canvas, video or a
// background image are skipped (axe marks those "incomplete"). Disabled controls are listed apart
// (WCAG 1.4.3 exempts inactive components).
import { expect, test, type Page } from '@playwright/test';
import { open, saveJson, themed, type Theme } from './lib';
import { STATES, prepare } from './states';

const PICK = /^(01|02|04|06|07|08|09|11|12|13|14|15|19|22|23|25|27)-/;

async function measure(page: Page) {
  return page.evaluate(() => {
    type RGBA = [number, number, number, number];
    const parse = (c: string): RGBA | null => {
      const m = c.match(/rgba?\(([^)]+)\)/);
      if (!m) return null;
      const p = m[1]
        .split(/[ ,/]+/)
        .filter(Boolean)
        .map(Number);
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    };
    const over = (top: RGBA, under: RGBA): RGBA => {
      const a = top[3] + under[3] * (1 - top[3]);
      if (a === 0) return [0, 0, 0, 0];
      return [0, 1, 2]
        .map((i) => (top[i] * top[3] + under[i] * under[3] * (1 - top[3])) / a)
        .concat(a) as RGBA;
    };
    const lum = (c: RGBA) =>
      [0, 1, 2]
        .map((i) => c[i] / 255)
        .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
        .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
    const ratio = (a: RGBA, b: RGBA) => {
      const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
      return (x + 0.05) / (y + 0.05);
    };
    const background = (el: Element): RGBA | 'skip' => {
      const layers: RGBA[] = [];
      for (let n: Element | null = el; n; n = n.parentElement) {
        const s = getComputedStyle(n);
        if (
          s.backgroundImage &&
          s.backgroundImage !== 'none' &&
          !s.backgroundImage.startsWith('linear-gradient')
        )
          return 'skip';
        const bg = parse(s.backgroundColor);
        if (bg && bg[3] > 0) {
          layers.push(bg);
          if (bg[3] >= 1) break;
        }
      }
      let acc: RGBA = [255, 255, 255, 1];
      for (const layer of layers.reverse()) acc = over(layer, acc);
      return acc;
    };
    const overMedia = (el: Element) => {
      const r = el.getBoundingClientRect();
      const x = r.left + r.width / 2;
      const y = r.top + r.height / 2;
      return document
        .elementsFromPoint(x, y)
        .some(
          (n) =>
            n !== el &&
            !n.contains(el) &&
            ['IMG', 'CANVAS', 'VIDEO'].includes(n.tagName) &&
            !el.contains(n),
        );
    };
    const out: Record<string, unknown>[] = [];
    let checked = 0;
    const seen = new Set<string>();
    for (const el of document.querySelectorAll<HTMLElement>('body *')) {
      const text = [...el.childNodes]
        .filter((n) => n.nodeType === 3)
        .map((n) => n.textContent ?? '')
        .join('')
        .trim();
      if (!text) continue;
      const r = el.getBoundingClientRect();
      if (
        r.width < 2 ||
        r.height < 2 ||
        r.bottom < 0 ||
        r.right < 0 ||
        r.top > innerHeight ||
        r.left > innerWidth
      )
        continue;
      const s = getComputedStyle(el);
      if (s.visibility === 'hidden' || Number(s.opacity) === 0) continue;
      let opacity = 1;
      for (let n: Element | null = el; n; n = n.parentElement)
        opacity *= Number(getComputedStyle(n).opacity);
      if (opacity < 0.05) continue;
      const bg = background(el);
      if (bg === 'skip' || overMedia(el)) continue;
      const fg0 = parse(s.color);
      if (!fg0) continue;
      const fg = over([fg0[0], fg0[1], fg0[2], fg0[3] * opacity], bg);
      const cr = ratio(fg, bg);
      checked++;
      const size = parseFloat(s.fontSize);
      const bold = Number(s.fontWeight) >= 700;
      const large = size >= 24 || (bold && size >= 18.66);
      const need = large ? 3 : 4.5;
      if (cr >= need) continue;
      const disabled = Boolean(
        el.closest(
          'button:disabled, input:disabled, select:disabled, [aria-disabled="true"], fieldset:disabled, .disabled, [inert]',
        ),
      );
      const key = `${el.tagName}.${el.className}|${text.slice(0, 30)}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({
        el: `${el.tagName.toLowerCase()}${
          el.className && typeof el.className === 'string'
            ? '.' +
              el.className
                .trim()
                .split(/\s+/)
                .filter((c) => !c.startsWith('svelte-'))
                .join('.')
            : ''
        }`,
        text: text.slice(0, 60),
        ratio: Math.round(cr * 100) / 100,
        need,
        size,
        weight: s.fontWeight,
        color: s.color,
        opacity: Math.round(opacity * 100) / 100,
        bg: `rgb(${bg.slice(0, 3).map(Math.round).join(',')})`,
        disabled,
        at: [Math.round(r.left), Math.round(r.top)],
      });
    }
    return { checked, fails: out };
  });
}

// A state is ready when its last visible element is there. State 22 has a job running: the
// lock line "Locked while running" in the Enhance header marks it, so wait for that instead of
// a fixed pause. (The lock line timing of 0.8.0 task C-6 will extend this table.)
const READY: Record<string, string> = { '22-job-failed': 'Locked while running' };
const PICKED = STATES.filter((s) => PICK.test(s.id));

test('contrast covers state 22 and every other picked state', () => {
  expect(PICKED).toHaveLength(17);
  expect(PICKED.map((s) => s.id)).toContain('22-job-failed');
});

for (const spec of PICKED) {
  for (const theme of ['dark', 'light'] as Theme[]) {
    test(`contrast ${spec.id} ${theme}`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' });
      const errors = await open(page, themed(spec.scenario, theme, spec.settings));
      await prepare(page, spec);
      const ready = READY[spec.id];
      if (ready) await expect(page.getByText(ready).first()).toBeVisible();
      await page.waitForTimeout(300);
      const result = await measure(page);
      saveJson(`contrast-${spec.id}__${theme}`, result);
      expect(errors, 'page errors').toEqual([]);
      expect(result.checked, 'text elements measured').toBeGreaterThan(0);
    });
  }
}
