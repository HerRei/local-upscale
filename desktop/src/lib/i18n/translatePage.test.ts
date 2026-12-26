import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { checkI18nCatalogs, generatePseudoCatalog } from '../../../scripts/i18n-check.mjs';
import {
  START_HERE_AREAS,
  buildExportCatalog,
  checkTranslationEntry,
  collectPluralBases,
  detectChangedEnglishKeys,
  extractPlaceholders,
  formatExportCatalog,
  formatSortedJson,
  getPluralCategories,
  parseImportedCatalog,
} from '../../../scripts/i18n-rules.mjs';
import {
  generateTranslatePageHtml,
  writeTranslatePage,
} from '../../../scripts/make-translate-page.mjs';

const DESKTOP_ROOT = resolve(__dirname, '../../..');
const REPO_ROOT = resolve(DESKTOP_ROOT, '..');

function extractEmbeddedPayload(html: string): {
  version: string;
  enSha256: string;
  startHereAreas: string[];
  locales: Array<{ id: string; label: string }>;
  en: Record<string, string>;
  context: Record<string, string>;
  catalogs: Record<string, Record<string, string>>;
} {
  const match = html.match(
    /<script\s+type="application\/json"\s+id="localsr-i18n-data">([\s\S]*?)<\/script>/,
  );
  expect(match).not.toBeNull();
  return JSON.parse(match![1]);
}

describe('shared i18n checking rules (i18n-rules.mjs)', () => {
  const sampleEn: Record<string, string> = {
    'app.greeting': 'Hello {{name}}, {{count}} left',
    'app.multiline': 'Line one\n\nLine two',
    'app.leadingSpace': ' about {{gb}} GB free',
    'app.trailingSpace': 'Custom: ',
    'app.plain': 'Settings',
    'items.count_one': '{{count}} item',
    'items.count_other': '{{count}} items',
    'outputs.trash.confirmTitle_one': 'Move this output to the {{trash}}?',
    'outputs.trash.confirmTitle_other': 'Move all {{formatted}} outputs to the {{trash}}?',
  };
  const pluralBases = collectPluralBases(sampleEn);

  it('extracts sorted unique placeholders', () => {
    expect(extractPlaceholders('Hello {{name}}, {{count}} ({{name}})')).toEqual(['count', 'name']);
    expect(extractPlaceholders('Plain text')).toEqual([]);
  });

  it('reports missing, extra, and renamed placeholders as errors', () => {
    const missing = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'zh-CN',
      'app.greeting',
      '你好 {{name}}',
      { 'app.greeting': '你好 {{name}}' },
    );
    expect(missing.errors).toEqual(['Missing placeholder: {{count}}']);

    const extra = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'zh-CN',
      'app.plain',
      '设置 {{extra}}',
      { 'app.plain': '设置 {{extra}}' },
    );
    expect(extra.errors).toEqual(['Unknown placeholder: {{extra}}']);

    const renamed = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'de',
      'app.greeting',
      'Hallo {{user}}, noch {{count}}',
      { 'app.greeting': 'Hallo {{user}}, noch {{count}}' },
    );
    expect(renamed.errors).toContain('Missing placeholder: {{name}}');
    expect(renamed.errors).toContain('Unknown placeholder: {{user}}');

    const reordered = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'zh-CN',
      'app.greeting',
      '剩余 {{count}}，你好 {{name}}',
      { 'app.greeting': '剩余 {{count}}，你好 {{name}}' },
    );
    expect(reordered.errors).toEqual([]);
    expect(reordered.warnings).toEqual([]);
  });

  it('resolves CLDR plural categories for zh-CN, ja, de, and ru and enforces completeness', () => {
    expect(getPluralCategories('zh-CN')).toEqual(['other']);
    expect(getPluralCategories('ja')).toEqual(['other']);
    expect(getPluralCategories('de')).toEqual(['one', 'other']);
    expect(getPluralCategories('ru')).toEqual(['one', 'few', 'many', 'other']);
    expect(getPluralCategories('not a valid tag !!!')).toBeNull();

    // zh-CN and ja only need _other: translating _other is complete.
    const zhOk = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'zh-CN',
      'items.count_other',
      '{{count}} 项',
      { 'items.count_other': '{{count}} 项' },
    );
    expect(zhOk.errors).toEqual([]);
    const jaOk = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'ja',
      'items.count_other',
      '{{count}} 件',
      { 'items.count_other': '{{count}} 件' },
    );
    expect(jaOk.errors).toEqual([]);

    // de requires both _one and _other: filling only _one flags missing _other.
    const dePartialCatalog = { 'items.count_one': '{{count}} Objekt' };
    const deMissingOther = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'de',
      'items.count_other',
      '',
      dePartialCatalog,
    );
    expect(deMissingOther.errors.length).toBe(1);
    expect(deMissingOther.errors[0]).toContain('other');

    // Leaving all forms of a plural group blank is untranslated, not an error.
    const deUntouched = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'de',
      'items.count_other',
      '',
      {},
    );
    expect(deUntouched.errors).toEqual([]);

    // ru requires one, few, many, other; extra categories use _other English placeholders.
    const ruPartial = {
      'outputs.trash.confirmTitle_one': 'Переместить в {{trash}}?',
      'outputs.trash.confirmTitle_few': 'Переместить {{formatted}} в {{trash}}?',
    };
    const ruMissingMany = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'ru',
      'outputs.trash.confirmTitle_many',
      '',
      ruPartial,
    );
    expect(ruMissingMany.errors.length).toBe(1);
    expect(ruMissingMany.errors[0]).toContain('many');

    const ruWrongFewPh = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'ru',
      'outputs.trash.confirmTitle_few',
      'Переместить в {{trash}}?',
      {
        ...ruPartial,
        'outputs.trash.confirmTitle_few': 'Переместить в {{trash}}?',
        'outputs.trash.confirmTitle_many': 'Переместить {{formatted}} в {{trash}}?',
        'outputs.trash.confirmTitle_other': 'Переместить {{formatted}} в {{trash}}?',
      },
    );
    expect(ruWrongFewPh.errors).toEqual(['Missing placeholder: {{formatted}}']);
  });

  it('reports leading/trailing whitespace and newline differences as warnings, not errors', () => {
    const leadingMissing = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'zh-CN',
      'app.leadingSpace',
      '剩余约 {{gb}} GB',
      { 'app.leadingSpace': '剩余约 {{gb}} GB' },
    );
    expect(leadingMissing.errors).toEqual([]);
    expect(leadingMissing.warnings.some((w) => w.toLowerCase().includes('leading'))).toBe(true);

    const trailingMissing = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'zh-CN',
      'app.trailingSpace',
      '自定义:',
      { 'app.trailingSpace': '自定义:' },
    );
    expect(trailingMissing.errors).toEqual([]);
    expect(trailingMissing.warnings.some((w) => w.toLowerCase().includes('trailing'))).toBe(true);

    const extraWs = checkTranslationEntry(sampleEn, pluralBases, 'zh-CN', 'app.plain', ' 设置 ', {
      'app.plain': ' 设置 ',
    });
    expect(extraWs.errors).toEqual([]);
    expect(extraWs.warnings.some((w) => w.toLowerCase().includes('leading'))).toBe(true);
    expect(extraWs.warnings.some((w) => w.toLowerCase().includes('trailing'))).toBe(true);

    const newlineMismatch = checkTranslationEntry(
      sampleEn,
      pluralBases,
      'zh-CN',
      'app.multiline',
      '第一行\n第二行',
      { 'app.multiline': '第一行\n第二行' },
    );
    expect(newlineMismatch.errors).toEqual([]);
    expect(newlineMismatch.warnings.some((w) => w.toLowerCase().includes('line break'))).toBe(true);
  });

  it('validates untrusted imported JSON and flags keys whose English changed', () => {
    const raw = JSON.stringify({
      'app.plain': '设置',
      'items.count_other': '{{count}} 项',
      'items.count_one': 'ignored for zh-CN',
      'unknown.removedKey': '旧键',
      'app.greeting': 123,
    });
    const parsed = parseImportedCatalog(raw, sampleEn, 'zh-CN');
    expect(parsed.ok).toBe(true);
    expect(parsed.accepted).toEqual({
      'app.plain': '设置',
      'items.count_other': '{{count}} 项',
    });
    expect(parsed.unknownKeys).toContain('unknown.removedKey');
    expect(parsed.unknownKeys).toContain('items.count_one');
    expect(parsed.invalidValues).toEqual(['app.greeting']);

    const badJson = parseImportedCatalog('{bad json', sampleEn, 'zh-CN');
    expect(badJson.ok).toBe(false);

    const protoRaw = '{"__proto__": "evil", "constructor": "evil", "app.plain": "设置"}';
    const protoParsed = parseImportedCatalog(protoRaw, sampleEn, 'zh-CN');
    expect(protoParsed.ok).toBe(true);
    expect(Object.keys(protoParsed.accepted)).toEqual(['app.plain']);
    expect(protoParsed.unknownKeys).toContain('__proto__');

    const changed = detectChangedEnglishKeys(
      { 'app.plain': '设置', 'app.greeting': '你好 {{name}} {{count}}' },
      { 'app.plain': 'Preferences', 'app.greeting': 'Hello {{name}}, {{count}} left' },
      sampleEn,
    );
    expect(changed).toEqual(['app.plain']);
  });
});

describe('translate page generator and stale-page check', () => {
  it('embeds every en.json key, escapes "</", and produces deterministic byte-identical output', () => {
    const htmlA = generateTranslatePageHtml(DESKTOP_ROOT);
    const htmlB = generateTranslatePageHtml(DESKTOP_ROOT);
    expect(htmlA).toBe(htmlB);

    const en = JSON.parse(readFileSync(join(DESKTOP_ROOT, 'src/locales/en.json'), 'utf8'));
    const payload = extractEmbeddedPayload(htmlA);
    expect(Object.keys(payload.en).sort()).toEqual(Object.keys(en).sort());
    expect(payload.enSha256).toMatch(/^[a-f0-9]{64}$/);
    expect(payload.startHereAreas).toEqual([...START_HERE_AREAS]);
    expect(payload.locales.slice(0, 3)).toEqual([
      { id: 'zh-CN', label: 'Simplified Chinese (简体中文, zh-CN)' },
      { id: 'de', label: 'German (Deutsch, de)' },
      { id: 'ja', label: 'Japanese (日本語, ja)' },
    ]);
    expect(htmlA).toContain(
      `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:">`,
    );

    // Inline script must be syntactically valid JavaScript.
    const inlineScript = htmlA.match(/<script>([\s\S]*?)<\/script>/);
    expect(inlineScript).not.toBeNull();
    expect(() => new Function(inlineScript![1])).not.toThrow();

    // Check committed translate/LocalSR-translate.html matches generator output byte-for-byte.
    const committedPath = resolve(REPO_ROOT, 'translate/LocalSR-translate.html');
    expect(readFileSync(committedPath, 'utf8')).toBe(htmlA);
  });

  it('escapes "</" in source strings so embedded JSON cannot close the script tag', () => {
    const dir = mkdtempSync(join(tmpdir(), 'localsr-translate-escape-'));
    try {
      const desktopDir = join(dir, 'desktop');
      mkdirSync(join(desktopDir, 'src/locales'), { recursive: true });
      writeFileSync(join(desktopDir, 'package.json'), JSON.stringify({ version: '0.8.0-beta' }));
      const en = { 'app.tricky': 'Close </script><script>alert(1)</script> now' };
      const ctx = { 'app.tricky': 'Note with </script> inside' };
      writeFileSync(join(desktopDir, 'src/locales/en.json'), formatSortedJson(en));
      writeFileSync(join(desktopDir, 'src/locales/en.context.json'), formatSortedJson(ctx));
      writeFileSync(join(desktopDir, 'src/locales/zh-CN.json'), '{}\n');
      writeFileSync(join(desktopDir, 'src/locales/de.json'), '{}\n');

      const html = generateTranslatePageHtml(desktopDir);
      // Only the real closing </script> tags should exist (data block + app script).
      expect(html.match(/<\/script>/gi)?.length).toBe(2);
      const payload = extractEmbeddedPayload(html);
      expect(payload.en['app.tricky']).toBe(en['app.tricky']);
      expect(payload.context['app.tricky']).toBe(ctx['app.tricky']);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('fails the stale-page check in i18n-check.mjs when en.json changes without regenerating', () => {
    const dir = mkdtempSync(join(tmpdir(), 'localsr-translate-stale-'));
    try {
      const desktopDir = join(dir, 'desktop');
      mkdirSync(join(desktopDir, 'src/locales'), { recursive: true });
      writeFileSync(join(desktopDir, 'package.json'), JSON.stringify({ version: '0.8.0-beta' }));
      const en: Record<string, string> = {
        'app.title': 'LocalSR',
        'app.files_one': '{{count}} file',
        'app.files_other': '{{count}} files',
      };
      const ctx: Record<string, string> = {
        'app.title': 'App title',
        'app.files_one': 'Single file',
        'app.files_other': 'Multiple files',
      };
      writeFileSync(join(desktopDir, 'src/locales/en.json'), formatSortedJson(en));
      writeFileSync(join(desktopDir, 'src/locales/en.context.json'), formatSortedJson(ctx));
      writeFileSync(
        join(desktopDir, 'src/locales/pseudo.json'),
        formatSortedJson(generatePseudoCatalog(en)),
      );
      writeFileSync(join(desktopDir, 'src/locales/zh-CN.json'), '{}\n');
      writeFileSync(join(desktopDir, 'src/locales/de.json'), '{}\n');
      writeFileSync(
        join(desktopDir, 'src/App.svelte'),
        'const a = $t("app.title"); const b = $t("app.files", { count: 2 });\n',
      );

      writeTranslatePage(desktopDir);
      expect(checkI18nCatalogs(desktopDir).errors).toEqual([]);

      // Mutate en.json (and update pseudo.json) without regenerating the translate page.
      en['app.title'] = 'LocalSR Updated';
      writeFileSync(join(desktopDir, 'src/locales/en.json'), formatSortedJson(en));
      writeFileSync(
        join(desktopDir, 'src/locales/pseudo.json'),
        formatSortedJson(generatePseudoCatalog(en)),
      );

      const staleResult = checkI18nCatalogs(desktopDir);
      expect(staleResult.errors.some((e) => e.includes('LocalSR-translate.html'))).toBe(true);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('produces a zh-CN export with strings and a plural that passes i18n-check.mjs unchanged', () => {
    const dir = mkdtempSync(join(tmpdir(), 'localsr-translate-export-'));
    try {
      const desktopDir = join(dir, 'desktop');
      mkdirSync(join(desktopDir, 'src/locales'), { recursive: true });
      const en = JSON.parse(readFileSync(join(DESKTOP_ROOT, 'src/locales/en.json'), 'utf8'));
      const subsetEn: Record<string, string> = {
        'app.clearList.title_one': en['app.clearList.title_one'],
        'app.clearList.title_other': en['app.clearList.title_other'],
        'common.close': en['common.close'],
        'settings.storage.dataFolder.freeSpace': en['settings.storage.dataFolder.freeSpace'],
        'settings.title': en['settings.title'],
      };
      const fullCtx = JSON.parse(
        readFileSync(join(DESKTOP_ROOT, 'src/locales/en.context.json'), 'utf8'),
      );
      const subsetCtx: Record<string, string> = {};
      for (const k of Object.keys(subsetEn)) subsetCtx[k] = fullCtx[k];

      const sampleDraft: Record<string, string> = {
        'settings.title': '设置',
        'common.close': '关闭',
        'settings.storage.dataFolder.freeSpace': '此驱动器剩余 {{size}}',
        'app.clearList.title_other': '从列表中清除全部 {{count}} 项？',
        'app.clearList.title_one': 'should be omitted for zh-CN',
        'settings.empty': '   ',
      };

      const exportedObj = buildExportCatalog(subsetEn, 'zh-CN', sampleDraft);
      expect(Object.keys(exportedObj)).toEqual([
        'app.clearList.title_other',
        'common.close',
        'settings.storage.dataFolder.freeSpace',
        'settings.title',
      ]);
      const exportedJson = formatExportCatalog(subsetEn, 'zh-CN', sampleDraft);

      writeFileSync(join(desktopDir, 'src/locales/en.json'), formatSortedJson(subsetEn));
      writeFileSync(join(desktopDir, 'src/locales/en.context.json'), formatSortedJson(subsetCtx));
      writeFileSync(
        join(desktopDir, 'src/locales/pseudo.json'),
        formatSortedJson(generatePseudoCatalog(subsetEn)),
      );
      writeFileSync(join(desktopDir, 'src/locales/zh-CN.json'), exportedJson);
      writeFileSync(
        join(desktopDir, 'src/App.svelte'),
        [
          'const a = $t("app.clearList.title", { count: 2 });',
          'const b = $t("common.close");',
          'const c = $t("settings.storage.dataFolder.freeSpace", { size: "1 GB" });',
          'const d = $t("settings.title");',
        ].join('\n'),
      );

      expect(checkI18nCatalogs(desktopDir).errors).toEqual([]);

      const jaDraft: Record<string, string> = {
        'settings.title': '設定',
        'common.close': '閉じる',
        'settings.storage.dataFolder.freeSpace': 'このドライブの空き容量: {{size}}',
        'app.clearList.title_other': 'リストから全 {{count}} 件をクリアしますか？',
        'app.clearList.title_one': 'should be omitted for ja',
      };
      const jaExportedObj = buildExportCatalog(subsetEn, 'ja', jaDraft);
      expect(Object.keys(jaExportedObj)).toEqual([
        'app.clearList.title_other',
        'common.close',
        'settings.storage.dataFolder.freeSpace',
        'settings.title',
      ]);
      writeFileSync(
        join(desktopDir, 'src/locales/ja.json'),
        formatExportCatalog(subsetEn, 'ja', jaDraft),
      );
      expect(checkI18nCatalogs(desktopDir).errors).toEqual([]);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
