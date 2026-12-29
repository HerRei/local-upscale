import { COMPLETE_LOCALES } from './catalogs';

export type ShippedLocale = 'en' | 'zh-CN' | 'de' | 'ja' | 'ru';

const TRADITIONAL_CHINESE_REGIONS = new Set(['tw', 'hk', 'mo']);

function matchLanguageTag(raw: string): ShippedLocale | null {
  const normalized = raw.trim().toLowerCase().replace(/_/g, '-');
  if (!normalized) return null;
  const parts = normalized.split('-');
  const lang = parts[0];

  if (lang === 'en') return 'en';
  if (lang === 'de') return 'de';
  if (lang === 'ja') return 'ja';
  if (lang === 'ru') return 'ru';
  if (lang === 'zh') {
    const rest = parts.slice(1);
    if (rest.includes('hant') || rest.some((sub) => TRADITIONAL_CHINESE_REGIONS.has(sub))) {
      return null;
    }
    return 'zh-CN';
  }
  return null;
}

export interface DetectedSystemLanguage {
  locale: ShippedLocale;
  /** Original BCP 47 tag that matched, or undefined when falling back to English. */
  tag: string | undefined;
}

export function readNavigatorLanguages(): readonly string[] {
  if (typeof navigator === 'undefined') return [];
  if (Array.isArray(navigator.languages) && navigator.languages.length > 0) {
    return navigator.languages;
  }
  return navigator.language ? [navigator.language] : [];
}

/** Pick the first preferred language that has an available catalog, else English. */
export function detectSystemLanguage(
  languages: readonly string[] = readNavigatorLanguages(),
  available: ReadonlySet<ShippedLocale> = COMPLETE_LOCALES,
): DetectedSystemLanguage {
  for (const tag of languages) {
    const matched = matchLanguageTag(tag);
    if (matched && available.has(matched)) return { locale: matched, tag };
  }
  return { locale: 'en', tag: undefined };
}

export function detectSystemLocale(
  languages: readonly string[] = readNavigatorLanguages(),
  available: ReadonlySet<ShippedLocale> = COMPLETE_LOCALES,
): ShippedLocale {
  return detectSystemLanguage(languages, available).locale;
}
