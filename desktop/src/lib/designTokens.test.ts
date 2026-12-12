import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const STYLES_PATH = join(SRC_DIR, 'styles.css');

const BASELINE = {
  fontSize: 67,
  gap: 70,
  padding: 173,
  margin: 112,
  borderRadius: 8,
  boxShadow: 41,
  transition: 21,
  rawColors: 31,
} as const;

type Family = keyof typeof BASELINE;

const LENGTH_RE = /-?\d+(?:\.\d+)?(?:px|rem|em|pt|vh|vw|vmin|vmax)\b/g;
const DURATION_RE = /\b\d+(?:\.\d+)?m?s\b/g;
const COLOR_RE = /#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\([^)]*\)/g;
const TOKEN_SELECTOR_RE =
  /^(?:(?::root|(?:\[data-[\w-]+(?:=[^\]]+)?\]|:not\(\[data-[\w-]+(?:=[^\]]+)?\]\))+)\s*)+$/;

function collectSvelteFiles(dir: string): string[] {
  const files: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...collectSvelteFiles(full));
    } else if (entry.name.endsWith('.svelte')) {
      files.push(full);
    }
  }
  return files.sort();
}

function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

function isTokenSelector(selector: string): boolean {
  const parts = selector
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);
  return parts.length > 0 && parts.every((part) => TOKEN_SELECTOR_RE.test(part));
}

function* parseRules(css: string): Generator<{ selector: string; body: string }> {
  const stripped = stripComments(css).replace(/@font-face\s*\{[^}]*\}/g, '');
  for (const match of stripped.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    yield { selector: match[1].trim(), body: match[2] };
  }
}

function countMatches(value: string, pattern: RegExp): number {
  return value.match(pattern)?.length ?? 0;
}

export function countRawValues(): Record<Family, number> {
  const counts: Record<Family, number> = {
    fontSize: 0,
    gap: 0,
    padding: 0,
    margin: 0,
    borderRadius: 0,
    boxShadow: 0,
    transition: 0,
    rawColors: 0,
  };

  const sources: Array<{ isMainCss: boolean; css: string }> = [
    { isMainCss: true, css: readFileSync(STYLES_PATH, 'utf8') },
  ];

  for (const file of collectSvelteFiles(SRC_DIR)) {
    const source = readFileSync(file, 'utf8');
    for (const match of source.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)) {
      sources.push({ isMainCss: false, css: match[1] });
    }
  }

  for (const { isMainCss, css } of sources) {
    for (const { selector, body } of parseRules(css)) {
      const tokenBlock = isMainCss && isTokenSelector(selector);
      if (!tokenBlock) {
        counts.rawColors += countMatches(body, COLOR_RE);
      }

      for (const rawDecl of body.split(';')) {
        const decl = rawDecl.trim();
        const colon = decl.indexOf(':');
        if (colon === -1) continue;
        const prop = decl.slice(0, colon).trim();
        const value = decl.slice(colon + 1).trim();
        if (prop.startsWith('--')) continue;

        if (prop === 'font-size') {
          if (
            value !== 'inherit' &&
            value !== 'initial' &&
            value !== 'unset' &&
            !/^var\(--text-[\w-]+\)$/.test(value)
          ) {
            counts.fontSize += 1;
          }
        } else if (prop === 'font') {
          if (value !== 'inherit' && countMatches(value, LENGTH_RE) > 0) {
            counts.fontSize += 1;
          }
        } else if (prop === 'gap' || prop === 'row-gap' || prop === 'column-gap') {
          counts.gap += countMatches(value, LENGTH_RE);
        } else if (prop === 'padding' || prop.startsWith('padding-')) {
          counts.padding += countMatches(value, LENGTH_RE);
        } else if (prop === 'margin' || prop.startsWith('margin-')) {
          counts.margin += countMatches(value, LENGTH_RE);
        } else if (
          prop === 'border-radius' ||
          (prop.startsWith('border-') && prop.endsWith('-radius'))
        ) {
          if (
            ![
              '0',
              'inherit',
              'initial',
              'unset',
              '50%',
              '999px',
              'var(--radius)',
              'var(--radius-surface)',
              'calc(var(--radius) - 1px)',
            ].includes(value)
          ) {
            counts.borderRadius += 1;
          }
        } else if (prop === 'box-shadow') {
          if (
            !['none', 'inherit', 'initial', 'unset', 'var(--elev-1)', 'var(--elev-2)'].includes(
              value,
            )
          ) {
            counts.boxShadow += 1;
          }
        } else if (prop === 'transition' || prop === 'transition-duration') {
          counts.transition += countMatches(value, DURATION_RE);
        }
      }
    }
  }

  return counts;
}

describe('design tokens census', () => {
  it('defines the F1.1 design tokens in :root and light shadow tokens', () => {
    const css = readFileSync(STYLES_PATH, 'utf8');
    const requiredInRoot = [
      '--text-xs',
      '--text-sm',
      '--text-md',
      '--text-lg',
      '--text-xl',
      '--text-2xl',
      '--weight-regular',
      '--weight-medium',
      '--weight-semibold',
      '--leading-none',
      '--leading-ui',
      '--leading-text',
      '--space-1',
      '--space-2',
      '--space-3',
      '--space-4',
      '--space-5',
      '--space-6',
      '--space-7',
      '--control-h',
      '--control-h-compact',
      '--radius',
      '--radius-surface',
      '--shadow-1',
      '--shadow-2',
      '--elev-1',
      '--elev-2',
      '--focus',
      '--dur-1',
      '--dur-2',
      '--ease',
      '--icon-sm',
      '--icon-md',
      '--icon-lg',
      '--disabled-opacity',
    ];
    for (const token of requiredInRoot) {
      expect(css, `${token} missing from styles.css`).toContain(`${token}:`);
    }
  });

  it.each(Object.keys(BASELINE) as Family[])(
    'does not increase raw %s count above baseline',
    (family) => {
      const counts = countRawValues();
      expect(counts[family]).toBeLessThanOrEqual(BASELINE[family]);
    },
  );
});
