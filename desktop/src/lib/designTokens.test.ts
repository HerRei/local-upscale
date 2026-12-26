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
  transition: 0,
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

function collectSources(): string[] {
  const out = [readFileSync(STYLES_PATH, 'utf8')];
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(svelte|ts)$/.test(entry.name) && !/\.test\.ts$/.test(entry.name)) {
        out.push(readFileSync(full, 'utf8'));
      }
    }
  };
  walk(SRC_DIR);
  return out;
}

describe('design tokens: base fixes', () => {
  it('uses no custom property that is defined nowhere', () => {
    const sources = collectSources();
    const defined = new Set<string>();
    const used = new Set<string>();
    for (const source of sources) {
      for (const m of source.matchAll(/(?:^|[^\w-])(--[\w-]+)\s*:/g)) defined.add(m[1]);
      for (const m of source.matchAll(/setProperty\(\s*['"](--[\w-]+)['"]/g)) defined.add(m[1]);
      for (const m of source.matchAll(/var\(\s*(--[\w-]+)/g)) used.add(m[1]);
    }
    const undefinedTokens = [...used].filter((name) => !defined.has(name)).sort();
    expect(undefinedTokens).toEqual([]);
  });

  it('has no font size without --ui-scale', () => {
    const unscaled: string[] = [];
    const sources: Array<{ name: string; css: string }> = [
      { name: 'styles.css', css: readFileSync(STYLES_PATH, 'utf8') },
    ];
    for (const file of collectSvelteFiles(SRC_DIR)) {
      for (const match of readFileSync(file, 'utf8').matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)) {
        sources.push({ name: file.slice(SRC_DIR.length + 1), css: match[1] });
      }
    }
    for (const { name, css } of sources) {
      for (const { selector, body } of parseRules(css)) {
        for (const rawDecl of body.split(';')) {
          const decl = rawDecl.trim();
          const colon = decl.indexOf(':');
          if (colon === -1) continue;
          const prop = decl.slice(0, colon).trim();
          if (prop !== 'font-size' && prop !== 'font') continue;
          const value = decl
            .slice(colon + 1)
            .replace(/var\(--text-[\w-]+\)/g, '')
            .replace(/calc\([^()]*var\(--ui-scale\)[^()]*\)/g, '');
          if (/\d(?:\.\d+)?px\b/.test(value)) unscaled.push(`${name}: ${selector} { ${decl} }`);
        }
      }
    }
    expect(unscaled).toEqual([]);
  });

  it('has one focus ring, no scrim blur and no raw motion durations', () => {
    const sources = [
      { name: 'styles.css', css: readFileSync(STYLES_PATH, 'utf8') },
      ...collectSvelteFiles(SRC_DIR).flatMap((file) =>
        [...readFileSync(file, 'utf8').matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map((m) => ({
          name: file.slice(SRC_DIR.length + 1),
          css: m[1],
        })),
      ),
    ];
    const problems: string[] = [];
    for (const { name, css } of sources) {
      for (const { selector, body } of parseRules(css)) {
        if (/backdrop-filter\s*:/.test(body))
          problems.push(`${name}: ${selector}: backdrop-filter`);
        // Forced-colour rules (system colours) and the focus-less resets are the only others.
        const outline = /outline:\s*([^;]+)/.exec(body)?.[1].trim();
        if (outline && /var\(--focus\)/.test(outline)) {
          const offset = /outline-offset:\s*([^;]+)/.exec(body)?.[1].trim();
          if (outline !== '2px solid var(--focus)')
            problems.push(`${name}: ${selector}: ${outline}`);
          if (offset !== '1px' && offset !== '-2px')
            problems.push(`${name}: ${selector}: offset ${offset}`);
        }
        const motion = /(?:^|[;\s])(?:transition|transition-duration)\s*:\s*([^;]+)/.exec(
          body,
        )?.[1];
        if (motion && DURATION_RE.test(motion)) problems.push(`${name}: ${selector}: ${motion}`);
      }
    }
    expect(problems).toEqual([]);
  });

  it('dims every disabled control by the one --disabled-opacity token', () => {
    const sources = [
      { name: 'styles.css', css: readFileSync(STYLES_PATH, 'utf8') },
      ...collectSvelteFiles(SRC_DIR).flatMap((file) =>
        [...readFileSync(file, 'utf8').matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map((m) => ({
          name: file.slice(SRC_DIR.length + 1),
          css: m[1],
        })),
      ),
    ];
    const notToken: string[] = [];
    let dimmed = 0;
    for (const { name, css } of sources) {
      for (const { selector, body } of parseRules(css)) {
        if (!/:disabled|\[aria-disabled=|\.disabled\b/.test(selector)) continue;
        const opacity = /(?:^|[;\s])opacity\s*:\s*([^;]+)/.exec(body)?.[1].trim();
        if (!opacity) continue;
        // The high-contrast rule keeps its own, higher value on purpose.
        if (selector.includes("[data-contrast='high']")) continue;
        if (opacity === 'var(--disabled-opacity)') dimmed += 1;
        else notToken.push(`${name}: ${selector.replace(/\s+/g, ' ')}: ${opacity}`);
      }
    }
    // Disabled controls that keep their own value: resets to 1 (a part of a disabled control that
    // stays opaque, including D79 locked-panel readable values) and values outside the 0.35 / 0.38 /
    // 0.4 / 0.6 family this step unifies.
    const kept = [
      'styles.css: .enhance-pane .sheet .seg-inline button.active:disabled: 1',
      'styles.css: .enhance-pane .sheet .sheet-model-trigger:disabled: 1',
      "styles.css: .enhance-pane .sheet input[type='range']:disabled: 1",
      "styles.css: .enhance-pane .sheet input[type='range']:disabled::-moz-range-thumb: 0",
      "styles.css: .enhance-pane .sheet input[type='range']:disabled::-webkit-slider-thumb: 0",
      'styles.css: .enhance-pane .sheet select:disabled: 1',
      "styles.css: .fix-check.disabled input[type='checkbox']: 1",
      "styles.css: .processing-settings:disabled .fix-row:has(input[type='checkbox']:checked) :is(.fix-check, .fix-name, .fix-value, input[type='checkbox']): 1",
      'styles.css: .processing-settings:disabled .help-tip: 1',
      'styles.css: .processing-settings:disabled .seg-inline button.active: 1',
      'styles.css: .processing-settings:disabled :is(.upscale-model-trigger, .edit-model-trigger, .fix-value, .select-trigger): 1',
      "styles.css: .processing-settings:disabled input[type='range']: 1",
      "styles.css: .processing-settings:disabled input[type='range']::-moz-range-thumb: 0",
      "styles.css: .processing-settings:disabled input[type='range']::-webkit-slider-thumb: 0",
      "styles.css: .processing-settings:disabled label input[type='checkbox']: 1",
      'styles.css: .processing-settings:disabled select: 1',
      'styles.css: .composer-tool:disabled: 0.55',
      'styles.css: .switch:disabled: 0.45',
      'styles.css: .patch-view-btn:disabled: 0.52',
      'styles.css: .patch-back-btn:disabled: 0.52',
      'ModelPicker.svelte: .picker-option:disabled: 0.6',
      'ModelPicker.svelte: .picker-option.chosen:disabled: 1',
      'OutputsList.svelte: .pick-box:disabled: 0.45',
      "styles.css: :is(button, input, select):disabled, [aria-disabled='true']: 1 !important",
    ];
    expect(notToken.sort()).toEqual(kept.sort());
    expect(dimmed).toBe(25);
    expect(readFileSync(STYLES_PATH, 'utf8')).toMatch(/--disabled-opacity:\s*0\.4;/);
  });

  it('uses only the token font weights in styles.css', () => {
    const css = stripComments(readFileSync(STYLES_PATH, 'utf8'));
    const odd = [...css.matchAll(/font-weight:\s*(\d+)\s*;/g)]
      .map((m) => m[1])
      .filter((w) => !['400', '500', '600'].includes(w));
    expect(odd).toEqual([]);
  });

  it('consolidates button variant class signatures to at most 10', () => {
    const VARIANT_CLASSES = new Set([
      'button',
      'link-button',
      'notice-button',
      'primary',
      'danger',
      'ghost',
      'compact',
      'accent-outline',
      'icon-only',
      'icon-button',
      'full',
    ]);
    const signatures = new Set<string>();
    for (const file of collectSvelteFiles(SRC_DIR)) {
      const source = readFileSync(file, 'utf8');
      for (const match of source.matchAll(/<button\b([^>]*)>/g)) {
        const attrs = match[1];
        const staticClasses = /\bclass="([^"]*)"/.exec(attrs)?.[1].split(/\s+/) ?? [];
        const dynamicClasses = [...attrs.matchAll(/\bclass:([\w-]+)/g)].map((m) => m[1]);
        const variants = [...new Set([...staticClasses, ...dynamicClasses])]
          .filter((token) => VARIANT_CLASSES.has(token))
          .sort();
        if (variants.length > 0) signatures.add(variants.join(' '));
      }
    }
    expect(
      [...signatures].sort().length,
      `signatures: ${[...signatures].sort().join(', ')}`,
    ).toBeLessThanOrEqual(10);
  });

  it('guards 150% rail/status overflow, viewer error banner clearance, and collapsed zoom HUD visibility (C3-02, C3-04, C3-11)', () => {
    const rules = [...parseRules(readFileSync(STYLES_PATH, 'utf8'))];
    const bodyOf = (pattern: RegExp) =>
      rules
        .filter(({ selector }) => pattern.test(selector.replace(/\s+/g, ' ')))
        .map(({ body }) => body)
        .join('\n');

    // C3-02: full-width inline errors lift above Original | Split | Result when no .video-hud is shown.
    const noHudBannerRule = rules.find(({ selector }) =>
      selector
        .replace(/\s+/g, ' ')
        .includes('.canvas-well:has(.comparison-view-pill):not(:has(.video-hud))'),
    );
    expect(noHudBannerRule?.selector).toContain('.viewer-inline-message');
    expect(noHudBannerRule?.selector).toContain('.video-comparison-load-error');

    // C3-04: .rail-item does not flex-shrink to 30px at 150% scale, and .status-line-2 clips/ellipsises its link.
    expect(bodyOf(/^\.rail-item$/)).toMatch(/flex-shrink\s*:\s*0\b/);
    expect(bodyOf(/^\.status-line-2$/)).toMatch(/overflow\s*:\s*hidden\b/);
    expect(bodyOf(/^\.status-line-2 \.link-button$/)).toMatch(/overflow\s*:\s*hidden\b/);
    expect(bodyOf(/^\.status-line-2 \.link-button$/)).toMatch(/text-overflow\s*:\s*ellipsis\b/);

    // C3-11: collapsed .zoom-hud-actions hides off-screen children until .shown or :focus-within.
    expect(bodyOf(/^\.zoom-hud-actions$/)).toMatch(/visibility\s*:\s*hidden\b/);
    expect(bodyOf(/^\.zoom-hud\.shown \.zoom-hud-actions/)).toMatch(/visibility\s*:\s*visible\b/);
  });
});
