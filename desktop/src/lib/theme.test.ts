// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { createThemeController } from './theme';
import type { UiSettings } from './types';

function mockQuery(matches = false) {
  let listener: (() => void) | undefined;
  return {
    matches,
    addEventListener: vi.fn((_event, fn) => {
      listener = fn as () => void;
    }),
    removeEventListener: vi.fn(),
    fire(next?: boolean) {
      if (next !== undefined) this.matches = next;
      listener?.();
    },
  };
}

describe('appearance', () => {
  it('applies saved settings, follows system changes, and releases its listener', () => {
    let change: (() => void) | undefined;
    const media = {
      matches: false,
      addEventListener: vi.fn((_event, listener) => {
        change = listener as () => void;
      }),
      removeEventListener: vi.fn(),
    };
    const native = vi.fn();
    const theme = createThemeController(media, native);
    theme.apply({ appearance: 'light', colour_blind_palette: true });
    expect(document.documentElement.dataset).toMatchObject({
      theme: 'light',
      polarity: 'light',
      palette: 'colour-blind',
    });
    expect(document.documentElement.style.colorScheme).toBe('light');
    expect(native).toHaveBeenLastCalledWith('light');
    theme.apply({ appearance: 'dark', colour_blind_palette: false });
    expect(document.documentElement.dataset).toMatchObject({
      theme: 'dark',
      polarity: 'dark',
      palette: 'default',
    });
    theme.apply({ appearance: 'system', colour_blind_palette: false });
    expect(native).toHaveBeenLastCalledWith(null);
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement.dataset.polarity).toBe('dark');
    media.matches = true;
    change?.();
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.dataset.polarity).toBe('light');
    theme.dispose();
    expect(media.removeEventListener).toHaveBeenCalledWith('change', change);
  });

  it('resolves contrast and viewer background and reacts to system contrast queries', () => {
    const media = mockQuery(false);
    const prefersContrast = mockQuery(false);
    const forcedColors = mockQuery(false);
    const theme = createThemeController(media, undefined, [prefersContrast, forcedColors]);

    // Settings without contrast and viewer_background default to standard and checker.
    theme.apply({ appearance: 'dark', colour_blind_palette: false });
    expect(document.documentElement.dataset.contrast).toBe('standard');
    expect(document.documentElement.dataset.viewerBg).toBe('checker');

    // System contrast follows prefers-contrast: more.
    theme.apply({ appearance: 'dark', colour_blind_palette: false, contrast: 'system' });
    expect(document.documentElement.dataset.contrast).toBe('standard');
    prefersContrast.fire(true);
    expect(document.documentElement.dataset.contrast).toBe('high');

    // Only forced-colors true also resolves to high.
    prefersContrast.fire(false);
    expect(document.documentElement.dataset.contrast).toBe('standard');
    forcedColors.fire(true);
    expect(document.documentElement.dataset.contrast).toBe('high');

    // Explicit standard ignores active system contrast queries.
    prefersContrast.fire(true);
    theme.apply({ appearance: 'dark', colour_blind_palette: false, contrast: 'standard' });
    expect(document.documentElement.dataset.contrast).toBe('standard');

    // Explicit high stays high when both system queries are false.
    prefersContrast.fire(false);
    forcedColors.fire(false);
    theme.apply({
      appearance: 'dark',
      colour_blind_palette: false,
      contrast: 'high',
      viewer_background: 'grey',
    });
    expect(document.documentElement.dataset.contrast).toBe('high');
    expect(document.documentElement.dataset.viewerBg).toBe('grey');

    // Dispose removes listeners from all three queries.
    theme.dispose();
    expect(media.removeEventListener).toHaveBeenCalledWith('change', expect.any(Function));
    expect(prefersContrast.removeEventListener).toHaveBeenCalledWith(
      'change',
      expect.any(Function),
    );
    expect(forcedColors.removeEventListener).toHaveBeenCalledWith('change', expect.any(Function));
  });

  it('legible sets data-font on the root, plex removes it', () => {
    const media = mockQuery(false);
    const theme = createThemeController(media);
    theme.apply({
      appearance: 'dark',
      colour_blind_palette: false,
      interface_font: 'legible',
    });
    expect(document.documentElement.dataset.font).toBe('legible');

    theme.apply({
      appearance: 'dark',
      colour_blind_palette: false,
      interface_font: 'plex',
    });
    expect(document.documentElement.dataset.font).toBeUndefined();
    expect(document.documentElement.hasAttribute('data-font')).toBe(false);
    theme.dispose();
  });

  it('applies black appearance with dark polarity and 150% interface scale', () => {
    const media = mockQuery(false);
    const native = vi.fn();
    const theme = createThemeController(media, native);
    theme.apply({
      appearance: 'black',
      colour_blind_palette: false,
      interface_scale: 150,
    });
    expect(document.documentElement.dataset).toMatchObject({
      theme: 'black',
      polarity: 'dark',
      palette: 'default',
    });
    expect(document.documentElement.style.colorScheme).toBe('dark');
    expect(document.documentElement.style.getPropertyValue('--ui-scale')).toBe('1.5');
    expect(native).toHaveBeenLastCalledWith('dark');

    theme.apply({
      appearance: 'dark',
      colour_blind_palette: false,
      interface_scale: 100,
    });
    expect(document.documentElement.style.getPropertyValue('--ui-scale')).toBe('1');
    theme.dispose();
  });

  it('lexend sets data-font, unknown font falls back to plex, and every UI font stack includes CJK fallbacks in order', () => {
    const media = mockQuery(false);
    const theme = createThemeController(media);
    const css = readFileSync(resolve(__dirname, '../styles.css'), 'utf8');
    const styleEl = document.createElement('style');
    styleEl.textContent = css;
    document.head.appendChild(styleEl);

    try {
      const cjkOrder = [
        'PingFang SC',
        'Hiragino Sans GB',
        'Microsoft YaHei',
        'Noto Sans CJK SC',
        'Source Han Sans SC',
        'sans-serif',
      ];
      const checkStack = (expectedPrimary: string) => {
        const computed = getComputedStyle(document.documentElement);
        const stack = computed.getPropertyValue('--font-ui').trim() || computed.fontFamily;
        expect(stack).toContain(expectedPrimary);
        let cursor = -1;
        for (const family of cjkOrder) {
          const idx = stack.indexOf(family);
          expect(idx, `${expectedPrimary} missing ${family} in ${stack}`).toBeGreaterThan(cursor);
          cursor = idx;
        }
      };

      theme.apply({ appearance: 'dark', colour_blind_palette: false, interface_font: 'plex' });
      expect(document.documentElement.dataset.font).toBeUndefined();
      checkStack('IBM Plex Sans Var');

      theme.apply({ appearance: 'dark', colour_blind_palette: false, interface_font: 'legible' });
      expect(document.documentElement.dataset.font).toBe('legible');
      checkStack('Atkinson Hyperlegible Next Var');

      theme.apply({
        appearance: 'dark',
        colour_blind_palette: false,
        interface_font: 'lexend',
      });
      expect(document.documentElement.dataset.font).toBe('lexend');
      checkStack('Lexend Var');

      theme.apply({
        appearance: 'dark',
        colour_blind_palette: false,
        interface_font: 'unknown-font' as NonNullable<UiSettings['interface_font']>,
      });
      expect(document.documentElement.dataset.font).toBeUndefined();
      checkStack('IBM Plex Sans Var');
    } finally {
      styleEl.remove();
      theme.dispose();
    }
  });

  it('uses Japanese CJK font fallbacks in order for :lang(ja) across all font presets without SC fonts', () => {
    const media = mockQuery(false);
    const theme = createThemeController(media);
    const css = readFileSync(resolve(__dirname, '../styles.css'), 'utf8');
    const styleEl = document.createElement('style');
    styleEl.textContent = css;
    document.head.appendChild(styleEl);
    const previousLang = document.documentElement.lang;

    try {
      document.documentElement.lang = 'ja';
      const jaOrder = [
        'Hiragino Sans',
        'Hiragino Kaku Gothic ProN',
        'Yu Gothic UI',
        'Meiryo',
        'Noto Sans CJK JP',
        'Noto Sans JP',
        'Source Han Sans JP',
        'IPAPGothic',
        'system-ui',
        'sans-serif',
      ];
      const scFonts = ['PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC'];
      const checkJaStack = (expectedPrimary: string) => {
        const computed = getComputedStyle(document.documentElement);
        const stack = computed.getPropertyValue('--font-ui').trim() || computed.fontFamily;
        expect(stack).toContain(expectedPrimary);
        let cursor = -1;
        for (const family of jaOrder) {
          const idx = stack.indexOf(family);
          expect(
            idx,
            `${expectedPrimary} (:lang(ja)) missing ${family} in ${stack}`,
          ).toBeGreaterThan(cursor);
          cursor = idx;
        }
        for (const sc of scFonts) {
          expect(stack, `${expectedPrimary} (:lang(ja)) must not include ${sc}`).not.toContain(sc);
        }
      };

      theme.apply({ appearance: 'dark', colour_blind_palette: false, interface_font: 'plex' });
      checkJaStack('IBM Plex Sans Var');

      theme.apply({ appearance: 'dark', colour_blind_palette: false, interface_font: 'legible' });
      checkJaStack('Atkinson Hyperlegible Next Var');

      theme.apply({ appearance: 'dark', colour_blind_palette: false, interface_font: 'lexend' });
      checkJaStack('Lexend Var');
    } finally {
      document.documentElement.lang = previousLang;
      styleEl.remove();
      theme.dispose();
    }
  });
});
