import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { deriveAccentTokens } from './accent';
import { smallestCvdDistance } from './cvd';

const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)];

function splitSelectors(rawSelector: string): string[] {
  return rawSelector
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replaceAll("'", '"')
    .split(',')
    .map((s) => s.trim().replace(/\s+/g, ' '))
    .filter(Boolean);
}

function tokensForSelector(target: string): string[] {
  const names: string[] = [];
  for (const [, rawSelector, body] of rules) {
    if (!splitSelectors(rawSelector).includes(target)) continue;
    for (const [, name] of body.matchAll(/(--[\w-]+):\s*([^;]+);/g)) {
      names.push(name);
    }
  }
  return names;
}

function palette(
  theme: 'dark' | 'black' | 'light',
  accessible: boolean,
  high = false,
): Record<string, string> {
  const light = theme === 'light';
  const wanted = [
    ':root',
    ...(light
      ? ['[data-polarity="light"]', '[data-theme="light"]']
      : ['[data-polarity="dark"]', '[data-theme="dark"]']),
    ...(theme === 'black' ? ['[data-theme="black"]'] : []),
    ...(accessible ? ['[data-palette="colour-blind"]'] : []),
    ...(light && accessible ? ['[data-theme="light"][data-palette="colour-blind"]'] : []),
    ...(high ? ['[data-contrast="high"]'] : []),
    ...(light && high ? ['[data-polarity="light"][data-contrast="high"]'] : []),
    ...(accessible && high ? ['[data-contrast="high"][data-palette="colour-blind"]'] : []),
    ...(light && accessible && high
      ? ['[data-polarity="light"][data-contrast="high"][data-palette="colour-blind"]']
      : []),
  ];
  const raw: Record<string, string> = {};
  for (const [, rawSelector, body] of rules) {
    const selectors = splitSelectors(rawSelector);
    if (!selectors.some((selector) => wanted.includes(selector))) continue;
    for (const [, name, value] of body.matchAll(/(--[\w-]+):\s*([^;]+);/g))
      raw[name] = value.trim();
  }
  const resolve = (value: string, depth = 0): string => {
    if (depth > 8) return value;
    const varMatch = value.match(/^var\((--[\w-]+)\)$/);
    if (varMatch) return resolve(raw[varMatch[1]] ?? value, depth + 1);
    const mixMatch = value.match(
      /^color-mix\(in srgb,\s*(.+?)\s+(\d+(?:\.\d+)?)%,\s*transparent\)$/,
    );
    if (mixMatch) {
      const inner = rgb(resolve(mixMatch[1].trim(), depth + 1));
      const alpha = Number(mixMatch[2]) / 100;
      return `rgba(${inner[0]}, ${inner[1]}, ${inner[2]}, ${alpha})`;
    }
    return value;
  };
  const result: Record<string, string> = {};
  for (const [name, value] of Object.entries(raw)) {
    result[name] = resolve(value);
  }
  return result;
}

function rgb(value: string, background = [255, 255, 255]): number[] {
  if (value.startsWith('#')) {
    let hex = value.slice(1);
    if (hex.length === 3) hex = [...hex].map((c) => c + c).join('');
    return [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16));
  }
  const parts = value.match(/[\d.]+/g)!.map(Number);
  return parts
    .slice(0, 3)
    .map((v, i) => v * (parts[3] ?? 1) + background[i] * (1 - (parts[3] ?? 1)));
}

function ratio(a: number[], b: number[]): number {
  const luminance = (color: number[]) =>
    color
      .map((v) => v / 255)
      .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
      .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const values = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (values[1] + 0.05) / (values[0] + 0.05);
}

describe.each([
  ['dark', false],
  ['black', false],
  ['light', false],
  ['dark', true],
  ['black', true],
  ['light', true],
] as const)('contrast theme=%s accessible=%s', (theme, accessible) => {
  it('keeps text legible on its surfaces', () => {
    const light = theme === 'light';
    const p = palette(theme, accessible);
    const pairs = ['--base', '--panel', '--raised'].flatMap((surface) =>
      ['--text', '--secondary'].map((text) => [text, surface]),
    );
    pairs.push(
      ['--on-accent', '--accent'],
      ['--on-accent', '--accent-hi'],
      ['--on-accent', '--accent-press'],
      ['--recipe-button-text', '--accent'],
      ['--danger-text-warm', '--danger-surface'],
      ['--warning-text', '--base'],
      ['--labs-text', '--base'],
      ['--success-strong', '--base'],
    );
    for (const surface of ['--panel', '--raised', '--hover']) {
      pairs.push(['--accent-text', surface]);
    }
    const panel = rgb(p['--panel']);
    expect(ratio(rgb(p['--accent']), panel), '--accent against --panel').toBeGreaterThanOrEqual(3);
    expect(
      ratio(rgb(p['--danger-border'], panel), panel),
      '--danger-border',
    ).toBeGreaterThanOrEqual(3);
    if (light || accessible) {
      expect(
        ratio(rgb(p['--warning-border'], panel), panel),
        '--warning-border',
      ).toBeGreaterThanOrEqual(3);
    }
    for (const [foreground, fill] of [
      ['--danger-text', '--danger-fill'],
      ['--warning-text', '--warning-fill'],
      ['--labs-text', '--labs-fill'],
      ['--success-strong', '--success-fill'],
    ]) {
      expect(
        ratio(rgb(p[foreground]), rgb(p[fill], panel)),
        `${foreground} on ${fill}`,
      ).toBeGreaterThanOrEqual(4.5);
    }
    for (const [foreground, background] of pairs) {
      expect(
        ratio(rgb(p[foreground]), rgb(p[background])),
        `${foreground} on ${background}`,
      ).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe.each([
  ['dark', false],
  ['black', false],
  ['light', false],
  ['dark', true],
  ['black', true],
  ['light', true],
] as const)('high contrast theme=%s accessible=%s', (theme, accessible) => {
  it('meets 7:1 text contrast and 3:1 UI boundary contrast', () => {
    const p = palette(theme, accessible, true);
    const surfaces = ['--base', '--panel', '--raised', '--hover'];
    const textPairs: [string, string][] = ['--base', '--panel', '--raised'].flatMap((surface) =>
      ['--text', '--secondary'].map((text): [string, string] => [text, surface]),
    );
    for (const surface of surfaces) {
      textPairs.push(['--tertiary', surface]);
    }
    textPairs.push(
      ['--secondary', '--hover'],
      ['--chip-text', '--chip-bg'],
      ['--hud-text', '--hud-bg'],
      ['--on-accent', '--accent'],
      ['--on-accent', '--accent-hi'],
      ['--on-accent', '--accent-press'],
      ['--recipe-button-text', '--accent'],
      ['--danger-text-warm', '--danger-surface'],
      ['--warning-text', '--base'],
      ['--labs-text', '--base'],
      ['--success-strong', '--base'],
    );
    for (const surface of ['--panel', '--raised', '--hover']) {
      textPairs.push(['--accent-text', surface]);
    }
    const panel = rgb(p['--panel']);
    for (const [foreground, fill] of [
      ['--danger-text', '--danger-fill'],
      ['--warning-text', '--warning-fill'],
      ['--labs-text', '--labs-fill'],
      ['--success-strong', '--success-fill'],
    ]) {
      expect(
        ratio(rgb(p[foreground]), rgb(p[fill], panel)),
        `${foreground} on ${fill}`,
      ).toBeGreaterThanOrEqual(7);
    }
    for (const [foreground, background] of textPairs) {
      expect(
        ratio(rgb(p[foreground]), rgb(p[background])),
        `${foreground} on ${background}`,
      ).toBeGreaterThanOrEqual(7);
    }

    const uiPairs: [string, string][] = [];
    for (const surface of surfaces) {
      for (const border of ['--border', '--chip-border', '--accent-line', '--focus', '--accent']) {
        uiPairs.push([border, surface]);
      }
    }
    uiPairs.push(
      ['--accent-hi', '--well-checker'],
      ['--accent-hi', '--divider'],
      ['--scrubber-fill', '--scrubber-track'],
      ['--danger-border', '--panel'],
      ['--warning-border', '--panel'],
    );
    for (const [foreground, background] of uiPairs) {
      const bg = rgb(p[background]);
      expect(
        ratio(rgb(p[foreground], bg), bg),
        `${foreground} against ${background}`,
      ).toBeGreaterThanOrEqual(3);
    }
  });
});

describe('high contrast token sets', () => {
  it('keep dark/light and colour-blind token sets symmetric and defined in :root', () => {
    const rootTokens = new Set(tokensForSelector(':root'));
    const block1 = new Set(tokensForSelector('[data-contrast="high"]'));
    const block2 = new Set(tokensForSelector('[data-polarity="light"][data-contrast="high"]'));
    const block3 = new Set(
      tokensForSelector('[data-contrast="high"][data-palette="colour-blind"]'),
    );
    const block4 = new Set(
      tokensForSelector(
        '[data-polarity="light"][data-contrast="high"][data-palette="colour-blind"]',
      ),
    );
    const existingCb = new Set(tokensForSelector('[data-palette="colour-blind"]'));

    expect(block1.size).toBe(121);
    expect(block2).toEqual(block1);
    expect(block3.size).toBe(37);
    expect(block4).toEqual(block3);
    expect(block3).toEqual(existingCb);

    for (const set of [block1, block2, block3, block4]) {
      for (const token of set) {
        expect(rootTokens.has(token), `${token} missing from :root`).toBe(true);
      }
    }
  });
});

describe('colour-blind palette separation', () => {
  it.each([
    ['dark', false, 17],
    ['black', false, 17],
    ['light', false, 11],
    ['dark', true, 10],
    ['black', true, 10],
    ['light', true, 11],
  ] as const)(
    'separates semantic colours across normal, protan, deutan, tritan (theme=%s high=%s)',
    (theme, high, minDistance) => {
      const p = palette(theme, true, high);
      const colors = ['--accent', '--danger', '--warning', '--success-strong'].map((t) => p[t]);
      expect(smallestCvdDistance(colors)).toBeGreaterThanOrEqual(minDistance);
    },
  );

  it('defines a distinct pitch-black ladder for [data-theme="black"]', () => {
    const dark = palette('dark', false);
    const black = palette('black', false);
    expect(black['--stage']).toBe('#000000');
    expect(black['--panel']).not.toBe(dark['--panel']);
    const panel = rgb(black['--panel']);
    const rowHover = rgb(black['--row-hover'], panel);
    const rowSelected = rgb(black['--row-selected'], panel);
    const border = rgb(black['--border'], panel);
    const delta = (a: number[], b: number[]) => Math.max(...a.map((v, i) => Math.abs(v - b[i])));
    expect(delta(panel, rowHover)).toBeGreaterThanOrEqual(3);
    expect(delta(rowHover, rowSelected)).toBeGreaterThanOrEqual(3);
    expect(delta(panel, border)).toBeGreaterThanOrEqual(3);
  });

  it.each([
    [['#006a9f', '#e88b3c', '#e6b547', '#55c8a6'], 7.3],
    [['#006a9f', '#9c3e00', '#765000', '#006749'], 1.4],
    [['#7cc8f0', '#ffa257', '#f0c35a', '#6fd9b9'], 2.6],
    [['#004f78', '#7d3100', '#5e4000', '#004f38'], 1.2],
  ])('reproduces dc2bb271 minimum CVD distances (%j -> %s)', (colors, expected) => {
    expect(Math.abs(smallestCvdDistance(colors) - expected)).toBeLessThanOrEqual(0.1);
  });
});

describe('custom accent contrast across every theme', () => {
  const CUSTOM_SAMPLES = [
    ['very light', '#f5f5f5'],
    ['very dark', '#111122'],
    ['saturated', '#ff0066'],
  ] as const;

  describe.each([
    ['dark', false, false],
    ['black', false, false],
    ['light', false, false],
    ['dark', true, false],
    ['black', true, false],
    ['light', true, false],
    ['dark', false, true],
    ['black', false, true],
    ['light', false, true],
    ['dark', true, true],
    ['black', true, true],
    ['light', true, true],
  ] as const)('theme=%s accessible=%s high=%s', (theme, accessible, high) => {
    it.each(CUSTOM_SAMPLES)(
      'keeps %s (%s) custom accent tokens contrast-safe',
      (_label, customHex) => {
        const base = palette(theme, accessible, high);
        // Colour-blind and high-contrast modes keep their stylesheet accents (like system accent);
        // standard default palette applies derived custom accent tokens.
        const effective =
          !accessible && !high
            ? {
                ...base,
                ...deriveAccentTokens(customHex, theme),
              }
            : base;
        if (!accessible && !high) {
          effective['--recipe-button-text'] = effective['--on-accent'];
        }

        const minText = high ? 7 : 4.5;
        for (const [foreground, background] of [
          ['--on-accent', '--accent'],
          ['--on-accent', '--accent-hi'],
          ['--on-accent', '--accent-press'],
          ['--recipe-button-text', '--accent'],
        ]) {
          expect(
            ratio(rgb(effective[foreground]), rgb(effective[background])),
            `${foreground} on ${background}`,
          ).toBeGreaterThanOrEqual(minText);
        }
        for (const surface of ['--panel', '--raised', '--hover']) {
          expect(
            ratio(rgb(effective['--accent-text']), rgb(effective[surface])),
            `--accent-text on ${surface}`,
          ).toBeGreaterThanOrEqual(minText);
        }
        const panel = rgb(effective['--panel']);
        const accentEdge = effective['--accent-edge'];
        if (accentEdge === 'transparent') {
          expect(
            ratio(rgb(effective['--accent']), panel),
            '--accent against --panel',
          ).toBeGreaterThanOrEqual(3);
        } else {
          expect(
            ratio(rgb(accentEdge), panel),
            '--accent-edge against --panel',
          ).toBeGreaterThanOrEqual(3);
        }
      },
    );
  });
});
