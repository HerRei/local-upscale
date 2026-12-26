import { derived, type Readable } from 'svelte/store';
import {
  CATALOGS,
  MIN_LOCALE_COVERAGE,
  SHIPPED_LOCALES,
  catalogCoverage,
  isLocaleComplete,
  isMachineTranslatedLocale,
  localeOptionLabel,
  selectableLocales,
  type ActiveLocale,
  type Catalog,
  type LocaleOption,
  type LocalePreference,
  type MessageKey,
} from './catalogs';
import { detectSystemLocale } from './detect';
import {
  formatBytes,
  formatDate,
  formatDateTime,
  formatDayMonth,
  formatDuration,
  formatList,
  formatNumber,
  formatRelativeTime,
  formatTime,
} from './format';
import { isPseudoLocaleEnabled, pseudoLocalize } from './pseudo';
import {
  activeLocale,
  getLocale,
  localePreference,
  resetLocaleForTests,
  setLocalePreference,
} from './state';

export type TranslationParams = Record<string, string | number>;
export type Translator = (key: MessageKey, params?: TranslationParams) => string;

const pluralRulesCache = new Map<string, Intl.PluralRules>();
const pseudoCache = new Map<string, string>();
const INTERPOLATION = /\{\{(\w+)\}\}/g;

function getPluralRules(locale: string): Intl.PluralRules {
  const tag = locale === 'pseudo' ? 'en' : locale;
  let rules = pluralRulesCache.get(tag);
  if (!rules) {
    rules = new Intl.PluralRules(tag);
    pluralRulesCache.set(tag, rules);
  }
  return rules;
}

function lookupInCatalog(
  catalog: Catalog | undefined,
  key: string,
  count: number | undefined,
  locale: string,
): string | undefined {
  if (!catalog) return undefined;
  if (typeof count === 'number') {
    const category = getPluralRules(locale).select(count);
    const exact = catalog[`${key}_${category}`];
    if (exact) return exact;
    const other = catalog[`${key}_other`];
    if (other) return other;
  }
  const direct = catalog[key];
  return direct ? direct : undefined;
}

function interpolate(template: string, params?: TranslationParams): string {
  if (!params) return template;
  return template.replace(INTERPOLATION, (token, name: string) => {
    const value = params[name];
    return value === undefined ? token : String(value);
  });
}

/** Pure lookup helper supporting arbitrary catalog maps (used by runtime and plural tests). */
export function translateFromCatalogs(
  key: string,
  params: TranslationParams | undefined,
  locale: string,
  catalogs: Record<string, Catalog>,
): string {
  const count = typeof params?.count === 'number' ? params.count : undefined;
  const active =
    locale !== 'en' ? lookupInCatalog(catalogs[locale], key, count, locale) : undefined;
  const template = active ?? lookupInCatalog(catalogs.en, key, count, 'en');
  if (template === undefined) return key;
  return interpolate(template, params);
}

function lookupPseudo(key: string, count: number | undefined): string | undefined {
  const base = lookupInCatalog(CATALOGS.en, key, count, 'en');
  if (base === undefined) return undefined;
  let cached = pseudoCache.get(base);
  if (!cached) {
    cached = pseudoLocalize(base);
    pseudoCache.set(base, cached);
  }
  return cached;
}

export function translate(
  key: MessageKey,
  params?: TranslationParams,
  locale: ActiveLocale = getLocale(),
): string {
  if (locale === 'pseudo') {
    const count = typeof params?.count === 'number' ? params.count : undefined;
    const template = lookupPseudo(key, count);
    return template === undefined ? key : interpolate(template, params);
  }
  return translateFromCatalogs(key, params, locale, CATALOGS);
}

/** Resolve the active-locale template string without interpolating `{{...}}` placeholders. */
export function translateTemplate(
  key: MessageKey,
  count?: number,
  locale: ActiveLocale = getLocale(),
): string {
  if (locale === 'pseudo') {
    return lookupPseudo(key, count) ?? key;
  }
  const active =
    locale !== 'en' ? lookupInCatalog(CATALOGS[locale], key, count, locale) : undefined;
  return active ?? lookupInCatalog(CATALOGS.en, key, count, 'en') ?? key;
}

export const t: Readable<Translator> = derived(activeLocale, ($locale) => {
  return (key: MessageKey, params?: TranslationParams) => translate(key, params, $locale);
});

export {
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
  getLocale,
  isLocaleComplete,
  isMachineTranslatedLocale,
  isPseudoLocaleEnabled,
  localeOptionLabel,
  localePreference,
  pseudoLocalize,
  resetLocaleForTests,
  selectableLocales,
  setLocalePreference,
  type ActiveLocale,
  type Catalog,
  type LocaleOption,
  type LocalePreference,
  type MessageKey,
};
