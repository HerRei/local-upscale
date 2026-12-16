import { getIntlLocale, getLocale } from './state';

const MAX_CACHE = 48;

function cached<T>(cache: Map<string, T>, key: string, create: () => T): T {
  const existing = cache.get(key);
  if (existing) return existing;
  if (cache.size >= MAX_CACHE) cache.clear();
  const created = create();
  cache.set(key, created);
  return created;
}

const numberFormatters = new Map<string, Intl.NumberFormat>();
const dateTimeFormatters = new Map<string, Intl.DateTimeFormat>();
const relativeFormatters = new Map<string, Intl.RelativeTimeFormat>();
const listFormatters = new Map<string, Intl.ListFormat>();
const segmenters = new Map<string, Intl.Segmenter>();

function resolvedIntlLocale(override?: string): string | undefined {
  if (override) return override === 'pseudo' ? 'en' : override;
  return getIntlLocale();
}

function britishEnglishOrActive(override?: string): string | undefined {
  if (override) return override === 'en' || override === 'pseudo' ? 'en-GB' : override;
  const active = getLocale();
  if (active === 'en' || active === 'pseudo') return 'en-GB';
  return getIntlLocale() ?? active;
}

function toDate(value: Date | number): Date {
  return value instanceof Date ? value : new Date(value);
}

export function formatNumber(
  value: number,
  options?: Intl.NumberFormatOptions,
  locale?: string,
): string {
  const loc = resolvedIntlLocale(locale);
  const key = `${loc ?? ''}|${options ? JSON.stringify(options) : ''}`;
  return cached(numberFormatters, key, () => new Intl.NumberFormat(loc, options)).format(value);
}

export function formatBytes(bytes: number, decimals?: number, locale?: string): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const index = Math.min(units.length - 1, Math.max(0, Math.floor(Math.log10(bytes) / 3)));
  const places = decimals ?? (index >= 3 ? 1 : 0);
  const scaled = Number((bytes / 1000 ** index).toFixed(places));
  const formatted = formatNumber(
    scaled,
    {
      minimumFractionDigits: places,
      maximumFractionDigits: places,
      useGrouping: false,
    },
    locale,
  );
  return `${formatted} ${units[index]}`;
}

export function formatDuration(seconds: number, locale?: string): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '—';
  const total = Math.round(seconds);
  const int = (n: number) => formatNumber(n, { useGrouping: false }, locale);
  if (total >= 86400) {
    return `${int(Math.floor(total / 86400))} d ${int(Math.floor((total % 86400) / 3600))} h`;
  }
  if (total >= 3600) {
    return `${int(Math.floor(total / 3600))} h ${int(Math.floor((total % 3600) / 60))} min`;
  }
  return total >= 60
    ? `${int(Math.floor(total / 60))}:${(total % 60).toString().padStart(2, '0')}`
    : `${int(total)} s`;
}

export function formatDate(
  value: Date | number,
  options?: Intl.DateTimeFormatOptions,
  locale?: string,
): string {
  const loc = resolvedIntlLocale(locale);
  const key = `date|${loc ?? ''}|${options ? JSON.stringify(options) : ''}`;
  return cached(dateTimeFormatters, key, () => new Intl.DateTimeFormat(loc, options)).format(
    toDate(value),
  );
}

export function formatTime(
  value: Date | number,
  options: Intl.DateTimeFormatOptions = { hour: 'numeric', minute: '2-digit' },
  locale?: string,
): string {
  const loc = resolvedIntlLocale(locale);
  const key = `time|${loc ?? ''}|${JSON.stringify(options)}`;
  return cached(dateTimeFormatters, key, () => new Intl.DateTimeFormat(loc, options)).format(
    toDate(value),
  );
}

export function formatDateTime(
  value: Date | number,
  options?: Intl.DateTimeFormatOptions,
  locale?: string,
): string {
  const loc = resolvedIntlLocale(locale);
  const effectiveOptions: Intl.DateTimeFormatOptions = options ?? {
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  };
  const key = `dt|${loc ?? ''}|${JSON.stringify(effectiveOptions)}`;
  return cached(
    dateTimeFormatters,
    key,
    () => new Intl.DateTimeFormat(loc, effectiveOptions),
  ).format(toDate(value));
}

/** Day-and-month date used for measurement dates ("3 Aug 2025" / "12 Dec" in English). */
export function formatDayMonth(
  value: Date | number,
  options: { longMonth?: boolean; includeYear?: boolean } = {},
  locale?: string,
): string {
  const loc = britishEnglishOrActive(locale);
  const fmtOptions: Intl.DateTimeFormatOptions = {
    day: 'numeric',
    month: options.longMonth ? 'long' : 'short',
    ...(options.includeYear ? { year: 'numeric' } : {}),
  };
  const key = `dm|${loc ?? ''}|${JSON.stringify(fmtOptions)}`;
  return cached(dateTimeFormatters, key, () => new Intl.DateTimeFormat(loc, fmtOptions)).format(
    toDate(value),
  );
}

export function formatRelativeTime(
  value: number,
  unit: Intl.RelativeTimeFormatUnit,
  options: Intl.RelativeTimeFormatOptions = { numeric: 'auto' },
  locale?: string,
): string {
  const loc = resolvedIntlLocale(locale);
  const key = `${loc ?? ''}|${JSON.stringify(options)}`;
  return cached(relativeFormatters, key, () => new Intl.RelativeTimeFormat(loc, options)).format(
    value,
    unit,
  );
}

export function formatList(
  items: readonly string[],
  options: Intl.ListFormatOptions = { style: 'long', type: 'conjunction' },
  locale?: string,
): string {
  if (items.length === 0) return '';
  if (items.length === 1) return items[0];
  const loc = britishEnglishOrActive(locale);
  if (typeof Intl.ListFormat !== 'function') {
    return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
  }
  const key = `${loc ?? ''}|${JSON.stringify(options)}`;
  return cached(listFormatters, key, () => new Intl.ListFormat(loc, options)).format(items);
}

export function segmentGraphemes(text: string, locale?: string): string[] {
  if (typeof Intl.Segmenter !== 'function') return Array.from(text);
  const loc = resolvedIntlLocale(locale);
  const key = loc ?? '';
  const segmenter = cached(
    segmenters,
    key,
    () => new Intl.Segmenter(loc, { granularity: 'grapheme' }),
  );
  return Array.from(segmenter.segment(text), (part) => part.segment);
}

export function toLowerCaseLocale(text: string, locale?: string): string {
  const loc = resolvedIntlLocale(locale);
  return loc ? text.toLocaleLowerCase(loc) : text.toLocaleLowerCase();
}
