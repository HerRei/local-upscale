import { writable, type Readable } from 'svelte/store';
import { localeDirection, type ActiveLocale, type LocalePreference } from './catalogs';
import { detectSystemLanguage } from './detect';
import { isPseudoLocaleEnabled } from './pseudo';

function resolvePreference(preference: LocalePreference): {
  locale: ActiveLocale;
  intlTag: string | undefined;
} {
  if (preference === 'pseudo') {
    if (isPseudoLocaleEnabled()) return { locale: 'pseudo', intlTag: 'en' };
    preference = 'system';
  }
  if (preference === 'system') {
    const detected = detectSystemLanguage();
    // Keep Intl's runtime default when the system language resolves to English so host regional
    // date/number conventions (and tests comparing against toLocaleDateString()) stay unchanged.
    const intlTag = detected.locale === 'en' ? undefined : (detected.tag ?? detected.locale);
    return { locale: detected.locale, intlTag };
  }
  return { locale: preference, intlTag: preference };
}

function documentLang(locale: ActiveLocale): string {
  if (locale === 'pseudo') return 'en';
  if (locale === 'zh-CN') return 'zh-Hans';
  return locale;
}

function applyDocumentLocale(locale: ActiveLocale): void {
  if (typeof document === 'undefined' || !document.documentElement) return;
  document.documentElement.lang = documentLang(locale);
  document.documentElement.dir = localeDirection(locale);
}

const initial = resolvePreference('system');
let currentPreference: LocalePreference = 'system';
let currentLocale: ActiveLocale = initial.locale;
let currentIntlTag: string | undefined = initial.intlTag;
applyDocumentLocale(initial.locale);

const preferenceStore = writable<LocalePreference>(currentPreference);
const localeStore = writable<ActiveLocale>(currentLocale);

export const localePreference: Readable<LocalePreference> = {
  subscribe: preferenceStore.subscribe,
};

export const activeLocale: Readable<ActiveLocale> = {
  subscribe: localeStore.subscribe,
};

export function getLocale(): ActiveLocale {
  return currentLocale;
}

export function getIntlLocale(): string | undefined {
  return currentIntlTag;
}

export function setLocalePreference(preference: LocalePreference): void {
  const effectivePref: LocalePreference =
    preference === 'pseudo' && !isPseudoLocaleEnabled() ? 'system' : preference;
  const resolved = resolvePreference(effectivePref);
  currentPreference = effectivePref;
  currentLocale = resolved.locale;
  currentIntlTag = resolved.intlTag;
  preferenceStore.set(effectivePref);
  localeStore.set(resolved.locale);
  applyDocumentLocale(resolved.locale);
}

export function resetLocaleForTests(): void {
  setLocalePreference('system');
}
