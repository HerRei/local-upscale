import de from '../../locales/de.json';
import en from '../../locales/en.json';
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
}

export const SHIPPED_LOCALES: readonly LocaleOption[] = [
  { id: 'en', nativeName: 'English', dir: 'ltr' },
  { id: 'zh-CN', nativeName: '简体中文', dir: 'ltr' },
  { id: 'de', nativeName: 'Deutsch', dir: 'ltr' },
] as const;

export type Catalog = Record<string, string>;
export type EnKey = keyof typeof en;
type PluralBaseKey<K extends string> = K extends `${infer Base}_other` ? Base : never;
export type MessageKey = EnKey | PluralBaseKey<EnKey>;

export const CATALOGS: Record<ShippedLocale, Catalog> = {
  en,
  'zh-CN': zhCN,
  de,
};

export function localeDirection(locale: ActiveLocale): TextDirection {
  if (locale === 'pseudo') return 'ltr';
  return SHIPPED_LOCALES.find((entry) => entry.id === locale)?.dir ?? 'ltr';
}
