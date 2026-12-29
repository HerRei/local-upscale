import de from '../../locales/de.json';
import en from '../../locales/en.json';
import ja from '../../locales/ja.json';
import ru from '../../locales/ru.json';
import zhCN from '../../locales/zh-CN.json';
import type { ShippedLocale } from './detect';

export type ActiveLocale = ShippedLocale | 'pseudo';
export type LocalePreference = 'system' | ActiveLocale;
export type TextDirection = 'ltr' | 'rtl';

export interface LocaleOption {
  id: ShippedLocale;
  /** Native language name shown in Settings regardless of the active UI language. */
  nativeName: string;
  dir: TextDirection;
  /** True while the shipped catalog is machine translated. */
  machineTranslated?: boolean;
}

export const SHIPPED_LOCALES: readonly LocaleOption[] = [
  { id: 'en', nativeName: 'English', dir: 'ltr' },
  { id: 'de', nativeName: 'Deutsch', dir: 'ltr', machineTranslated: true },
  { id: 'zh-CN', nativeName: '简体中文', dir: 'ltr', machineTranslated: true },
  { id: 'ja', nativeName: '日本語', dir: 'ltr', machineTranslated: true },
  { id: 'ru', nativeName: 'Русский', dir: 'ltr' },
] as const;

const MACHINE_TRANSLATED_OPTION_LABELS: Partial<Record<ShippedLocale, string>> = {
  'zh-CN': '简体中文（机器翻译）',
  de: 'Deutsch (maschinell übersetzt)',
  ja: '日本語（機械翻訳）',
};

/** Option label shown in Settings > General > Language regardless of the active UI language. */
export function localeOptionLabel(option: LocaleOption): string {
  if (option.machineTranslated) {
    return MACHINE_TRANSLATED_OPTION_LABELS[option.id] ?? option.nativeName;
  }
  return option.nativeName;
}

/** True when the resolved active UI language uses a machine-translated catalog. */
export function isMachineTranslatedLocale(locale: ActiveLocale): boolean {
  if (locale === 'pseudo') return false;
  return Boolean(SHIPPED_LOCALES.find((entry) => entry.id === locale)?.machineTranslated);
}

export type Catalog = Record<string, string>;
export type EnKey = keyof typeof en;
type PluralBaseKey<K extends string> = K extends `${infer Base}_other` ? Base : never;
export type MessageKey = EnKey | PluralBaseKey<EnKey>;

export const CATALOGS: Record<ShippedLocale, Catalog> = {
  en,
  'zh-CN': zhCN,
  de,
  ja,
  ru,
};

/** Minimum fraction of en.json keys a catalog must translate before appearing in Settings or System default. */
export const MIN_LOCALE_COVERAGE = 0.8;

const PLURAL_SUFFIX_RE = /^(.*)_(zero|one|two|few|many|other)$/;

function hasNonEmpty(catalog: Catalog | undefined, key: string): boolean {
  const value = catalog?.[key];
  return typeof value === 'string' && value.trim().length > 0;
}

/**
 * Fraction of `en.json` keys covered by `locale`'s catalog (0..1).
 * For locales whose CLDR plural categories are a subset of English (such as `zh-CN`,
 * which only uses `_other`), translating every category required by that locale counts
 * as covering the English plural pair.
 */
export function catalogCoverage(
  locale: ShippedLocale,
  catalogs: Record<string, Catalog> = CATALOGS,
): number {
  if (locale === 'en') return 1;
  const source = catalogs.en ?? {};
  const target = catalogs[locale] ?? {};
  const enKeys = Object.keys(source);
  if (enKeys.length === 0) return 0;

  const enPluralBases = new Set<string>();
  for (const key of enKeys) {
    const match = PLURAL_SUFFIX_RE.exec(key);
    if (match && match[2] === 'other') enPluralBases.add(match[1]);
  }
  const localeCategories = new Set<string>(
    new Intl.PluralRules(locale).resolvedOptions().pluralCategories,
  );

  let covered = 0;
  for (const key of enKeys) {
    if (hasNonEmpty(target, key)) {
      covered += 1;
      continue;
    }
    const match = PLURAL_SUFFIX_RE.exec(key);
    if (match && enPluralBases.has(match[1]) && !localeCategories.has(match[2])) {
      const base = match[1];
      let allRequiredPresent = localeCategories.size > 0;
      for (const category of localeCategories) {
        if (!hasNonEmpty(target, `${base}_${category}`)) {
          allRequiredPresent = false;
          break;
        }
      }
      if (allRequiredPresent) covered += 1;
    }
  }
  return covered / enKeys.length;
}

export function isLocaleComplete(
  locale: ShippedLocale,
  catalogs: Record<string, Catalog> = CATALOGS,
  threshold: number = MIN_LOCALE_COVERAGE,
): boolean {
  if (locale === 'en') return true;
  return catalogCoverage(locale, catalogs) + 1e-12 >= threshold;
}

/** Locales meeting the coverage threshold in the bundled catalogs, computed once at startup. */
export const COMPLETE_LOCALES: ReadonlySet<ShippedLocale> = new Set(
  SHIPPED_LOCALES.filter((entry) => isLocaleComplete(entry.id, CATALOGS)).map((entry) => entry.id),
);

export function selectableLocales(options?: {
  includeIncomplete?: boolean;
  catalogs?: Record<string, Catalog>;
  threshold?: number;
}): readonly LocaleOption[] {
  if (options?.includeIncomplete) return SHIPPED_LOCALES;
  if (!options?.catalogs && options?.threshold === undefined) {
    return SHIPPED_LOCALES.filter((entry) => COMPLETE_LOCALES.has(entry.id));
  }
  const catalogs = options.catalogs ?? CATALOGS;
  const threshold = options.threshold ?? MIN_LOCALE_COVERAGE;
  return SHIPPED_LOCALES.filter((entry) => isLocaleComplete(entry.id, catalogs, threshold));
}

export function localeDirection(locale: ActiveLocale): TextDirection {
  if (locale === 'pseudo') return 'ltr';
  return SHIPPED_LOCALES.find((entry) => entry.id === locale)?.dir ?? 'ltr';
}
