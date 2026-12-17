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

// A state is ready when its recovery surface has rendered. State 22 seeds a failed OOM job,
// so wait for its Safe memory recovery action to be visible before measuring contrast.
const READY: Record<string, string> = {
  '22-job-failed': 'Try again with Safe memory',
  '23-download-failed': 'Download interrupted',
};
const PICKED = STATES.filter((s) => PICK.test(s.id));
const ASSERT_ENABLED = new Set(['13-running', '22-job-failed']);

test('contrast covers state 22 and every other picked state', () => {
  expect(PICKED).toHaveLength(17);
  expect(PICKED.map((s) => s.id)).toContain('22-job-failed');
});

for (const spec of PICKED) {
  for (const theme of ['dark', 'light', 'black'] as Theme[]) {
    test(`contrast ${spec.id} ${theme}`, async ({ page }) => {
      const colorScheme = theme === 'light' ? 'light' : 'dark';
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      const errors = await open(page, themed(spec.scenario, theme, spec.settings));
      await prepare(page, spec);
      const ready = READY[spec.id];
      if (ready) await expect(page.getByText(ready).first()).toBeVisible();
      await page.waitForTimeout(300);
      const result = await measure(page);
      saveJson(`contrast-${spec.id}__${theme}`, result);
      expect(errors, 'page errors').toEqual([]);
      expect(result.checked, 'text elements measured').toBeGreaterThan(0);
      if (ASSERT_ENABLED.has(spec.id) || theme === 'black') {
        const enabledFails = result.fails.filter((item) => !item.disabled);
        expect(enabledFails, `enabled contrast fails in ${spec.id} (${theme})`).toEqual([]);
      }
    });
  }
}

for (const theme of ['dark', 'light', 'black'] as Theme[]) {
  test(`contrast locked panel ${theme}`, async ({ page }) => {
    const colorScheme = theme === 'light' ? 'light' : 'dark';
    await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
    const base = STATES.find((s) => s.id === '13-running')!;
    const scenario = {
      ...base.scenario,
      rows: {
        1: { status: 'cancelling' as const, progress: 42 },
        2: { status: 'queued' as const },
      },
      settings: {
        ...(base.scenario.settings ?? {}),
        fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
        fixes: ['noise'],
      },
    };
    const errors = await open(page, themed(scenario, theme));
    await prepare(page, { ...base, scenario });
    // Lock line appears after 0.5 s in reserved space.
    await expect(page.getByText('Locked while running')).toBeVisible();
    const lockedFails = await page.evaluate(() => {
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
      const bgOf = (el: Element): RGBA => {
        const layers: RGBA[] = [];
        for (let n: Element | null = el; n; n = n.parentElement) {
          const bg = parse(getComputedStyle(n).backgroundColor);
          if (bg && bg[3] > 0) {
            layers.push(bg);
            if (bg[3] >= 1) break;
          }
        }
        let acc: RGBA = [255, 255, 255, 1];
        for (const layer of layers.reverse()) acc = over(layer, acc);
        return acc;
      };
      const selectors = [
        '.enhance-pane .pane-heading-lock',
        '.processing-settings .panel-label',
        '.processing-settings .seg-inline button.active',
        '.processing-settings select',
        '.processing-settings .upscale-model-trigger',
        '.processing-settings .fix-row:has(input:checked) .fix-name',
        '.processing-settings .fix-row:has(input:checked) .fix-value',
      ];
      const fails: { sel: string; text: string; ratio: number; opacity: number }[] = [];
      for (const sel of selectors) {
        for (const el of document.querySelectorAll<HTMLElement>(sel)) {
          const r = el.getBoundingClientRect();
          if (r.width < 2 || r.height < 2) continue;
          const s = getComputedStyle(el);
          let opacity = 1;
          for (let n: Element | null = el; n; n = n.parentElement)
            opacity *= Number(getComputedStyle(n).opacity);
          const fg0 = parse(s.color);
          if (!fg0) continue;
          const bg = bgOf(el);
          const fg = over([fg0[0], fg0[1], fg0[2], fg0[3] * opacity], bg);
          const cr = ratio(fg, bg);
          if (cr < 4.5) {
            fails.push({
              sel,
              text: (el.textContent ?? '').trim().slice(0, 40),
              ratio: Math.round(cr * 100) / 100,
              opacity: Math.round(opacity * 100) / 100,
            });
          }
        }
      }
      return fails;
    });
    expect(errors, 'page errors').toEqual([]);
    expect(lockedFails, `locked panel contrast fails (${theme})`).toEqual([]);
  });
}

test('contrast black adjacent hover, selected and border steps stay >= 3 RGB levels apart', async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  const base = STATES.find((s) => s.id === '02-queue')!;
  const errors = await open(page, themed(base.scenario, 'black'));
  await prepare(page, base);

  const steps = await page.evaluate(() => {
    type RGBA = [number, number, number, number];
    const probe = document.createElement('div');
    probe.style.display = 'none';
    document.body.appendChild(probe);
    const resolveColor = (expr: string): RGBA => {
      probe.style.color = '';
      probe.style.color = expr;
      const computed = getComputedStyle(probe).color;
      const m = computed.match(/rgba?\(([^)]+)\)/);
      if (!m) throw new Error(`unparseable colour ${expr} -> ${computed}`);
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
    const maxDelta = (a: RGBA, b: RGBA) =>
      Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]), Math.abs(a[2] - b[2]));

    const stage = resolveColor('var(--stage)');
    const recess = resolveColor('var(--recess)');
    const baseCol = resolveColor('var(--base)');
    const panel = resolveColor('var(--panel)');
    const chrome = resolveColor('var(--chrome)');
    const raised = resolveColor('var(--raised)');
    const hover = resolveColor('var(--hover)');
    const seam = over(resolveColor('var(--pane-seam)'), panel);
    const borderOnPanel = over(resolveColor('var(--border)'), panel);
    const borderOnRaised = over(resolveColor('var(--border)'), raised);
    const rowHover = over(resolveColor('var(--row-hover)'), panel);
    const rowSelected = over(resolveColor('var(--row-selected)'), panel);
    probe.remove();

    const pairs: [string, RGBA, RGBA][] = [
      ['stage -> panel', stage, panel],
      ['recess -> panel', recess, panel],
      ['base -> panel', baseCol, panel],
      ['panel -> chrome', panel, chrome],
      ['chrome -> raised', chrome, raised],
      ['raised -> hover', raised, hover],
      ['panel -> row-hover', panel, rowHover],
      ['row-hover -> row-selected', rowHover, rowSelected],
      ['panel -> border', panel, borderOnPanel],
      ['raised -> border', raised, borderOnRaised],
      ['panel -> pane-seam', panel, seam],
      ['stage -> pane-seam', stage, seam],
    ];
    return {
      theme: document.documentElement.dataset.theme,
      polarity: document.documentElement.dataset.polarity,
      stageRgb: stage.slice(0, 3),
      panelRgb: panel.slice(0, 3),
      pairs: pairs.map(([name, a, b]) => ({
        name,
        a: a.slice(0, 3).map((v) => Math.round(v * 10) / 10),
        b: b.slice(0, 3).map((v) => Math.round(v * 10) / 10),
        delta: Math.round(maxDelta(a, b) * 10) / 10,
      })),
    };
  });

  saveJson('contrast-black-steps', steps);
  expect(errors, 'page errors').toEqual([]);
  expect(steps.theme).toBe('black');
  expect(steps.polarity).toBe('dark');
  // Black must be pitch-black on stage (darker than Dark's #0f0f0f = 15).
  expect(Math.max(...steps.stageRgb)).toBeLessThanOrEqual(4);
  for (const pair of steps.pairs) {
    expect(
      pair.delta,
      `Black step ${pair.name} (${pair.a.join(',')} vs ${pair.b.join(',')})`,
    ).toBeGreaterThanOrEqual(3);
  }
});
