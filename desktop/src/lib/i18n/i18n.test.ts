// @vitest-environment jsdom

import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { get } from 'svelte/store';
import { afterEach, describe, expect, it } from 'vitest';
import {
  activeLocale,
  detectSystemLocale,
  formatBytes,
  formatDate,
  formatDateTime,
  formatDayMonth,
  formatDuration,
  formatList,
  formatNumber,
  formatRelativeTime,
  formatTime,
  isPseudoLocaleEnabled,
  localePreference,
  pseudoLocalize,
  resetLocaleForTests,
  setLocalePreference,
  t,
  translate,
  translateFromCatalogs,
} from './index';
import { checkI18nCatalogs } from './catalogCheck';

afterEach(() => {
  localStorage.removeItem('localsr.i18n.pseudo');
  resetLocaleForTests();
});

describe('first-launch system language detection', () => {
  it('matches exact and regional tags in preference order and falls back to English', () => {
    expect(detectSystemLocale(['zh-CN'])).toBe('zh-CN');
    expect(detectSystemLocale(['zh-Hans-CN'])).toBe('zh-CN');
    expect(detectSystemLocale(['zh-SG'])).toBe('zh-CN');
    expect(detectSystemLocale(['zh'])).toBe('zh-CN');
    expect(detectSystemLocale(['zh-TW', 'en-US'])).toBe('en');
    expect(detectSystemLocale(['zh-Hant'])).toBe('en');
    expect(detectSystemLocale(['de-CH', 'en'])).toBe('de');
    expect(detectSystemLocale(['de-DE'])).toBe('de');
    expect(detectSystemLocale(['fr-FR', 'de-AT'])).toBe('de');
    expect(detectSystemLocale(['ja-JP'])).toBe('en');
    expect(detectSystemLocale([])).toBe('en');
  });
});

describe('reactive locale store and per-key English fallback', () => {
  it('updates activeLocale, document lang/dir, and the t store live', () => {
    setLocalePreference('en');
    expect(get(localePreference)).toBe('en');
    expect(get(activeLocale)).toBe('en');
    expect(document.documentElement.lang).toBe('en');
    expect(document.documentElement.dir).toBe('ltr');
    expect(get(t)('settings.title')).toBe('Settings');

    setLocalePreference('de');
    expect(get(activeLocale)).toBe('de');
    expect(document.documentElement.lang).toBe('de');
    expect(document.documentElement.dir).toBe('ltr');
    // de.json starts empty, so every key falls back to English.
    expect(get(t)('settings.title')).toBe('Settings');

    setLocalePreference('zh-CN');
    expect(get(activeLocale)).toBe('zh-CN');
    expect(document.documentElement.lang).toBe('zh-CN');
    expect(get(t)('settings.title')).toBe('Settings');
  });

  it('falls back per key when a catalog has missing or empty entries and interpolates safely', () => {
    const en = {
      greeting: 'Hello, {{name}}',
      onlyInEn: 'Fallback value',
      item_one: '{{count}} file',
      item_other: '{{count}} files',
    };
    const de = {
      greeting: 'Hallo, {{name}}',
      onlyInEn: '',
    };
    expect(translateFromCatalogs('greeting', { name: '{{onlyInEn}}' }, 'de', { en, de })).toBe(
      'Hallo, {{onlyInEn}}',
    );
    expect(translateFromCatalogs('onlyInEn', undefined, 'de', { en, de })).toBe('Fallback value');
  });
});

describe('plurals via Intl.PluralRules', () => {
  it('selects plural categories for the active locale and falls back to English plural rules when untranslated', () => {
    const en = {
      files_one: '{{count}} file',
      files_other: '{{count}} files',
    };
    const zh = {};
    const pl = {
      files_one: '{{count}} plik',
      files_few: '{{count}} pliki',
      files_many: '{{count}} plikow',
      files_other: '{{count}} pliku',
    };
    expect(translateFromCatalogs('files', { count: 1 }, 'en', { en })).toBe('1 file');
    expect(translateFromCatalogs('files', { count: 2 }, 'en', { en })).toBe('2 files');
    // zh-CN only has "other" in Intl.PluralRules; falling back to en must still use en singular.
    expect(translateFromCatalogs('files', { count: 1 }, 'zh-CN', { en, 'zh-CN': zh })).toBe(
      '1 file',
    );
    expect(translateFromCatalogs('files', { count: 3 }, 'zh-CN', { en, 'zh-CN': zh })).toBe(
      '3 files',
    );
    expect(translateFromCatalogs('files', { count: 1 }, 'pl', { en, pl })).toBe('1 plik');
    expect(translateFromCatalogs('files', { count: 3 }, 'pl', { en, pl })).toBe('3 pliki');
    expect(translateFromCatalogs('files', { count: 5 }, 'pl', { en, pl })).toBe('5 plikow');
  });
});

describe('pseudo-locale', () => {
  it('accents letters, expands length by about 35%, wraps in brackets, and preserves placeholders', () => {
    const sample = 'Moving {{moved}} of {{total}} files in the queue';
    const pseudo = pseudoLocalize(sample);
    expect(pseudo.startsWith('[')).toBe(true);
    expect(pseudo.endsWith(']')).toBe(true);
    expect(pseudo).toContain('{{moved}}');
    expect(pseudo).toContain('{{total}}');
    expect(pseudo).not.toBe(`[${sample}]`);
    const plain = 'Settings panel language choice for testing length expansion';
    const expanded = pseudoLocalize(plain);
    const ratio = (expanded.length - 2) / plain.length;
    expect(ratio).toBeGreaterThanOrEqual(1.25);
    expect(ratio).toBeLessThanOrEqual(1.45);
  });

  it('is disabled by default and activates behind the dev opt-in flag', () => {
    expect(isPseudoLocaleEnabled()).toBe(false);
    localStorage.setItem('localsr.i18n.pseudo', '1');
    expect(isPseudoLocaleEnabled()).toBe(true);
    setLocalePreference('pseudo');
    expect(get(activeLocale)).toBe('pseudo');
    expect(translate('settings.title')).toMatch(/^\[.+\]$/);
  });
});

describe('central Intl formatters', () => {
  it('formats numbers, bytes, durations, dates, times, relative times, and lists for the active locale', () => {
    setLocalePreference('en');
    expect(formatNumber(1840)).toBe('1,840');
    expect(formatBytes(41_000_000_000)).toBe('41.0 GB');
    expect(formatBytes(2_150_000_000)).toBe('2.1 GB');
    expect(formatDuration(125)).toBe('2:05');
    expect(formatDayMonth(new Date('2025-08-03T10:00:00'), { includeYear: true })).toBe(
      '3 Aug 2025',
    );
    expect(formatList(['SPAN', 'PULSE', 'NAFNet'])).toBe('SPAN, PULSE and NAFNet');
    expect(formatRelativeTime(-2, 'day')).toBe('2 days ago');

    setLocalePreference('de');
    expect(formatNumber(1840)).toBe('1.840');
    expect(formatBytes(41_000_000_000)).toBe('41,0 GB');
    expect(formatList(['SPAN', 'PULSE', 'NAFNet'])).toBe('SPAN, PULSE und NAFNet');
    expect(formatDate(new Date('2025-08-03T10:00:00'))).toMatch(/3\.8\.2025|03\.08\.2025/);
    expect(
      formatTime(new Date('2025-08-03T14:05:00'), { hour: 'numeric', minute: '2-digit' }),
    ).toBe('14:05');
    expect(formatDateTime(new Date('2025-08-03T14:05:00'))).toContain('2025');
    expect(formatRelativeTime(-2, 'day')).toBe('vorgestern');
    expect(formatRelativeTime(-3, 'day')).toContain('3');

    setLocalePreference('zh-CN');
    expect(formatList(['SPAN', 'PULSE', 'NAFNet'])).toBe('SPAN、PULSE和NAFNet');
    expect(formatDayMonth(new Date('2025-08-03T10:00:00'), { includeYear: true })).toContain(
      '2025',
    );
  });
});

describe('locale catalogs integrity', () => {
  it('passes all catalog checks (keys, context, placeholders, plurals, sorting, duplicates, unused, pseudo)', () => {
    const desktopRoot = resolve(__dirname, '../../..');
    const result = checkI18nCatalogs(desktopRoot);
    expect(result.errors).toEqual([]);
    const enRaw = readFileSync(resolve(desktopRoot, 'src/locales/en.json'), 'utf8');
    expect(Object.keys(JSON.parse(enRaw)).length).toBeGreaterThan(20);
  });

  it('catches duplicate keys, unsorted JSON, unknown keys, placeholder mismatches, incomplete plurals, and unused keys', () => {
    const dir = mkdtempSync(join(tmpdir(), 'localsr-i18n-check-'));
    try {
      mkdirSync(join(dir, 'src/locales'), { recursive: true });
      writeFileSync(
        join(dir, 'src/locales/en.json'),
        '{\n  "a.hello": "Hello {{name}}",\n  "b.count_one": "{{count}} item",\n  "b.count_other": "{{count}} items",\n  "c.unused": "Never referenced"\n}\n',
      );
      writeFileSync(
        join(dir, 'src/locales/en.context.json'),
        '{\n  "a.hello": "Greeting",\n  "b.count_one": "Singular",\n  "b.count_other": "Plural",\n  "c.unused": "Unused"\n}\n',
      );
      writeFileSync(join(dir, 'src/locales/pseudo.json'), '{\n  "a.hello": "wrong"\n}\n');
      // Duplicate key, unsorted keys, unknown key, placeholder mismatch, incomplete plural in de.json
      writeFileSync(
        join(dir, 'src/locales/de.json'),
        '{\n  "z.extra": "Orphan",\n  "a.hello": "Hallo {{wrong}}",\n  "a.hello": "Hallo {{wrong}}",\n  "b.count_one": "{{count}} Element"\n}\n',
      );
      writeFileSync(
        join(dir, 'src/App.svelte'),
        'const x = $t("a.hello") + $t("b.count", { count: 2 });\n',
      );

      const { errors } = checkI18nCatalogs(dir);
      expect(errors.some((e) => e.includes('duplicate key "a.hello"'))).toBe(true);
      expect(errors.some((e) => e.includes('not canonically sorted'))).toBe(true);
      expect(errors.some((e) => e.includes('key "z.extra" does not exist in en.json'))).toBe(true);
      expect(errors.some((e) => e.includes('placeholder mismatch on "a.hello"'))).toBe(true);
      expect(errors.some((e) => e.includes('incomplete plural group "b.count"'))).toBe(true);
      expect(errors.some((e) => e.includes('unused key "c.unused"'))).toBe(true);
      expect(errors.some((e) => e.includes('pseudo.json: out of date'))).toBe(true);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
