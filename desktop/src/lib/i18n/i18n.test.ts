// @vitest-environment jsdom

import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { get } from 'svelte/store';
import { afterEach, describe, expect, it } from 'vitest';
import {
  MIN_LOCALE_COVERAGE,
  SHIPPED_LOCALES,
  activeLocale,
  catalogCoverage,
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
  isLocaleComplete,
  isMachineTranslatedLocale,
  isPseudoLocaleEnabled,
  localeOptionLabel,
  localePreference,
  pseudoLocalize,
  resetLocaleForTests,
  selectableLocales,
  setLocalePreference,
  t,
  translate,
  translateFromCatalogs,
} from './index';
import type { ShippedLocale } from './detect';
import { checkI18nCatalogs, syncModelCatalogCopy } from './catalogCheck';
import { buildNativeStrings } from './nativeStrings';

afterEach(() => {
  localStorage.removeItem('localsr.i18n.pseudo');
  resetLocaleForTests();
});

describe('first-launch system language detection', () => {
  const allShipped: ReadonlySet<ShippedLocale> = new Set(['en', 'zh-CN', 'de', 'ja']);

  it('matches exact and regional tags in preference order when catalogs are available', () => {
    expect(detectSystemLocale(['zh-CN'], allShipped)).toBe('zh-CN');
    expect(detectSystemLocale(['zh-Hans-CN'], allShipped)).toBe('zh-CN');
    expect(detectSystemLocale(['zh-SG'], allShipped)).toBe('zh-CN');
    expect(detectSystemLocale(['zh'], allShipped)).toBe('zh-CN');
    expect(detectSystemLocale(['zh-TW', 'en-US'], allShipped)).toBe('en');
    expect(detectSystemLocale(['zh-Hant'], allShipped)).toBe('en');
    expect(detectSystemLocale(['de-CH', 'en'], allShipped)).toBe('de');
    expect(detectSystemLocale(['de-DE'], allShipped)).toBe('de');
    expect(detectSystemLocale(['fr-FR', 'de-AT'], allShipped)).toBe('de');
    expect(detectSystemLocale(['ja-JP'], allShipped)).toBe('ja');
    expect(detectSystemLocale(['ja'], allShipped)).toBe('ja');
    expect(detectSystemLocale(['fr-FR', 'ja-JP'], allShipped)).toBe('ja');
    expect(detectSystemLocale(['ja-JP'], new Set(['en', 'de']))).toBe('en');
    expect(detectSystemLocale(['ko-KR'], allShipped)).toBe('en');
    expect(detectSystemLocale([], allShipped)).toBe('en');
  });

  it('matches complete catalogs for System default and falls back to English when a catalog is unavailable', () => {
    expect(detectSystemLocale(['de-DE'])).toBe('de');
    expect(detectSystemLocale(['zh-CN'])).toBe('zh-CN');
    expect(detectSystemLocale(['zh-CN'], new Set(['en', 'de']))).toBe('en');
    const originalLanguages = Object.getOwnPropertyDescriptor(Navigator.prototype, 'languages');
    Object.defineProperty(navigator, 'languages', {
      configurable: true,
      get: () => ['zh-CN'],
    });
    try {
      setLocalePreference('system');
      expect(get(activeLocale)).toBe('zh-CN');
      expect(document.documentElement.lang).toBe('zh-Hans');
    } finally {
      if (originalLanguages) {
        Object.defineProperty(Navigator.prototype, 'languages', originalLanguages);
      } else {
        delete (navigator as unknown as Record<string, unknown>).languages;
      }
    }
  });
});

describe('catalog coverage gating (80% threshold)', () => {
  it('computes coverage accurately including 80% boundary, empty values, extra keys, and CLDR plurals', () => {
    expect(MIN_LOCALE_COVERAGE).toBe(0.8);
    const en: Record<string, string> = {};
    for (let i = 1; i <= 10; i += 1) en[`k${i}`] = `Value ${i}`;

    const de70: Record<string, string> = {
      k1: 'W1',
      k2: 'W2',
      k3: 'W3',
      k4: 'W4',
      k5: 'W5',
      k6: 'W6',
      k7: 'W7',
      k8: '   ', // blank does not count
      extra: 'ignored', // unknown key does not count
    };
    const de80: Record<string, string> = { ...de70, k8: 'W8' };

    expect(catalogCoverage('en', { en, de: de70 })).toBe(1);
    expect(catalogCoverage('de', { en, de: de70 })).toBeCloseTo(0.7, 5);
    expect(isLocaleComplete('de', { en, de: de70 })).toBe(false);
    expect(catalogCoverage('de', { en, de: de80 })).toBeCloseTo(0.8, 5);
    expect(isLocaleComplete('de', { en, de: de80 })).toBe(true);

    // Simplified Chinese only uses _other in CLDR; translating _other covers both _one and _other.
    const enPlural = {
      a: 'One',
      b: 'Two',
      c: 'Three',
      items_one: '{{count}} item',
      items_other: '{{count}} items',
    };
    const zhFull = {
      a: '一',
      b: '二',
      c: '三',
      items_other: '{{count}} 项',
    };
    expect(catalogCoverage('zh-CN', { en: enPlural, 'zh-CN': zhFull })).toBe(1);
    expect(isLocaleComplete('zh-CN', { en: enPlural, 'zh-CN': zhFull })).toBe(true);

    // Japanese also only uses _other in CLDR; full coverage passes while an empty stub is gated out.
    const jaFull = {
      a: '一',
      b: '二',
      c: '三',
      items_other: '{{count}} 件',
    };
    expect(catalogCoverage('ja', { en: enPlural, ja: jaFull })).toBe(1);
    expect(isLocaleComplete('ja', { en: enPlural, ja: jaFull })).toBe(true);
    expect(catalogCoverage('ja', { en: enPlural, ja: {} })).toBe(0);
    expect(isLocaleComplete('ja', { en: enPlural, ja: {} })).toBe(false);

    const visible = selectableLocales({ catalogs: { en, de: de80, 'zh-CN': {}, ja: {} } });
    expect(visible.map((o) => o.id)).toEqual(['en', 'de']);
    const visibleWithJa = selectableLocales({
      catalogs: { en: enPlural, de: {}, 'zh-CN': zhFull, ja: jaFull },
    });
    expect(visibleWithJa.map((o) => o.id)).toEqual(['en', 'zh-CN', 'ja']);
  });

  it('lists all complete bundled catalogs and lists all shipped locales when includeIncomplete is set', () => {
    expect(catalogCoverage('en')).toBe(1);
    expect(catalogCoverage('de')).toBe(1);
    expect(catalogCoverage('zh-CN')).toBeGreaterThanOrEqual(MIN_LOCALE_COVERAGE);
    expect(catalogCoverage('ja')).toBe(1);
    expect(catalogCoverage('ru')).toBe(1);
    expect(selectableLocales().map((o) => o.id)).toEqual(['en', 'de', 'zh-CN', 'ja', 'ru']);
    expect(selectableLocales({ includeIncomplete: true }).map((o) => o.id)).toEqual([
      'en',
      'de',
      'zh-CN',
      'ja',
      'ru',
    ]);
  });

  it('marks de, zh-CN, and ja as machineTranslated while keeping nativeName clean and formatting option labels', () => {
    const byId = Object.fromEntries(SHIPPED_LOCALES.map((entry) => [entry.id, entry]));
    expect(byId.en.nativeName).toBe('English');
    expect(byId.en.machineTranslated).toBeFalsy();
    expect(byId['zh-CN'].nativeName).toBe('简体中文');
    expect(byId['zh-CN'].machineTranslated).toBe(true);
    expect(byId.de.nativeName).toBe('Deutsch');
    expect(byId.de.machineTranslated).toBe(true);
    expect(byId.ja.nativeName).toBe('日本語');
    expect(byId.ja.machineTranslated).toBe(true);

    expect(localeOptionLabel(byId.en)).toBe('English');
    expect(localeOptionLabel(byId['zh-CN'])).toBe('简体中文（机器翻译）');
    expect(localeOptionLabel(byId.de)).toBe('Deutsch (maschinell übersetzt)');
    expect(localeOptionLabel(byId.ja)).toBe('日本語（機械翻訳）');

    expect(isMachineTranslatedLocale('en')).toBe(false);
    expect(isMachineTranslatedLocale('de')).toBe(true);
    expect(isMachineTranslatedLocale('zh-CN')).toBe(true);
    expect(isMachineTranslatedLocale('ja')).toBe(true);
    expect(isMachineTranslatedLocale('pseudo')).toBe(false);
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
    expect(get(t)('settings.title')).toBe('Einstellungen');

    setLocalePreference('zh-CN');
    expect(get(activeLocale)).toBe('zh-CN');
    expect(document.documentElement.lang).toBe('zh-Hans');
    expect(get(t)('settings.title')).toBe('设置');

    setLocalePreference('ja');
    expect(get(activeLocale)).toBe('ja');
    expect(document.documentElement.lang).toBe('ja');
    expect(document.documentElement.dir).toBe('ltr');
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
    // zh-CN and ja only have "other" in Intl.PluralRules; falling back to en must still use en singular.
    expect(translateFromCatalogs('files', { count: 1 }, 'zh-CN', { en, 'zh-CN': zh })).toBe(
      '1 file',
    );
    expect(translateFromCatalogs('files', { count: 3 }, 'zh-CN', { en, 'zh-CN': zh })).toBe(
      '3 files',
    );
    const ja = { files_other: '{{count}} 個のファイル' };
    expect(translateFromCatalogs('files', { count: 1 }, 'ja', { en, ja })).toBe('1 個のファイル');
    expect(translateFromCatalogs('files', { count: 3 }, 'ja', { en, ja })).toBe('3 個のファイル');
    expect(translateFromCatalogs('files', { count: 1 }, 'ja', { en, ja: {} })).toBe('1 file');
    expect(translateFromCatalogs('files', { count: 3 }, 'ja', { en, ja: {} })).toBe('3 files');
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

    setLocalePreference('ja');
    expect(formatNumber(1840)).toBe('1,840');
    expect(formatList(['SPAN', 'PULSE', 'NAFNet'])).toBe('SPAN、PULSE、NAFNet');
    expect(formatDayMonth(new Date('2025-08-03T10:00:00'), { includeYear: true })).toMatch(
      /2025年8月3日/,
    );
    expect(formatRelativeTime(-2, 'day')).toBe('一昨日');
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

  it('zh-CN has every Live ×2 string German has (bug hunt F6)', () => {
    const desktopRoot = resolve(__dirname, '../../..');
    const read = (name: string): Record<string, string> =>
      JSON.parse(readFileSync(resolve(desktopRoot, `src/locales/${name}.json`), 'utf8'));
    const en = read('en');
    const zh = read('zh-CN');
    const live = Object.keys(en).filter(
      (key) => /(^|\.)live[A-Z]/.test(key) || key.includes('live_x2') || key.includes('liveVideo'),
    );
    expect(live.length).toBeGreaterThanOrEqual(14);
    expect(live.filter((key) => !(key in zh))).toEqual([]);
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

  it('fails when en.json modelCatalog.* differs from model-catalog.json or a catalog model lacks keys', () => {
    const dir = mkdtempSync(join(tmpdir(), 'localsr-i18n-catalog-sync-'));
    try {
      mkdirSync(join(dir, 'src/locales'), { recursive: true });
      mkdirSync(join(dir, 'src-tauri/resources'), { recursive: true });
      const en = {
        'modelCatalog.span_photo_x4.description': 'Old description from en.json.',
        'modelCatalog.span_photo_x4.role': 'Fast general photo upscaler',
      };
      const ctx = {
        'modelCatalog.span_photo_x4.description':
          "Full description paragraph for model 'SPAN' (span_photo_x4) in the Model library details pane.",
        'modelCatalog.span_photo_x4.role':
          "Short role subtitle for model 'SPAN' (span_photo_x4) in the Model library and picker.",
      };
      const pseudo = {
        'modelCatalog.span_photo_x4.description': pseudoLocalize(
          en['modelCatalog.span_photo_x4.description'],
        ),
        'modelCatalog.span_photo_x4.role': pseudoLocalize(en['modelCatalog.span_photo_x4.role']),
      };
      writeFileSync(join(dir, 'src/locales/en.json'), `${JSON.stringify(en, null, 2)}\n`);
      writeFileSync(join(dir, 'src/locales/en.context.json'), `${JSON.stringify(ctx, null, 2)}\n`);
      writeFileSync(join(dir, 'src/locales/pseudo.json'), `${JSON.stringify(pseudo, null, 2)}\n`);
      writeFileSync(
        join(dir, 'src/lib.ts'),
        "const a = 'modelCatalog.span_photo_x4.description'; const b = 'modelCatalog.span_photo_x4.role';\n",
      );
      writeFileSync(
        join(dir, 'src-tauri/resources/model-catalog.json'),
        `${JSON.stringify(
          {
            models: [
              {
                model_id: 'span_photo_x4',
                name: 'SPAN',
                role: 'Fast general photo upscaler',
                description: 'Updated description in model-catalog.json.',
              },
              {
                model_id: 'new_model_x4',
                name: 'New Model',
                role: 'Brand new role',
                description: 'Brand new description.',
              },
            ],
            video_models: [],
            interpolation_models: [],
            audio_models: [],
            photo_models: [],
          },
          null,
          2,
        )}\n`,
      );

      const { errors } = checkI18nCatalogs(dir);
      expect(errors.some((e) => e.includes('modelCatalog.span_photo_x4.description'))).toBe(true);
      expect(errors.some((e) => e.includes('modelCatalog.new_model_x4.role'))).toBe(true);
      expect(errors.some((e) => e.includes('modelCatalog.new_model_x4.description'))).toBe(true);

      const synced = syncModelCatalogCopy(dir);
      expect(synced.updated).toBe(3);
      expect(checkI18nCatalogs(dir).errors).toEqual([]);
      const updatedEn = JSON.parse(readFileSync(join(dir, 'src/locales/en.json'), 'utf8'));
      expect(updatedEn['modelCatalog.span_photo_x4.description']).toBe(
        'Updated description in model-catalog.json.',
      );
      expect(updatedEn['modelCatalog.new_model_x4.role']).toBe('Brand new role');
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe('native chrome strings bundle', () => {
  it('includes German labels for native job phases, menus and skipped-fix notices', () => {
    const de = buildNativeStrings('de');
    expect(de['workerStage.loadingModel']).toBe('Videomodell wird geladen');
    expect(de['backend.stage.deblock']).toBe('JPEG-Artefakte werden entfernt');
    expect(de['native.menu.closeWindow']).toBe('Fenster schließen');
    expect(de['native.menu.hide']).toBe('LocalSR ausblenden');
    expect(de['backend.detail.noFaces']).toBe('Es wurden keine Gesichter gefunden.');
    expect(Object.keys(de).length).toBeLessThanOrEqual(256);
  });
  it('produces exact English defaults and preserves placeholders in pseudo-locale', () => {
    const enMap = buildNativeStrings('en');
    expect(enMap['native.menu.file']).toBe('File');
    expect(enMap['native.menu.edit']).toBe('Edit');
    expect(enMap['native.menu.undo']).toBe('Undo');
    expect(enMap['native.menu.redo']).toBe('Redo');
    expect(enMap['native.menu.cut']).toBe('Cut');
    expect(enMap['native.menu.copy']).toBe('Copy');
    expect(enMap['native.menu.paste']).toBe('Paste');
    expect(enMap['native.menu.selectAll']).toBe('Select All');
    expect(enMap['native.menu.startProcessing']).toBe('Start Processing');
    expect(enMap['native.menu.minimize']).toBe('Minimize');
    expect(enMap['native.menu.maximize']).toBe('Maximize');
    expect(enMap['native.menu.closeWindow']).toBe('Close Window');
    expect(enMap['native.tray.waiting_one']).toBe('{{count}} file waiting');
    expect(enMap['native.tray.waiting_21']).toBe('{{count}} files waiting');
    expect(enMap['native.tray.waiting_few']).toBe('{{count}} files waiting');
    expect(enMap['native.tray.waiting_many']).toBe('{{count}} files waiting');
    expect(enMap['native.tray.waiting_other']).toBe('{{count}} files waiting');
    expect(enMap['native.notification.fileReady']).toBe('{{name}} is ready.');
    expect(enMap['native.dialog.quitTitle']).toBe('Quit before the run is finished?');
    expect(enMap['statusBar.action.cancel']).toBe('Cancel');

    const ruMap = buildNativeStrings('ru');
    expect(ruMap['native.tray.waiting_one']).toBe('{{count}} файл ожидает');
    expect(ruMap['native.tray.waiting_21']).toBe('{{count}} файл ожидает');
    expect(ruMap['native.tray.waiting_few']).toBe('{{count}} файла ожидают');
    expect(ruMap['native.tray.waiting_many']).toBe('{{count}} файлов ожидают');

    const deMap = buildNativeStrings('de');
    expect(deMap['native.menu.edit']).toBe('Bearbeiten');
    expect.soft(deMap['native.menu.undo']).toBe('Widerrufen');
    expect(deMap['native.menu.redo']).toBe('Wiederholen');
    expect(deMap['native.menu.cut']).toBe('Ausschneiden');
    expect(deMap['native.menu.copy']).toBe('Kopieren');
    expect.soft(deMap['native.menu.paste']).toBe('Einsetzen');
    expect(deMap['native.menu.selectAll']).toBe('Alles auswählen');
    expect(deMap['native.menu.minimize']).toBe('Minimieren');
    expect(deMap['native.menu.maximize']).toBe('Maximieren');
    expect(deMap['native.menu.closeWindow']).toBe('Fenster schließen');

    const pseudoMap = buildNativeStrings('pseudo');
    expect(Object.keys(pseudoMap)).toEqual(Object.keys(enMap));
    for (const [key, value] of Object.entries(pseudoMap)) {
      expect(value, key).toMatch(/^\[.+\]$/);
    }
    expect(pseudoMap['native.tray.waiting_one']).toContain('{{count}}');
    expect(pseudoMap['native.tray.waiting_other']).toContain('{{count}}');
    expect(pseudoMap['native.notification.fileReady']).toContain('{{name}}');
    expect(pseudoMap['native.notification.doneSkippedOne']).toContain('{{subject}}');
    expect(pseudoMap['native.notification.doneSkippedOne']).toContain('{{step}}');
    expect(pseudoMap['native.notification.doneSkippedOne']).toContain('{{reason}}');
  });
});
